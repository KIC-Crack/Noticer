from sqlalchemy import select

from app.api.internal_ingest import set_health
from app.db.models import Adapter
from app.db.session import now, write_transaction
from app.schemas import ChannelInfo, Heartbeat, IngestRequest
from app.services.configuration import load_config
from app.services.ingestion import ingest_batch, sync_channels


class PullRegistry:
    def __init__(self):
        self.adapters = {}

    def register(self, adapter, cron):
        self.adapters[adapter.platform] = (adapter, cron)

    async def sync(self, state, platform, config):
        adapter, _ = self.adapters[platform]
        discovered = await adapter.sync_channels(config)
        channels = [ChannelInfo.model_validate(channel) for channel in discovered]
        async with state.sessions() as db, write_transaction(db):
            await sync_channels(db, platform, channels)
        return {"synced": len(channels)}

    def schedule(self, scheduler, state):
        from apscheduler.triggers.cron import CronTrigger

        for platform, (adapter, cron) in self.adapters.items():
            scheduler.add_job(
                self.poll_once,
                CronTrigger.from_crontab(cron, timezone=state.settings.tz),
                args=(state, adapter),
                id=f"pull_{platform}",
                replace_existing=True,
            )

    async def poll_once(self, state, adapter):
        async with state.sessions() as db:
            row = await db.scalar(select(Adapter).where(Adapter.platform == adapter.platform))
            if row is None or not row.is_enabled:
                return
            config, cursor = row.config_json, row.cursor_state_json
        status, detail = await adapter.health_check(config)
        heartbeat = Heartbeat(health_status=status, status_detail=detail)
        messages, next_cursor = (await adapter.poll(config, cursor)) if status == "online" else ([], cursor)
        async with state.sessions() as db, write_transaction(db):
            row = await db.get(Adapter, row.id)
            if not row or not row.is_enabled or row.cursor_state_json != cursor:
                return
            set_health(db, row, heartbeat.health_status, heartbeat.status_detail)
            row.last_heartbeat_at = now()
            if messages:
                runtime = await load_config(db, state.settings)
                for offset in range(0, len(messages), 50):
                    payload = IngestRequest(
                        platform=adapter.platform,
                        cursor_snapshot=next_cursor,
                        messages=messages[offset : offset + 50],
                    )
                    await ingest_batch(db, row, payload, runtime, state.settings)
            row.cursor_state_json = next_cursor
