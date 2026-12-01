from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from app.api.channels import adapter_info
from app.api.common import DB, APIError
from app.api.settings import TestNotification, run_test_notification
from app.api.todos import transition
from app.db.models import Adapter, TodoRevision
from app.db.security import bearer, digest, matches
from app.db.session import write_transaction
from app.schemas import Confirm, Dismiss, TodoCreate
from app.services import todos
from app.services.digest_builder import build_digest


async def authorize(request: Request):
    secret = request.app.state.settings.noticer_muse_api_token
    token = bearer(request)
    if not secret or not token or not matches(token, digest(secret.get_secret_value())):
        raise APIError(401, "AGENT_UNAUTHORIZED", "Muse 凭据无效")


router = APIRouter(prefix="/api/v1/agent", dependencies=[Depends(authorize)])


@router.get("/digest")
async def digest_view(request: Request, db: DB, scope: Literal["today", "upcoming", "all"] = "today"):
    return await build_digest(db, request.app.state.settings.tz, scope)


@router.get("/todos")
async def listing(
    request: Request,
    db: DB,
    status: str = "todo,in_progress",
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    rows = (await db.scalars(todos.query_todos(status, q=q).limit(limit))).all()
    tz = request.app.state.settings.tz
    fields = (
        "id",
        "short_id",
        "title",
        "status",
        "due_at",
        "priority",
        "primary_channel_name",
        "confidence",
        "ai_reasoning",
        "requires_manual_check",
        "manual_check_reason",
    )
    ids = await todos.short_ids(db, (todo.id for todo in rows))
    items = []
    for todo in rows:
        item = {key: value for key, value in todos.todo_dict(todo).items() if key in fields}
        item["short_id"] = ids[todo.id]
        item["due_local"] = todo.due_at.astimezone(tz).strftime("%Y-%m-%d %H:%M") if todo.due_at else None
        items.append(item)
    return {"items": items}


@router.post("/todos", status_code=201)
async def create(payload: TodoCreate, db: DB):
    async with write_transaction(db):
        todo = await todos.create(db, "muse_agent", todos.fields(payload))
        return {**todos.todo_dict(todo), "short_id": (await todos.short_ids(db, [todo.id]))[todo.id]}


@router.post("/todos/{todo_id}/complete")
async def complete(todo_id: str, db: DB):
    return await transition(db, todo_id, "complete", "muse_agent")


@router.post("/todos/{todo_id}/confirm")
async def confirm(todo_id: str, db: DB, payload: Confirm | None = None):
    return await transition(db, todo_id, "confirm", "muse_agent", payload)


@router.post("/todos/{todo_id}/dismiss")
async def dismiss(todo_id: str, db: DB, payload: Dismiss | None = None):
    return await transition(db, todo_id, "dismiss", "muse_agent", payload)


@router.get("/status")
async def status(request: Request, db: DB):
    tz = request.app.state.settings.tz
    adapter = await db.scalar(select(Adapter).where(Adapter.platform == "wechat_linux"))
    start, _ = todos.day_bounds(tz)
    extracted = await db.scalar(
        select(func.count(TodoRevision.id)).where(
            TodoRevision.created_at >= start,
            TodoRevision.actor == "ai",
            TodoRevision.action == "created",
        )
    )
    return {
        "status": "ok",
        "timezone": tz.key,
        "wechat_linux": await adapter_info(db, adapter),
        "extracted_today": extracted,
        **await todos.summary(db, tz),
    }


@router.post("/test-notify")
async def test_notify(request: Request, db: DB, payload: TestNotification | None = None):
    return await run_test_notification(payload, request, db)
