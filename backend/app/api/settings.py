from datetime import timedelta
from typing import Annotated, Literal

from apscheduler.triggers.cron import CronTrigger
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import func, select

from app.api.auth import web_only
from app.api.common import DB, APIError, Page, PageSize, paginate
from app.db.models import LLMCallLog, NotificationLog, NotificationRule, RawMessage
from app.db.session import new_id, now, write_transaction
from app.schemas import NotifyChannel
from app.services.configuration import RuntimeConfig, load_config, public_config, save_config
from app.services.llm_client import LLMError
from app.services.notifier import queue

router = APIRouter(prefix="/api/v1", dependencies=web_only)


class TestModel(BaseModel):
    target: Literal["text", "vision"]


class ProbeResult(BaseModel):
    ok: bool


class TestNotification(BaseModel):
    channel: NotifyChannel | None = None


ClockValue = Annotated[str, StringConstraints(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]


class Rules(BaseModel):
    morning_digest_cron: str = Field("30 8 * * *", max_length=64)
    evening_digest_cron: str = Field("0 21 * * *", max_length=64)
    urgent_ddl_hours: int = Field(24, ge=1, le=168)
    countdown_hours: list[Annotated[int, Field(ge=1, le=168)]] = Field(
        default_factory=lambda: [24, 2],
        max_length=10,
    )
    quiet_hours_start: ClockValue | None = "23:30"
    quiet_hours_end: ClockValue | None = "07:30"
    digest_include_inbox: bool = True
    primary_channel: NotifyChannel = "muse_ilink"
    fallback_channel: NotifyChannel | None = "smtp"

    @field_validator("morning_digest_cron", "evening_digest_cron")
    @classmethod
    def valid_cron(cls, value):
        CronTrigger.from_crontab(value, timezone="UTC")
        return value


def public_rule(row):
    data = row.as_dict()
    data["countdown_hours"] = data.pop("countdown_hours_json")
    return data


@router.get("/settings")
async def get_settings(request: Request, db: DB):
    settings = request.app.state.settings
    data = public_config(await load_config(db, settings))
    backups = sorted(settings.backup_dir.glob("noticer_*.db.gz"))
    data["latest_backup"] = backups[-1].name if backups else None
    return data


@router.put("/settings")
async def put_settings(payload: RuntimeConfig, request: Request, db: DB):
    settings = request.app.state.settings
    async with write_transaction(db):
        await save_config(db, settings, payload)
    return public_config(await load_config(db, settings))


@router.post("/settings/test-llm")
async def test_llm(payload: TestModel, request: Request, db: DB):
    from time import monotonic

    config = await load_config(db, request.app.state.settings)
    profile = config.text_profile if payload.target == "text" else config.vision_profile
    content = '仅回复 JSON 对象 {"ok": true}。'
    if payload.target == "vision":
        import base64
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), "white").save(buffer, "PNG")
        content = [
            {"type": "text", "text": content},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
                },
            },
        ]
    begun = monotonic()
    try:
        await request.app.state.llm.call(
            profile,
            [{"role": "user", "content": content}],
            ProbeResult,
            "vision_ocr" if payload.target == "vision" else "extract_todo",
        )
    except LLMError as exc:
        raise APIError(502, "LLM_UPSTREAM_ERROR", str(exc)) from None
    return {"status": "ok", "latency_ms": int((monotonic() - begun) * 1000)}


async def run_test_notification(payload, request, db):
    async with write_transaction(db):
        rule = await db.scalar(select(NotificationRule))
        row = await queue(
            db,
            f"test:{new_id()}",
            "system_alert",
            rule,
            "Noticer 测试推送",
            "这是一条 Noticer 测试推送。",
            now(),
            severity="high",
            channel=payload.channel if payload else None,
        )
    await request.app.state.notifier.run_pending(row.id, test=True)
    await db.refresh(row)
    return {
        key: row.as_dict()[key]
        for key in ("status", "channel", "attempt_count", "last_error", "idempotency_key")
    }


@router.post("/settings/test-notify")
async def test_notify(payload: TestNotification, request: Request, db: DB):
    return await run_test_notification(payload, request, db)


@router.get("/notification-rules")
async def get_rules(db: DB):
    return public_rule(await db.scalar(select(NotificationRule)))


@router.put("/notification-rules")
async def put_rules(payload: Rules, request: Request, db: DB):
    async with write_transaction(db):
        row = await db.scalar(select(NotificationRule))
        values = payload.model_dump()
        values["countdown_hours_json"] = sorted(set(values.pop("countdown_hours")), reverse=True)
        for key, value in values.items():
            setattr(row, key, value)
    if request.app.state.scheduler:
        from app.tasks.scheduler import schedule_digests

        schedule_digests(request.app.state.scheduler, request.app.state, row)
    return public_rule(row)


@router.get("/logs/llm")
async def llm_logs(
    db: DB, days: Annotated[int, Query(ge=1, le=90)] = 7, page: Page = 1, page_size: PageSize = 20
):
    where = LLMCallLog.created_at >= now() - timedelta(days=days)
    totals = (
        await db.execute(
            select(func.sum(LLMCallLog.prompt_tokens), func.sum(LLMCallLog.completion_tokens)).where(where)
        )
    ).one()
    entries = await paginate(
        db, select(LLMCallLog).where(where).order_by(LLMCallLog.created_at.desc()), page, page_size
    )
    return {**entries, "prompt_tokens": totals[0] or 0, "completion_tokens": totals[1] or 0}


@router.get("/logs/notifications")
async def notification_logs(db: DB, page: Page = 1, page_size: PageSize = 20):
    return await paginate(
        db, select(NotificationLog).order_by(NotificationLog.created_at.desc()), page, page_size
    )


@router.get("/logs/messages")
async def message_logs(
    db: DB,
    channel_id: Annotated[str | None, Query(max_length=26)] = None,
    process_status: Literal["received", "filtered_out", "queued_batch", "processed", "failed"] | None = None,
    filter_reason: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
):
    statement = select(RawMessage).where(RawMessage.expires_at > now(), RawMessage.process_status != "purged")
    if channel_id:
        statement = statement.where(RawMessage.channel_id == channel_id)
    if process_status:
        statement = statement.where(RawMessage.process_status == process_status)
    if filter_reason:
        statement = statement.where(RawMessage.filter_reason == filter_reason)

    def entry(row):
        excerpt = row.content_text or row.quote_excerpt or row.card_title or row.vision_text or ""
        return {
            "id": row.id,
            "channel_id": row.channel_id,
            "received_at": row.received_at,
            "sender_name": row.sender_name,
            "msg_type": row.msg_type,
            "process_status": row.process_status,
            "filter_reason": row.filter_reason,
            "excerpt": excerpt[:200],
        }

    return await paginate(
        db, statement.order_by(RawMessage.received_at.desc(), RawMessage.id.desc()), 1, limit, entry
    )
