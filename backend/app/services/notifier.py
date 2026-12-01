import asyncio
import hashlib
import hmac
import json
import smtplib
import ssl
import tempfile
import time
from datetime import timedelta
from email.message import EmailMessage

import httpx
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from app.db.models import NotificationLog, NotificationRule
from app.db.session import now, write_transaction
from app.services.configuration import load_config
from app.services.todos import short_ids


class DeliveryError(Exception):
    pass


def sign(secret, timestamp, body):
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


async def queue(
    db, key, event, rule, title, markdown, at, data=None, severity="normal", todo_id=None, channel=None
):
    existing = await db.scalar(select(NotificationLog).where(NotificationLog.idempotency_key == key))
    if existing is not None:
        return existing
    row = NotificationLog(
        idempotency_key=key,
        event_type=event,
        channel=channel or rule.primary_channel,
        title=title[:200],
        todo_id=todo_id,
        payload_json=jsonable_encoder(
            {
                "delivery_id": key,
                "event_type": event,
                "severity": severity,
                "occurred_at": at,
                "title": title[:200],
                "markdown_text": markdown,
                "data": data or {},
            }
        ),
        created_at=at,
    )
    db.add(row)
    await db.flush()
    return row


async def queue_todo(db, rule, settings, todo, event, label, at, diff=None, hours=None):
    due = todo.due_at.astimezone(settings.tz).strftime("%m月%d日 %H:%M") if todo.due_at else "未指定"
    title = f"{label}：{todo.title}"
    origin = settings.public_origin(
        f"http://127.0.0.1:{settings.noticer_public_port or settings.noticer_local_port}"
    )
    web = f"{origin}/?todo={todo.id}"
    short_id = (await short_ids(db, [todo.id]))[todo.id]
    markdown = f"**{label}**\n• {todo.title}\n• 截止：{due}\n• 编号：{short_id}"
    if todo.primary_channel_name:
        markdown += f"\n• 来源：{todo.primary_channel_name}"
    if diff and "due_at" in diff:
        dates = [diff["due_at"][key] for key in ("old", "new")]
        old, new = [
            value.astimezone(settings.tz).strftime("%m月%d日 %H:%M") if value else "未指定" for value in dates
        ]
        markdown += f"\n• 原截止：{old} → 新截止：{new}"
    if todo.manual_check_reason:
        markdown += f"\n• {todo.manual_check_reason}"
    if todo.action_url:
        markdown += f"\n• {todo.action_url}"
    if hours is not None:
        key = f"ddl_countdown:{todo.id}:{hours}h:{todo.due_at:%Y%m%dT%H%M%S}"
    elif diff:
        key = f"{event}:{todo.id}:{todo.version}"
    else:
        key = f"urgent_todo:{todo.id}"
    return await queue(
        db,
        key,
        event,
        rule,
        title,
        markdown,
        at,
        {
            "todo_id": todo.id,
            "short_id": short_id,
            "due_at": todo.due_at,
            "priority": todo.priority,
            "requires_manual_check": todo.requires_manual_check,
            "web_url": web,
            "diff": diff,
        },
        "high",
        todo.id,
    )


def in_quiet_hours(rule, local_at):
    start = rule.quiet_hours_start
    end = rule.quiet_hours_end
    if not start or not end or start == end:
        return False
    current = local_at.strftime("%H:%M")
    return start <= current < end if start < end else current >= start or current < end


def outbox_name(row):
    key = row.idempotency_key.replace(":", "_")
    return f"{row.created_at:%Y%m%dT%H%M%S}_{key}.json"


def publish_file(root, row):
    folder = root / "pending"
    folder.mkdir(parents=True, exist_ok=True)
    name = outbox_name(row)
    if any((root / state / name).exists() for state in ("pending", "sent", "failed")):
        return
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=folder, suffix=".tmp", delete=False
    ) as file:
        path = folder / file.name
        try:
            json.dump(row.payload_json, file, ensure_ascii=False)
        except BaseException:
            file.close()
            path.unlink(missing_ok=True)
            raise
    try:
        path.replace(folder / name)
    finally:
        path.unlink(missing_ok=True)


def smtp_send(profile, data):
    if not (profile.host and profile.sender and profile.recipient):
        raise DeliveryError("SMTP 尚未配置")
    message = EmailMessage()
    message["Subject"] = data["title"].replace("\r", " ").replace("\n", " ")
    message["From"], message["To"] = profile.sender, profile.recipient
    message.set_content(data["markdown_text"])
    context = ssl.create_default_context()
    if profile.security == "tls":
        connection = smtplib.SMTP_SSL(profile.host, profile.port, timeout=15, context=context)
    else:
        connection = smtplib.SMTP(profile.host, profile.port, timeout=15)
    with connection as smtp:
        if profile.security == "starttls":
            smtp.starttls(context=context)
        if profile.username:
            smtp.login(profile.username, profile.password)
        smtp.send_message(message)


class Notifier:
    def __init__(self, sessions, settings, http):
        self.sessions = sessions
        self.settings = settings
        self.http = http
        self.lock = asyncio.Lock()

    async def webhook(self, row, config, channel):
        muse = channel == "muse_ilink"
        target = config.muse_webhook_url if muse else config.fallback_webhook_url
        if not target or (muse and not config.muse_webhook_secret):
            raise DeliveryError("Webhook 尚未配置")
        body = json.dumps(row.payload_json, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Noticer-Event": row.event_type,
            "X-Noticer-Delivery-Id": row.idempotency_key,
        }
        if muse:
            ts = str(int(time.time()))
            headers.update(
                {"X-Noticer-Timestamp": ts, "X-Noticer-Signature": sign(config.muse_webhook_secret, ts, body)}
            )
        timeout = self.settings.muse_webhook_timeout_sec
        if muse and row.payload_json["severity"] != "high":
            timeout = max(timeout, 45)
        async with asyncio.timeout(timeout):
            response = await self.http.post(str(target), content=body, headers=headers, timeout=timeout)
            response.raise_for_status()

    async def send(self, row, config, channel):
        if channel == "smtp":
            await asyncio.to_thread(smtp_send, config.smtp, row.payload_json)
        else:
            await self.webhook(row, config, channel)

    async def persist(self, row, status, error=None):
        async with self.sessions() as db, write_transaction(db):
            stored = await db.get(NotificationLog, row.id)
            stored.status, stored.last_error, stored.attempt_count = status, error, row.attempt_count
            stored.payload_json = row.payload_json
            if status in {"sent", "fallback_sent"}:
                stored.sent_at = now()

    async def dispatch(self, row, rule, config, test=False):
        error = None
        status = "failed"
        try:
            if row.status == "queued":
                path = self.settings.muse_outbox_dir
                name = outbox_name(row)
                if (path / "sent" / name).is_file():
                    await self.persist(row, "sent")
                    return
                if (path / "failed" / name).is_file() and now() - row.created_at >= timedelta(minutes=5):
                    raise DeliveryError("Muse 文件队列发送失败")
                if now() - row.created_at >= timedelta(minutes=self.settings.muse_outbox_stale_minutes):
                    failed = path / "failed" / name
                    failed.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        (path / "pending" / name).replace(failed)
                    except FileNotFoundError:
                        if (path / "sent" / name).is_file():
                            await self.persist(row, "sent")
                        return
                    raise DeliveryError("Muse 文件队列消费超时")
                return
            attempts = 3 if row.channel == "muse_ilink" else 1
            use_file = row.channel == "muse_ilink" and config.muse_push_mode == "outbox_file"
            if not use_file:
                for attempt in range(attempts):
                    row.attempt_count += 1
                    try:
                        await self.send(row, config, row.channel)
                        await self.persist(row, "sent")
                        return
                    except (httpx.HTTPError, TimeoutError, OSError, ValueError, DeliveryError) as exc:
                        error = safe_error(exc)
                        if attempt < attempts - 1 and not isinstance(exc, DeliveryError):
                            await asyncio.sleep(2 ** (attempt + 1))
                        else:
                            break
            if use_file or (row.channel == "muse_ilink" and config.muse_push_mode == "both"):
                await asyncio.to_thread(publish_file, self.settings.muse_outbox_dir, row)
                await self.persist(row, "queued", error)
                return
        except (OSError, ValueError, DeliveryError) as exc:
            error = safe_error(exc)
        fallback = rule.fallback_channel
        if fallback and fallback != row.channel and (not test or row.channel == rule.primary_channel):
            row.attempt_count += 1
            try:
                await self.send(row, config, fallback)
                status = "fallback_sent"
            except (httpx.HTTPError, TimeoutError, OSError, ValueError, DeliveryError) as exc:
                error = f"{error}；备用通道：{safe_error(exc)}"
        await self.persist(row, status, error)

    async def run_pending(self, selected=None, test=False):
        async with self.lock:
            async with self.sessions() as db:
                rule = await db.scalar(select(NotificationRule))
                config = await load_config(db, self.settings)
                statement = select(NotificationLog).where(NotificationLog.status.in_(("pending", "queued")))
                if selected:
                    statement = statement.where(NotificationLog.id == selected)
                severity = NotificationLog.payload_json["severity"].as_string()
                if not test and in_quiet_hours(rule, now().astimezone(self.settings.tz)):
                    statement = statement.where((NotificationLog.status == "queued") | (severity == "high"))
                rows = (
                    await db.scalars(
                        statement.order_by(
                            (NotificationLog.status == "pending").desc(),
                            (severity == "high").desc(),
                            NotificationLog.created_at,
                        ).limit(100)
                    )
                ).all()
                ids = await short_ids(
                    db, (row.todo_id for row in rows if row.todo_id and row.status == "pending")
                )
            ordinary_webhooks = []
            for row in rows:
                if row.status == "pending" and row.todo_id in ids:
                    refresh_short_id(row, ids[row.todo_id])
                if (
                    row.channel == "muse_ilink"
                    and row.status == "pending"
                    and config.muse_push_mode != "outbox_file"
                    and row.payload_json["severity"] != "high"
                ):
                    ordinary_webhooks.append(row)
                else:
                    await self.dispatch(row, rule, config, test)
            for offset in range(0, len(ordinary_webhooks), 10):
                await asyncio.gather(
                    *(
                        self.dispatch(row, rule, config, test)
                        for row in ordinary_webhooks[offset : offset + 10]
                    )
                )


def safe_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return str(exc) if isinstance(exc, DeliveryError) else type(exc).__name__


def refresh_short_id(row, identifier):
    payload = row.payload_json
    data = payload.get("data", {})
    old = data.get("short_id")
    if not old:
        return
    prefix = "• 编号："
    lines = payload["markdown_text"].split("\n")
    for index, line in enumerate(lines):
        # Existing queue entries used the full ID in the text but a prefix in data.
        if line in {prefix + old, prefix + row.todo_id}:
            lines[index] = prefix + identifier
            break
    markdown = "\n".join(lines)
    if old != identifier or markdown != payload["markdown_text"]:
        row.payload_json = {**payload, "data": {**data, "short_id": identifier}, "markdown_text": markdown}
