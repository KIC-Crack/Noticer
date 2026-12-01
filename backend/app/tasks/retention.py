import argparse
import asyncio
from datetime import timedelta

from sqlalchemy import delete, or_, select, text, update

from app.config import Settings
from app.db.models import Batch, LLMCallLog, NotificationLog, RawMessage
from app.db.session import make_engine, now, sessions, write_transaction
from app.services.configuration import load_config
from app.services.media import media_path


async def purge(factory, settings):
    at = now()
    async with factory() as db:
        config = await load_config(db, settings)
    cutoff = at - timedelta(days=config.retention_days)
    long_cutoff = at - timedelta(days=max(90, config.retention_days))
    purged = 0
    while True:
        async with factory() as db, write_transaction(db):
            raw_items = (
                await db.scalars(
                    select(RawMessage)
                    .where(
                        RawMessage.process_status != "purged",
                        or_(RawMessage.expires_at <= at, RawMessage.received_at <= cutoff),
                    )
                    .limit(500)
                )
            ).all()
            if not raw_items:
                break
            for row in raw_items:
                path = media_path(settings.media_cache_dir, row.media_local_path)
                if path:
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                row.content_text = row.vision_text = row.media_local_path = None
                row.quote_excerpt = row.card_title = row.card_description = row.card_url = None
                row.media_meta_json = {}
                row.process_status = "purged"
            purged += len(raw_items)
    async with factory() as db, write_transaction(db):
        await db.execute(
            update(Batch)
            .where(Batch.created_at <= cutoff)
            .values(
                merged_prompt_text=None,
                ai_decision_json=None,
            )
        )
        await db.execute(
            delete(RawMessage).where(
                RawMessage.process_status == "purged",
                RawMessage.received_at <= long_cutoff,
            )
        )
        await db.execute(delete(LLMCallLog).where(LLMCallLog.created_at <= at - timedelta(days=90)))
        await db.execute(
            delete(NotificationLog).where(
                NotificationLog.created_at <= at - timedelta(days=90),
                NotificationLog.status.in_(("sent", "fallback_sent", "failed")),
            )
        )
        root = settings.media_cache_dir.resolve()
        referenced = set(
            (
                await db.scalars(
                    select(RawMessage.media_local_path).where(
                        RawMessage.media_local_path.is_not(None),
                    )
                )
            ).all()
        )
        # Uploads that never made it into a message are also subject to retention.
        await asyncio.to_thread(remove_orphans, root, referenced, cutoff.timestamp())
        if at.astimezone(settings.tz).weekday() == 6 and db.get_bind().dialect.name == "sqlite":
            await db.execute(text("PRAGMA optimize"))
    return purged


def remove_orphans(root, referenced, cutoff):
    for candidate in root.glob("*/*/*"):
        if candidate.is_file() and candidate.stat().st_mtime <= cutoff:
            if candidate.relative_to(root).as_posix() not in referenced:
                safe = media_path(root, candidate)
                if safe:
                    safe.unlink(missing_ok=True)


async def run():
    settings = Settings()
    engine = make_engine(settings.database_url)
    try:
        print(await purge(sessions(engine), settings))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-now", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(run())
