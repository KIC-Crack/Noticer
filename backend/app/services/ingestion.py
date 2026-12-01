from datetime import timedelta

from sqlalchemy import select

from app.db.models import Batch, Channel, RawMessage, Todo, TodoRevision, TodoSource
from app.db.session import new_id, now
from app.services.aggregator import enqueue
from app.services.media import channel_directory, media_id_valid
from app.services.rule_engine import evaluate


async def find_channel(db, platform, channel_id):
    return await db.scalar(
        select(Channel).where(
            Channel.platform == platform,
            Channel.external_channel_id == channel_id,
        )
    )


async def sync_channels(db, platform, channels):
    existing = {
        row.external_channel_id: row
        for row in (await db.scalars(select(Channel).where(Channel.platform == platform))).all()
    }
    at = now()
    for item in channels:
        row = existing.get(item.external_channel_id)
        if row is None:
            row = Channel(platform=platform, external_channel_id=item.external_channel_id)
            db.add(row)
            existing[item.external_channel_id] = row
        row.display_name = item.display_name
        row.channel_type = item.channel_type
        row.member_count = item.member_count
        row.last_synced_at = at


async def recall(db, original, event_id):
    if original.filter_reason == "recalled":
        return
    if original.batch_id and original.process_status == "queued_batch":
        batch = await db.get(Batch, original.batch_id)
        if batch and batch.status in {"accumulating", "processing"}:
            batch.message_count -= 1
            if not batch.message_count:
                batch.status = "skipped"
        original.batch_id = None
        original.process_status = "filtered_out"
    original.filter_reason = "recalled"
    original.msg_type = "recalled"
    todos = (
        await db.scalars(select(Todo).join(TodoSource).where(TodoSource.raw_message_id == original.id))
    ).all()
    for todo in todos:
        old = todo.requires_manual_check
        todo.requires_manual_check = True
        todo.manual_check_reason = "原群通知已撤回，请核实该事项是否仍有效"
        todo.version += 1
        db.add(
            TodoRevision(
                todo_id=todo.id,
                actor="system",
                action="updated",
                trigger_msg_id=event_id,
                summary=todo.manual_check_reason,
                diff_json={"requires_manual_check": {"old": old, "new": True}},
            )
        )


async def ingest_batch(db, adapter, payload, config, settings):
    at = now()
    results = []
    accepted = False
    for item in payload.messages:
        result = {"external_msg_id": item.external_msg_id, "status": "rejected"}
        results.append(result)
        if item.platform != adapter.platform:
            result["reason"] = "platform_mismatch"
            continue
        channel = await find_channel(db, item.platform, item.external_channel_id)
        if channel is None or not channel.is_enabled:
            result["reason"] = "channel_disabled"
            continue
        old = await db.scalar(
            select(RawMessage).where(
                RawMessage.platform == item.platform,
                RawMessage.external_msg_id == item.external_msg_id,
            )
        )
        if old:
            result.update(status="duplicate", raw_message_id=old.id)
            continue
        if item.msg_type == "recalled" and not item.recalled_external_msg_id:
            result["reason"] = "missing_recall_target"
            continue
        passed, reason = evaluate(item, channel)
        media = item.media.model_dump(exclude_none=True) if item.media else {}
        if item.card:
            media.update(card_type=item.card.card_type, app_name=item.card.app_name)
        if item.quote:
            media["quote_sender_name"] = item.quote.sender_name
        path = None
        media_id = media.get("media_id")
        if (
            passed
            and item.msg_type == "image"
            and channel.filter_rules_json.get("enable_image_vision", True)
            and media_id
            and media_id_valid(media_id)
        ):
            file = (
                channel_directory(settings.media_cache_dir, item.platform, item.external_channel_id)
                / media_id
            )
            if file.is_file():
                path = file.relative_to(settings.media_cache_dir).as_posix()
        msg = RawMessage(
            id=new_id(),
            platform=item.platform,
            external_msg_id=item.external_msg_id,
            channel_id=channel.id,
            sender_external_id=item.sender_external_id,
            sender_name=item.sender_name,
            msg_type=item.msg_type,
            content_text=item.content_text,
            quote_excerpt=item.quote.excerpt if item.quote else None,
            quote_msg_ext_id=item.recalled_external_msg_id
            or (item.quote.external_msg_id if item.quote else None),
            card_title=item.card.title if item.card else None,
            card_description=item.card.description if item.card else None,
            card_url=item.card.url if item.card else None,
            media_meta_json=media,
            media_local_path=path,
            is_at_all=item.is_at_all,
            is_at_me=item.is_at_me,
            is_announcement=item.is_announcement or item.msg_type == "announcement",
            sent_at=item.sent_at,
            received_at=at,
            expires_at=at + timedelta(days=config.retention_days),
            process_status="filtered_out",
            filter_reason=reason,
        )
        if item.msg_type == "recalled":
            db.add(msg)
            await db.flush()
            original = await db.scalar(
                select(RawMessage).where(
                    RawMessage.platform == item.platform,
                    RawMessage.channel_id == channel.id,
                    RawMessage.external_msg_id == item.recalled_external_msg_id,
                    RawMessage.id != msg.id,
                )
            )
            if original:
                await recall(db, original, msg.id)
        else:
            earlier_recall = await db.scalar(
                select(RawMessage.id)
                .where(
                    RawMessage.channel_id == channel.id,
                    RawMessage.msg_type == "recalled",
                    RawMessage.filter_reason == "recalled_event",
                    RawMessage.quote_msg_ext_id == item.external_msg_id,
                )
                .limit(1)
            )
            if earlier_recall:
                msg.msg_type = msg.filter_reason = "recalled"
            elif passed:
                await enqueue(db, msg, channel, at)
            db.add(msg)
        result.update(status="accepted", raw_message_id=msg.id, filter_reason=msg.filter_reason)
        accepted = True
    if accepted:
        adapter.last_message_at = at
    adapter.cursor_state_json = payload.cursor_snapshot
    return {"results": results}
