import httpx
from fastapi import APIRouter, Request
from sqlalchemy import select

from app.api.auth import web_only
from app.api.common import DB, APIError, Page, PageSize, paginate
from app.db.models import Adapter, Channel, HealthEvent
from app.db.session import write_transaction
from app.schemas import ChannelPatch, ChannelType, FilterRules, Platform

router = APIRouter(prefix="/api/v1", dependencies=web_only)


def adapter_dict(row):
    return {key: value for key, value in row.as_dict().items() if key not in {"token_hash", "endpoint_url"}}


async def adapter_info(db, row):
    events = (
        await db.scalars(
            select(HealthEvent)
            .where(HealthEvent.platform == row.platform)
            .order_by(HealthEvent.created_at.desc())
            .limit(10)
        )
    ).all()
    return {**adapter_dict(row), "health_events": [event.as_dict() for event in events]}


@router.get("/adapters")
async def adapters(db: DB):
    rows = (await db.scalars(select(Adapter).order_by(Adapter.is_enabled.desc(), Adapter.platform))).all()
    return [await adapter_info(db, row) for row in rows]


@router.post("/adapters/{platform}/sync-channels")
async def sync(platform: Platform, request: Request, db: DB):
    adapter = await db.scalar(select(Adapter).where(Adapter.platform == platform))
    state = request.app.state
    if adapter and adapter.is_enabled and platform in state.pull_registry.adapters:
        try:
            return await state.pull_registry.sync(state, platform, adapter.config_json)
        except (httpx.HTTPError, OSError, ValueError):
            raise APIError(503, "SIDECAR_UNREACHABLE", "无法同步采集器频道") from None
    secret = state.settings.noticer_bridge_secret
    if not adapter or not adapter.is_enabled or not adapter.endpoint_url or not secret:
        raise APIError(503, "SIDECAR_UNREACHABLE", "采集器未配置或不可用")
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        try:
            response = await client.post(
                f"{adapter.endpoint_url.rstrip('/')}/actions/sync-channels",
                headers={"X-Bridge-Secret": secret.get_secret_value()},
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise APIError(503, "SIDECAR_UNREACHABLE", "无法同步采集器频道") from None


def channel_dict(row):
    data = row.as_dict()
    data["filter_rules"] = FilterRules.model_validate(data.pop("filter_rules_json")).model_dump()
    return data


@router.get("/channels")
async def listing(
    db: DB,
    platform: Platform | None = None,
    is_enabled: bool | None = None,
    channel_type: ChannelType | None = None,
    q: str | None = None,
    page: Page = 1,
    page_size: PageSize = 20,
):
    statement = select(Channel)
    if platform is not None:
        statement = statement.where(Channel.platform == platform)
    if is_enabled is not None:
        statement = statement.where(Channel.is_enabled == is_enabled)
    if channel_type is not None:
        statement = statement.where(Channel.channel_type == channel_type)
    if q:
        statement = statement.where(
            Channel.display_name.contains(q, autoescape=True)
            | Channel.alias_name.contains(q, autoescape=True),
        )
    return await paginate(
        db,
        statement.order_by(Channel.is_enabled.desc(), Channel.display_name, Channel.id),
        page,
        page_size,
        channel_dict,
    )


@router.patch("/channels/{channel_id}")
async def update(channel_id: str, payload: ChannelPatch, db: DB):
    async with write_transaction(db):
        row = await db.get(Channel, channel_id)
        if row is None:
            raise APIError(404, "CHANNEL_NOT_FOUND", "未找到频道")
        updates = payload.model_dump(exclude_unset=True)
        rules = updates.pop("filter_rules", None)
        for key, value in updates.items():
            if value is not None or key in {"alias_name", "default_category"}:
                setattr(row, key, value or None if key in {"alias_name", "default_category"} else value)
        if rules is not None:
            row.filter_rules_json = rules
    return channel_dict(row)
