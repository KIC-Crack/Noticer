import asyncio
from datetime import timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app.api.internal_ingest import set_health
from app.db.models import Adapter, HealthEvent, NotificationLog, NotificationRule, Todo
from app.db.session import now, write_transaction
from app.services.digest_builder import build_digest
from app.services.extractor import consume_one
from app.services.notifier import queue, queue_todo
from app.services.todos import ACTIVE
from app.tasks.backup import backup
from app.tasks.retention import purge


async def daily(state, period):
    at = now()
    local_day = at.astimezone(state.settings.tz).date()
    event = f"daily_digest_{period}"
    title = "Noticer 早报" if period == "morning" else "Noticer 晚报"
    async with state.sessions() as db, write_transaction(db):
        rule = await db.scalar(select(NotificationRule))
        digest = await build_digest(db, state.settings.tz, "upcoming", rule.digest_include_inbox, at)
        await queue(
            db,
            f"digest:{local_day}:{period}",
            event,
            rule,
            title,
            f"**{title}**\n\n{digest.pop('markdown_text')}",
            at,
            digest,
        )


async def countdown(state):
    at = now()
    async with state.sessions() as db, write_transaction(db):
        rule = await db.scalar(select(NotificationRule))
        hours_list = rule.countdown_hours_json
        if not hours_list:
            return
        items = (
            await db.scalars(
                select(Todo).where(
                    Todo.status.in_(ACTIVE),
                    Todo.due_at > at,
                    Todo.due_at <= at + timedelta(hours=max(hours_list)),
                )
            )
        ).all()
        for todo in items:
            remaining = (todo.due_at - at).total_seconds()
            passed = [hours for hours in hours_list if remaining <= hours * 3600]
            if not passed:
                continue
            threshold = min(passed)
            await queue_todo(
                db,
                rule,
                state.settings,
                todo,
                "ddl_countdown",
                f"截止不足 {threshold} 小时",
                at,
                hours=threshold,
            )


BAD_HEALTH = {"offline", "waiting_qr_login", "degraded"}


async def health_check(state):
    at = now()
    async with state.sessions() as db, write_transaction(db):
        rule = await db.scalar(select(NotificationRule))
        adapters = (await db.scalars(select(Adapter).where(Adapter.is_enabled.is_(True)))).all()
        for adapter in adapters:
            previous_heartbeat = adapter.last_heartbeat_at
            push = adapter.ingest_mode == "push"
            # Check every 15s so two missed checks after the 90s threshold fit within two minutes.
            timed_out = push and previous_heartbeat and previous_heartbeat <= at - timedelta(seconds=105)
            if timed_out:
                set_health(db, adapter, "offline", "连续两次心跳检测超时")
            if push and not previous_heartbeat and adapter.created_at <= at - timedelta(seconds=105):
                if not await db.scalar(
                    select(HealthEvent.id).where(HealthEvent.platform == adapter.platform)
                ):
                    db.add(
                        HealthEvent(
                            platform=adapter.platform,
                            prev_status="offline",
                            new_status="offline",
                            reason="采集器启动后未上报心跳",
                            created_at=at - timedelta(seconds=60),
                        )
                    )
            current = await db.scalar(
                select(HealthEvent)
                .where(HealthEvent.platform == adapter.platform)
                .order_by(HealthEvent.created_at.desc(), HealthEvent.id.desc())
                .limit(1)
            )
            if not current:
                continue
            last_alert = await db.scalar(
                select(NotificationLog)
                .where(
                    NotificationLog.event_type.in_(("adapter_offline", "adapter_recovered")),
                    NotificationLog.idempotency_key.contains(f":{adapter.platform}:", autoescape=True),
                )
                .order_by(NotificationLog.created_at.desc())
                .limit(1)
            )
            was_offline = bool(last_alert and last_alert.event_type == "adapter_offline")
            if current.new_status == "online" and not current.alert_sent and was_offline:
                event, title = "adapter_recovered", f"{adapter.display_name}采集已恢复"
                body = f"{adapter.display_name} 已恢复在线。"
            elif (
                current.new_status in BAD_HEALTH
                and (current.created_at <= at - timedelta(seconds=60) or timed_out)
                and (not last_alert or not was_offline or last_alert.created_at <= at - timedelta(hours=2))
            ):
                event, title = "adapter_offline", f"{adapter.display_name}采集端异常"
                body = f"{adapter.display_name}：{current.reason or current.new_status}"
                if adapter.platform == "wechat_linux":
                    body += "\n如需重新扫码，请通过 SSH 隧道连接 127.0.0.1:16080。"
            else:
                continue
            key = f"{event}:{adapter.platform}:{current.id}:{int(at.timestamp()) // 7200}"
            await queue(
                db,
                key,
                event,
                rule,
                title,
                body,
                at,
                {"platform": adapter.platform, "health_status": adapter.health_status},
                "high",
            )
            current.alert_sent = True


async def batch_tick(state):
    await consume_one(state.sessions, state.settings, state.llm)


async def backup_job(settings):
    await asyncio.to_thread(backup, settings)


def schedule_digests(scheduler, state, rule):
    for period in ("morning", "evening"):
        cron = getattr(rule, f"{period}_digest_cron")
        scheduler.add_job(
            daily,
            CronTrigger.from_crontab(cron, timezone=state.settings.tz),
            args=(state, period),
            id=f"digest_{period}",
            replace_existing=True,
            misfire_grace_time=300,
        )


def start(state, rule):
    scheduler = AsyncIOScheduler(
        timezone=state.settings.tz, job_defaults={"coalesce": True, "max_instances": 1}
    )
    scheduler.add_job(batch_tick, "interval", seconds=5, args=(state,), id="extract")
    scheduler.add_job(state.notifier.run_pending, "interval", seconds=5, id="deliver")
    scheduler.add_job(countdown, "interval", seconds=60, args=(state,), id="countdown")
    scheduler.add_job(health_check, "interval", seconds=15, args=(state,), id="health")
    scheduler.add_job(purge, "cron", hour=3, minute=15, args=(state.sessions, state.settings), id="retention")
    scheduler.add_job(backup_job, "cron", hour=3, minute=30, args=(state.settings,), id="backup")
    schedule_digests(scheduler, state, rule)
    scheduler.start()
    return scheduler
