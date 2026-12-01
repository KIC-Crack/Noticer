import asyncio
import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from sqlalchemy import select

from app.api.common import DB, APIError
from app.db.models import Adapter, Channel, HealthEvent
from app.db.security import bearer, matches
from app.db.session import new_id, now, write_transaction
from app.schemas import ChannelSync, Heartbeat, IngestRequest, Platform
from app.services.configuration import load_config
from app.services.ingestion import find_channel, ingest_batch, sync_channels
from app.services.media import MAX_IMAGE, channel_directory, verify_image

router = APIRouter(prefix="/internal/v1")


async def authenticate(db, platform, request):
    token = bearer(request)
    adapter = await db.scalar(
        select(Adapter).where(Adapter.platform == platform, Adapter.is_enabled.is_(True))
    )
    if not token or not adapter or not matches(token, adapter.token_hash):
        raise APIError(401, "ADAPTER_UNAUTHORIZED", "采集器凭据无效")
    return adapter


def set_health(db, adapter, status, detail):
    if adapter.health_status != status:
        db.add(
            HealthEvent(
                platform=adapter.platform, prev_status=adapter.health_status, new_status=status, reason=detail
            )
        )
        adapter.health_status = status
    adapter.status_detail = detail


@router.post("/adapters/{platform}/heartbeat")
async def heartbeat(platform: Platform, payload: Heartbeat, request: Request, db: DB):
    async with write_transaction(db):
        adapter = await authenticate(db, platform, request)
        set_health(db, adapter, payload.health_status, payload.status_detail)
        adapter.last_heartbeat_at = now()
        if payload.last_message_at is not None:
            if adapter.last_message_at is None or payload.last_message_at > adapter.last_message_at:
                adapter.last_message_at = payload.last_message_at
        if payload.cursor_snapshot is not None:
            adapter.cursor_state_json = payload.cursor_snapshot
        if payload.metrics:
            adapter.config_json = {**adapter.config_json, "metrics": payload.metrics}
    return {"status": "ok"}


@router.post("/adapters/{platform}/channels/sync")
async def sync(platform: Platform, payload: ChannelSync, request: Request, db: DB):
    async with write_transaction(db):
        await authenticate(db, platform, request)
        await sync_channels(db, platform, payload.channels)
    return {"synced": len(payload.channels)}


@router.get("/adapters/{platform}/whitelist")
async def whitelist(platform: Platform, request: Request, db: DB):
    await authenticate(db, platform, request)
    rows = (
        await db.scalars(
            select(Channel)
            .where(
                Channel.platform == platform,
                Channel.is_enabled.is_(True),
            )
            .order_by(Channel.external_channel_id)
        )
    ).all()
    channels = [
        {
            "external_channel_id": row.external_channel_id,
            "channel_type": row.channel_type,
            "display_name": row.alias_name or row.display_name,
            "enable_image_vision": row.filter_rules_json.get("enable_image_vision", True),
            "updated_at": row.updated_at.isoformat(),
        }
        for row in rows
    ]
    version = hashlib.sha256(json.dumps(channels, sort_keys=True).encode()).hexdigest()
    tag = f'"{version}"'
    headers = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if tag in request.headers.get("If-None-Match", "").split(", "):
        return Response(status_code=304, headers=headers)
    return Response(
        json.dumps({"version": version, "channels": channels}), media_type="application/json", headers=headers
    )


@router.post("/ingest/media")
async def upload_media(
    request: Request,
    db: DB,
    platform: Annotated[Platform, Form()],
    external_channel_id: Annotated[str, Form(min_length=1, max_length=128)],
    file: Annotated[UploadFile, File()],
):
    await authenticate(db, platform, request)
    channel = await find_channel(db, platform, external_channel_id)
    if (
        not channel
        or not channel.is_enabled
        or not channel.filter_rules_json.get("enable_image_vision", True)
    ):
        raise APIError(403, "CHANNEL_DISABLED", "该频道未启用图片采集")
    content = await file.read(MAX_IMAGE + 1)
    if len(content) > MAX_IMAGE:
        raise APIError(413, "MEDIA_TOO_LARGE", "图片大小上限为 10 MB")
    if not await asyncio.to_thread(verify_image, content, file.content_type):
        raise APIError(415, "MEDIA_UNSUPPORTED", "仅支持有效的 JPEG、PNG、GIF 和 WebP 图片")
    root = request.app.state.settings.media_cache_dir
    folder = channel_directory(root, platform, external_channel_id)
    folder.mkdir(parents=True, exist_ok=True)
    media_id = new_id()
    temporary = folder / f"{media_id}.tmp"
    try:
        await asyncio.to_thread(temporary.write_bytes, content)
        temporary.replace(folder / media_id)
    finally:
        temporary.unlink(missing_ok=True)
    return {"media_id": media_id}


@router.post("/ingest/messages")
async def messages(payload: IngestRequest, request: Request, db: DB):
    settings = request.app.state.settings
    async with write_transaction(db):
        adapter = await authenticate(db, payload.platform, request)
        config = await load_config(db, settings)
        return await ingest_batch(db, adapter, payload, config, settings)
