import hashlib
import re

from rapidfuzz import fuzz
from sqlalchemy import select

from app.db.models import NotificationRule, Todo, TodoSource
from app.db.session import now
from app.services.multimodal import format_message
from app.services.notifier import queue_todo
from app.services.todos import ACTIONABLE, PRIORITIES, add_revision, apply_changes, create


def normalized(title):
    title = re.sub("通知|各位同学|请", "", title.casefold())
    return re.sub(r"[\W_]+", "", title)


def similarity(one, two):
    # Preserve the distinction between recurring assignments with different numbers.
    numbers = r"\d+|第[一二三四五六七八九十百两零〇]+"
    if re.findall(numbers, one) != re.findall(numbers, two):
        return 0
    return fuzz.token_set_ratio(normalized(one), normalized(two))


def priority_for(action, at, fallback="medium"):
    severity = PRIORITIES.index(action.priority if "priority" in action.model_fields_set else fallback)
    if action.due_at:
        hours = (action.due_at - at).total_seconds() / 3600
        if 0 <= hours < 12:
            severity = 0
        elif 12 <= hours <= 48:
            severity = min(severity, 1)
    if any(
        key in f"{action.title or ''} {action.description or ''}"
        for key in ("逾期作废", "强制", "必交", "考试", "答辩")
    ):
        severity = min(severity, 1)
    return PRIORITIES[severity]


async def duplicate(db, action, channel):
    name = channel.alias_name or channel.display_name
    candidates = (
        await db.scalars(
            select(Todo).where(
                Todo.status.in_(ACTIONABLE),
                Todo.primary_channel_name != "",
                Todo.primary_channel_name != name,
            )
        )
    ).all()
    best = None
    best_score = 84.99
    for todo in candidates:
        if bool(action.due_at) != bool(todo.due_at):
            continue
        if todo.due_at and abs((todo.due_at - action.due_at).total_seconds()) > 86400:
            continue
        score = similarity(todo.title, action.title)
        if score > best_score:
            best, best_score = todo, score
    return best


async def sources(db, todo, channel, messages, role):
    existing = set(
        (await db.scalars(select(TodoSource.raw_message_id).where(TodoSource.todo_id == todo.id))).all()
    )
    additions = 0
    for message in messages:
        if message.id in existing:
            continue
        snapshot, _ = format_message(message, message.vision_text or "")
        db.add(
            TodoSource(
                todo_id=todo.id,
                raw_message_id=message.id,
                platform=message.platform,
                channel_name=channel.alias_name or channel.display_name,
                sender_name=message.sender_name,
                source_role=role,
                excerpt_snapshot=(snapshot or "[媒体消息]")[:400],
                sent_at=message.sent_at,
            )
        )
        additions += 1
    todo.source_count += additions
    return additions


def action_values(action, manual):
    values = action.model_dump(
        exclude_unset=True,
        include={
            "title",
            "description",
            "category",
            "tags",
            "due_at",
            "due_precision",
            "due_raw_text",
            "priority",
            "action_url",
            "requires_manual_check",
            "manual_check_reason",
        },
    )
    values = {
        key: value
        for key, value in values.items()
        if value is not None
        or key
        in {
            "due_at",
            "due_raw_text",
            "action_url",
            "manual_check_reason",
        }
    }
    if "tags" in values:
        values["tags_json"] = [tag.strip()[:128] for tag in values.pop("tags") if tag.strip()]
    if values.get("action_url"):
        values["action_url"] = str(values["action_url"])
    if manual:
        values.update(requires_manual_check=True, manual_check_reason="；".join(dict.fromkeys(manual))[:255])
    return values


async def route(db, channel, decision, source_by_id, manual_by_id, config, settings, allowed_targets):
    at = now()
    rule = await db.scalar(select(NotificationRule))
    for action in decision.actions:
        if action.action == "ignore" or action.confidence < config.inbox_threshold:
            continue
        unique_ids = dict.fromkeys(action.source_msg_ids or source_by_id)
        messages = [source_by_id[reference] for reference in unique_ids if reference in source_by_id]
        if not messages:
            continue
        trigger = messages[0].id
        manual = [manual_by_id[msg.id] for msg in messages if msg.id in manual_by_id]
        values = action_values(action, manual)
        if action.action == "create":
            match = await duplicate(db, action, channel)
            if match:
                await merge(db, match, channel, messages, trigger)
                continue
            title_hash = hashlib.sha256(f"{normalized(action.title)}:{action.due_at}".encode()).hexdigest()
            values.update(
                category=values.get("category") or channel.default_category or "未分类",
                status="todo" if action.confidence >= config.auto_accept_threshold else "pending_confirm",
                priority=priority_for(action, at),
                confidence=action.confidence,
                ai_reasoning=action.reasoning,
                semantic_fingerprint=title_hash,
                primary_platform=channel.platform,
                primary_channel_name=channel.alias_name or channel.display_name,
            )
            todo = await create(db, "ai", values, trigger)
            await sources(db, todo, channel, messages, "origin")
            seconds = (todo.due_at - at).total_seconds() if todo.due_at else float("inf")
            if todo.status == "todo" and (
                todo.priority == "urgent" or 0 <= seconds <= rule.urgent_ddl_hours * 3600
            ):
                await queue_todo(db, rule, settings, todo, "urgent_todo_created", "紧急新待办", at)
            continue

        if action.target_todo_id not in allowed_targets:
            continue
        todo = await db.get(Todo, action.target_todo_id)
        if todo is None or todo.status not in ACTIONABLE:
            continue
        if action.action == "merge_source":
            await merge(db, todo, channel, messages, trigger)
            continue
        # Uncertain destructive or modifying actions must leave existing tasks untouched.
        if action.confidence < config.auto_accept_threshold:
            continue
        if action.action == "cancel":
            values = {"status": "cancelled"}
        else:
            if "due_at" in values:
                values["priority"] = priority_for(action, at, todo.priority)
            if not values.get("category"):
                values.pop("category", None)
        additions = await sources(db, todo, channel, messages, "update_source")
        diff = apply_changes(db, todo, "ai", values, action.change_summary, trigger)
        if diff:
            label = "待办已取消" if action.action == "cancel" else "待办已更新"
            await queue_todo(db, rule, settings, todo, "todo_updated", label, at, diff)
        elif additions:
            todo.version += 1
            add_revision(db, todo, "ai", "merged_source", "补充通知来源", trigger_id=trigger)


async def merge(db, todo, channel, messages, trigger):
    additions = await sources(db, todo, channel, messages, "duplicate_source")
    if additions:
        todo.version += 1
        add_revision(db, todo, "ai", "merged_source", "合并重复通知来源", trigger_id=trigger)
