from datetime import timedelta

from sqlalchemy import select

from app.db.models import Batch
from app.db.session import new_id, now

MAX_MESSAGES = 20
HARD_CAP = 180


async def enqueue(db, message, channel, at=None):
    at = at or now()
    key = channel.id
    if channel.filter_rules_json.get("group_by_sender"):
        key = f"{key}:{message.sender_external_id}"
    batch = await db.scalar(
        select(Batch)
        .where(
            Batch.group_key == key,
            Batch.status == "accumulating",
            Batch.window_expires_at > at,
            Batch.message_count < MAX_MESSAGES,
            Batch.retry_count == 0,
        )
        .order_by(Batch.window_started_at.desc())
        .limit(1)
    )
    if batch is None:
        batch = Batch(
            id=new_id(),
            channel_id=channel.id,
            group_key=key,
            status="accumulating",
            message_count=0,
            window_started_at=at,
            window_hard_cap_at=at + timedelta(seconds=HARD_CAP),
        )
        db.add(batch)
    batch.message_count += 1
    batch.window_expires_at = (
        at
        if batch.message_count >= MAX_MESSAGES
        else min(at + timedelta(seconds=channel.window_seconds), batch.window_hard_cap_at)
    )
    # Flush the new parent before inserting its first message.
    await db.flush()
    message.batch_id = batch.id
    message.process_status = "queued_batch"
