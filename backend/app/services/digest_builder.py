from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select

from app.db.models import Todo
from app.db.session import now
from app.services.todos import ACTIVE, day_bounds, short_ids, summary


async def build_digest(db, tz, scope, include_inbox=True, at=None):
    at = at or now()
    start, end = day_bounds(tz, at)
    groups = defaultdict(list)
    rows = (
        await db.scalars(
            select(Todo).where(Todo.status.in_(ACTIVE)).order_by(Todo.due_at.asc().nulls_last()).limit(200)
        )
    ).all()
    ids = await short_ids(db, (todo.id for todo in rows))
    for todo in rows:
        due = todo.due_at
        if due and due < at:
            group = "🔴 已逾期"
        elif due and start <= due < end:
            group = "🟠 今日截止"
        elif due and due < end + timedelta(days=6) and scope != "today":
            group = "🔵 未来 7 天"
        elif scope == "all":
            group = "其他待办"
        else:
            continue
        label = due.astimezone(tz).strftime("%m月%d日 %H:%M") if due else "无截止时间"
        groups[group].append(f"• {todo.title} · {label} · `{ids[todo.id]}`")
    parts = []
    for group in ("🔴 已逾期", "🟠 今日截止", "🔵 未来 7 天", "其他待办"):
        if groups[group]:
            parts.append("\n".join([group, *groups[group][:12]]))
            if len(groups[group]) > 12:
                parts[-1] += f"\n另有 {len(groups[group]) - 12} 条"
    counts = await summary(db, tz, at)
    if not parts:
        parts.append("今日无待办截止 🎉" if scope == "today" else "当前范围暂无截止待办 🎉")
    if include_inbox and counts["inbox_pending"]:
        parts.append(f"📥 待确认收件箱（{counts['inbox_pending']} 条）")
    return {"scope": scope, "markdown_text": "\n\n".join(parts), **counts}
