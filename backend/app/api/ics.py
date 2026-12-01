from datetime import UTC, timedelta

from fastapi import APIRouter, Request, Response
from sqlalchemy import or_, select

from app.api.common import DB, APIError
from app.db.models import AuthUser, Todo
from app.db.security import matches
from app.db.session import now
from app.services.todos import ACTIVE

router = APIRouter()


def escape(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def fold(line):
    segment = ""
    width = 0
    segments = []
    for char in line:
        size = len(char.encode("utf-8"))
        if width + size > 75:
            segments.append(segment)
            segment, width = " ", 1
        segment += char
        width += size
    return "\r\n".join([*segments, segment])


def stamp(dt):
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def calendar(rows, tz):
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Noticer//Personal Todo Calendar//CN",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:Noticer 待办截止日历",
        f"X-WR-TIMEZONE:{tz.key}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT30M",
    ]
    for row in rows:
        due = row.due_at
        labels = {"urgent": "紧急", "high": "高优", "medium": "普通", "low": "低优"}
        status = {"todo": "待办", "in_progress": "进行中", "done": "已完成"}[row.status]
        description = "\n".join(
            filter(
                None,
                [
                    f"来源：{row.primary_channel_name}" if row.primary_channel_name else "",
                    row.description,
                    f"状态：{status}",
                ],
            )
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:todo-{row.id}@noticer.local",
                f"DTSTAMP:{stamp(row.updated_at)}",
                f"SEQUENCE:{row.version}",
                f"SUMMARY:{escape(f'[{labels[row.priority]}] {row.title}')}",
                f"DESCRIPTION:{escape(description)}",
                f"CATEGORIES:{escape(row.category)}",
            ]
        )
        if row.due_precision == "exact_date":
            day = due.astimezone(tz).date()
            lines.extend(
                [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
            )
        else:
            lines.extend([f"DTSTART:{stamp(due - timedelta(minutes=30))}", f"DTEND:{stamp(due)}"])
            if row.status in ACTIVE:
                lines.extend(
                    [
                        "BEGIN:VALARM",
                        "ACTION:DISPLAY",
                        "TRIGGER;RELATED=END:-PT2H",
                        "DESCRIPTION:Noticer 截止倒计时提醒",
                        "END:VALARM",
                    ]
                )
        lines.append("END:VEVENT")
    return "\r\n".join(fold(line) for line in [*lines, "END:VCALENDAR", ""])


@router.get("/ics/{token}/todos.ics")
async def feed(token: str, request: Request, db: DB):
    user = await db.scalar(select(AuthUser))
    if not user or not matches(token, user.ics_token_hash):
        raise APIError(404, "CALENDAR_NOT_FOUND", "订阅链接无效")
    rows = (
        await db.scalars(
            select(Todo)
            .where(
                Todo.due_at.is_not(None),
                or_(
                    Todo.status.in_(ACTIVE),
                    (Todo.status == "done") & (Todo.completed_at > now() - timedelta(days=7)),
                ),
            )
            .order_by(Todo.due_at)
        )
    ).all()
    return Response(
        calendar(rows, request.app.state.settings.tz),
        media_type="text/calendar",
        headers={"Cache-Control": "private, no-cache", "Referrer-Policy": "no-referrer"},
    )
