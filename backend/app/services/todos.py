from datetime import datetime, time, timedelta

from fastapi.encoders import jsonable_encoder
from sqlalchemy import case, func, or_, select

from app.api.common import APIError
from app.db.models import RawMessage, Todo, TodoRevision, TodoSource
from app.db.session import new_id, now

ACTIVE = ("todo", "in_progress")
ACTIONABLE = (*ACTIVE, "pending_confirm")
PRIORITIES = ("urgent", "high", "medium", "low")
STATUSES = (*ACTIONABLE, "done", "ignored", "cancelled")
TRANSITIONS = {
    "pending_confirm": {"todo", "ignored", "cancelled"},
    "todo": {"in_progress", "done", "ignored", "cancelled"},
    "in_progress": {"todo", "done", "cancelled", "ignored"},
    "done": {"todo"},
    "ignored": {"todo"},
    "cancelled": {"todo"},
}


def todo_dict(todo):
    data = todo.as_dict()
    data["tags"] = data.pop("tags_json")
    data["short_id"] = todo.id[:8]
    data["latest_channel_name"] = todo.primary_channel_name
    return data


async def short_ids(db, todo_ids):
    ids = set(todo_ids)
    if not ids:
        return {}
    prefix = func.substr(Todo.id, 1, 8)
    count = dict(
        (
            await db.execute(
                select(prefix, func.count())
                .where(
                    prefix.in_({identifier[:8] for identifier in ids}),
                )
                .group_by(prefix)
            )
        ).all()
    )
    return {
        identifier: identifier[:8] if count.get(identifier[:8]) == 1 else identifier for identifier in ids
    }


async def attach_excerpts(db, items):
    if not items:
        return
    # Match the first chronological source in the detail view. Row numbers keep this a single batch query.
    sources = (
        select(
            TodoSource.todo_id,
            TodoSource.excerpt_snapshot,
            func.row_number()
            .over(partition_by=TodoSource.todo_id, order_by=(TodoSource.sent_at, TodoSource.id))
            .label("rank"),
        )
        .where(TodoSource.todo_id.in_([item["id"] for item in items]))
        .subquery()
    )
    excerpts = dict(
        (
            await db.execute(select(sources.c.todo_id, sources.c.excerpt_snapshot).where(sources.c.rank == 1))
        ).all()
    )
    for item in items:
        item["latest_excerpt"] = excerpts.get(item["id"])


def query_todos(
    status,
    priority=None,
    category=None,
    due_before=None,
    due_after=None,
    requires_manual_check=None,
    q=None,
    sort="due_asc",
    due_exclude=None,
):
    statement = select(Todo)
    if status:
        statuses = [part.strip() for part in status.split(",")]
        if any(part not in STATUSES for part in statuses):
            raise APIError(422, "VALIDATION_ERROR", "待办状态无效")
        statement = statement.where(Todo.status.in_(statuses))
    if priority:
        statement = statement.where(Todo.priority == priority)
    if category:
        statement = statement.where(Todo.category == category)
    if due_before is not None:
        statement = statement.where(Todo.due_at <= due_before)
    if due_after is not None:
        statement = statement.where(Todo.due_at >= due_after)
    if due_exclude is not None:
        statement = statement.where(Todo.due_at < due_exclude)
    if requires_manual_check is not None:
        statement = statement.where(Todo.requires_manual_check == requires_manual_check)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        match = f"%{escaped}%"
        statement = statement.where(
            or_(
                Todo.title.ilike(match, escape="\\"),
                Todo.description.ilike(match, escape="\\"),
                Todo.primary_channel_name.ilike(match, escape="\\"),
                Todo.id.in_(
                    select(TodoSource.todo_id).where(TodoSource.channel_name.ilike(match, escape="\\"))
                ),
            )
        )
    order = {
        "priority_desc": case(
            {priority: index for index, priority in enumerate(PRIORITIES)}, value=Todo.priority
        ),
        "due_asc": Todo.due_at.asc().nulls_last(),
        "updated_desc": Todo.updated_at.desc(),
    }[sort]
    return statement.order_by(order, Todo.updated_at.desc(), Todo.id)


def day_bounds(tz, at=None):
    at = at or now()
    local_day = at.astimezone(tz).date()
    return datetime.combine(local_day, time.min, tz), datetime.combine(
        local_day + timedelta(days=1), time.min, tz
    )


async def summary(db, tz, at=None):
    at = at or now()
    start, end = day_bounds(tz, at)
    rows = (
        await db.execute(
            select(Todo.status, Todo.due_at, Todo.completed_at).where(
                or_(Todo.status.in_(ACTIONABLE), Todo.completed_at >= start),
            )
        )
    ).all()
    active = [row.due_at for row in rows if row.status in ACTIVE]
    return {
        "overdue": sum(bool(due and due < at) for due in active),
        "due_today": sum(bool(due and start <= due < end) for due in active),
        "due_7d": sum(bool(due and at <= due < end + timedelta(days=6)) for due in active),
        "inbox_pending": sum(row.status == "pending_confirm" for row in rows),
        "active_total": len(active),
        "done_today": sum(
            bool(row.status == "done" and row.completed_at and row.completed_at >= start) for row in rows
        ),
    }


async def get_todo(db, todo_id, allow_prefix=False):
    if allow_prefix and 8 <= len(todo_id) < 26 and todo_id.isalnum() and todo_id.isascii():
        matches = (await db.scalars(select(Todo).where(Todo.id.startswith(todo_id.upper())).limit(2))).all()
        if len(matches) == 1:
            return matches[0]
        if len(matches) == 2:
            raise APIError(409, "TODO_PREFIX_AMBIGUOUS", "编号对应多条待办，请使用完整编号")
    todo = await db.get(Todo, todo_id.upper())
    if todo is None:
        raise APIError(404, "TODO_NOT_FOUND", "未找到待办")
    return todo


def fields(body):
    source = body.model_dump(mode="python", exclude_unset=True, exclude={"version"})
    clean = {}
    for key, value in source.items():
        if value is not None or key in {"due_at", "action_url"}:
            clean["tags_json" if key == "tags" else key] = (
                str(value) if key == "action_url" and value else value
            )
    if "due_at" in clean and "due_precision" not in clean:
        clean["due_precision"] = "exact_minute" if clean["due_at"] else "none"
    return clean


def due_fields(values, existing=None):
    due_at = values.get("due_at", existing.due_at if existing else None)
    precision = values.get("due_precision", existing.due_precision if existing else "none")
    if due_at and precision in {"none", "fuzzy"}:
        values["due_precision"] = "exact_minute"
    elif not due_at and precision in {"exact_minute", "exact_date"}:
        values["due_precision"] = "none"


def add_revision(db, todo, actor, action, summary_text, diff=None, trigger_id=None):
    db.add(
        TodoRevision(
            todo_id=todo.id,
            actor=actor,
            action=action,
            summary=summary_text[:255],
            diff_json=jsonable_encoder(diff or {}),
            trigger_msg_id=trigger_id,
        )
    )


async def create(db, actor, values, trigger_id=None):
    due_fields(values)
    todo = Todo(id=new_id(), **values)
    db.add(todo)
    await db.flush()
    add_revision(db, todo, actor, "created", "新建待办", trigger_id=trigger_id)
    return todo


def apply_changes(db, todo, actor, changes, note=None, trigger_id=None):
    due_fields(changes, todo)
    status = changes.get("status")
    if status and status != todo.status:
        if status not in TRANSITIONS[todo.status]:
            raise APIError(409, "TODO_INVALID_TRANSITION", "当前状态无法执行该操作")
        changes["completed_at"] = now() if status == "done" else None
    diff = {}
    for key, value in changes.items():
        previous = getattr(todo, key)
        if value != previous:
            diff[key] = {"old": previous, "new": value}
            setattr(todo, key, value)
    if diff:
        if "due_at" in diff:
            action = "ddl_changed"
            default = "截止时间已更新"
        elif "status" in diff:
            action = "status_changed"
            default = "待办状态已更新"
        else:
            action = "updated"
            default = "待办内容已更新"
        todo.version += 1
        add_revision(db, todo, actor, action, note or default, diff, trigger_id)
    return diff


async def detail(db, todo):
    pairs = (
        await db.execute(
            select(TodoSource, RawMessage)
            .outerjoin(RawMessage)
            .where(
                TodoSource.todo_id == todo.id,
            )
            .order_by(TodoSource.sent_at, TodoSource.id)
        )
    ).all()
    sources = []
    at = now()
    for source, raw in pairs:
        entry = source.as_dict()
        available = raw is not None and raw.process_status != "purged" and raw.expires_at > at
        entry["expired"] = not available
        entry["recalled"] = raw is not None and raw.filter_reason == "recalled"
        if available:
            entry.update(
                content_text=raw.content_text,
                quote_excerpt=raw.quote_excerpt,
                vision_text=raw.vision_text,
                card_title=raw.card_title,
                card_url=raw.card_url,
                media_url=f"/api/v1/media/{raw.id}" if raw.media_local_path else None,
            )
        sources.append(entry)
    revisions = (
        await db.scalars(
            select(TodoRevision)
            .where(TodoRevision.todo_id == todo.id)
            .order_by(TodoRevision.created_at.desc(), TodoRevision.id.desc())
        )
    ).all()
    return {**todo_dict(todo), "sources": sources, "revisions": [row.as_dict() for row in revisions]}
