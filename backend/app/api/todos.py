from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import AwareDatetime
from sqlalchemy import select

from app.api.auth import web_only
from app.api.common import DB, APIError, Page, PageSize, paginate
from app.db.models import RawMessage, Todo
from app.db.session import now, write_transaction
from app.schemas import Confirm, Dismiss, Priority, TodoCreate, TodoPatch
from app.services import todos as service
from app.services.media import MIME_BY_FORMAT, media_path

router = APIRouter(prefix="/api/v1", dependencies=web_only)


@router.get("/todos/summary")
async def summary(request: Request, db: DB):
    return await service.summary(db, request.app.state.settings.tz)


@router.get("/todos")
async def listing(
    db: DB,
    status: str = "",
    priority: Priority | None = None,
    category: str | None = None,
    due_before: AwareDatetime | None = None,
    due_after: AwareDatetime | None = None,
    requires_manual_check: bool | None = None,
    q: str | None = None,
    sort: Literal["due_asc", "priority_desc", "updated_desc"] = "due_asc",
    page: Page = 1,
    page_size: PageSize = 20,
):
    statement = service.query_todos(
        status, priority, category, due_before, due_after, requires_manual_check, q, sort
    )
    result = await paginate(db, statement, page, page_size, service.todo_dict)
    await service.attach_excerpts(db, result["items"])
    return result


@router.get("/todos/categories")
async def categories(db: DB):
    values = await db.scalars(select(Todo.category).distinct().order_by(Todo.category))
    return {"items": values.all()}


@router.post("/todos", status_code=201)
async def create(payload: TodoCreate, db: DB):
    async with write_transaction(db):
        todo = await service.create(db, "user_web", service.fields(payload))
    return service.todo_dict(todo)


@router.get("/todos/{todo_id}")
async def detail(todo_id: str, db: DB):
    return await service.detail(db, await service.get_todo(db, todo_id))


@router.patch("/todos/{todo_id}")
async def update(todo_id: str, payload: TodoPatch, db: DB):
    async with write_transaction(db):
        todo = await service.get_todo(db, todo_id)
        if todo.version != payload.version:
            raise APIError(
                409, "TODO_VERSION_CONFLICT", "待办已更新，请刷新后重试", {"current_version": todo.version}
            )
        service.apply_changes(db, todo, "user_web", service.fields(payload))
    return service.todo_dict(todo)


async def transition(db, todo_id, command, actor, payload=None):
    permitted, status = {
        "confirm": ({"pending_confirm"}, "todo"),
        "dismiss": ({"pending_confirm"}, "ignored"),
        "complete": (set(service.ACTIVE), "done"),
        "reopen": ({"done", "ignored", "cancelled"}, "todo"),
    }[command]
    async with write_transaction(db):
        todo = await service.get_todo(db, todo_id, allow_prefix=actor == "muse_agent")
        if todo.status == status:
            return service.todo_dict(todo)
        if todo.status not in permitted:
            raise APIError(409, "TODO_INVALID_TRANSITION", "当前状态无法执行该操作")
        values = service.fields(payload) if command == "confirm" and payload else {}
        values["status"] = status
        note = payload.reason if command == "dismiss" and payload else None
        service.apply_changes(db, todo, actor, values, note)
    return service.todo_dict(todo)


@router.post("/todos/{todo_id}/confirm")
async def confirm(todo_id: str, db: DB, payload: Confirm | None = None):
    return await transition(db, todo_id, "confirm", "user_web", payload)


@router.post("/todos/{todo_id}/dismiss")
async def dismiss(todo_id: str, db: DB, payload: Dismiss | None = None):
    return await transition(db, todo_id, "dismiss", "user_web", payload)


@router.post("/todos/{todo_id}/complete")
async def complete(todo_id: str, db: DB):
    return await transition(db, todo_id, "complete", "user_web")


@router.post("/todos/{todo_id}/reopen")
async def reopen(todo_id: str, db: DB):
    return await transition(db, todo_id, "reopen", "user_web")


@router.get("/media/{raw_msg_id}")
async def media(raw_msg_id: str, db: DB, request: Request):
    row = await db.get(RawMessage, raw_msg_id)
    path = media_path(request.app.state.settings.media_cache_dir, row.media_local_path) if row else None
    if row is None or not path or not path.is_file() or row.expires_at <= now():
        raise APIError(410, "MEDIA_EXPIRED", "原图已失效或按留存策略清理")
    try:
        with Image.open(path) as image:
            mime = MIME_BY_FORMAT.get(image.format)
    except OSError:
        mime = None
    if mime is None:
        raise APIError(410, "MEDIA_EXPIRED", "原图已失效")
    return FileResponse(
        path,
        media_type=mime,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
