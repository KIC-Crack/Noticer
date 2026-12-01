import io
import sqlite3
from datetime import timedelta
from urllib.parse import urlsplit

from icalendar import Calendar
from PIL import Image
from sqlalchemy import select, update

from app.db.models import Batch, RawMessage, Todo, TodoSource
from app.db.session import now, write_transaction
from app.services.extractor import consume_one
from app.services.notifier import sign
from app.tasks.backup import backup
from app.tasks.retention import purge

ADAPTER = {"Authorization": "Bearer adapter-token"}
MUSE = {"Authorization": "Bearer muse-api-token"}


def login(client, password="strong-initial-password"):
    return client.post("/api/v1/auth/login", json={"username": "admin", "password": password})


def enable_channels(client):
    result = client.post(
        "/internal/v1/adapters/wechat_linux/channels/sync",
        headers=ADAPTER,
        json={
            "channels": [
                {"external_channel_id": channel, "display_name": title, "channel_type": "group"}
                for channel, title in [("one", "课程群"), ("two", "汇总群"), ("private", "未启用会话")]
            ],
        },
    )
    assert result.status_code == 200
    for channel in client.get("/api/v1/channels").json()["items"]:
        if channel["external_channel_id"] != "private":
            response = client.patch("/api/v1/channels/" + channel["id"], json={"is_enabled": True})
            assert response.status_code == 200


def send(client, channel, msg_id, text="", **fields):
    return client.post(
        "/internal/v1/ingest/messages",
        headers=ADAPTER,
        json={
            "platform": "wechat_linux",
            "messages": [
                {
                    "platform": "wechat_linux",
                    "external_msg_id": msg_id,
                    "external_channel_id": channel,
                    "channel_name": channel,
                    "channel_type": "group",
                    "sender_name": "王老师",
                    "sender_external_id": "teacher",
                    "msg_type": "text",
                    "sent_at": now().isoformat(),
                    "content_text": text,
                    **fields,
                }
            ],
        },
    ).json()["results"][0]


def action(**change):
    return {"has_actionable_item": True, "batch_summary": "课程实验通知", "actions": [change]}


def tick(client, app):
    async def run():
        state = app.state
        async with state.sessions() as db, write_transaction(db):
            await db.execute(
                update(Batch).where(Batch.status == "accumulating").values(window_expires_at=now())
            )
        return await consume_one(state.sessions, state.settings, state.llm)

    # Use the ASGI application's own loop and lifespan resources.
    return client.portal.call(run)


def test_auth_migration_and_calendar(system):
    client, _, config, *_ = system
    assert client.get("/api/v1/health").json() == {"status": "ok", "version": "0.1.0"}
    assert client.get("/api/v1/todos").status_code == 401
    response = login(client)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert all(attribute in cookie for attribute in ("httponly", "secure", "samesite=lax"))
    db_path = config.database_url.split("///", 1)[1]
    with sqlite3.connect(db_path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone() == (14,)
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001",)

    due_at = (now() + timedelta(days=2)).isoformat()
    created = client.post(
        "/api/v1/todos", json={"title": "阅读文献，准备实验报告" * 8, "due_at": due_at}
    ).json()
    old_link = urlsplit(client.post("/api/v1/auth/ics-token/rotate").json()["url"]).path
    feed = client.get(old_link)
    assert feed.status_code == 200
    assert all(len(line) <= 75 for line in feed.content.split(b"\r\n"))
    [event] = Calendar.from_ical(feed.content).walk("VEVENT")
    assert "阅读文献" in str(event["summary"])
    assert event.subcomponents[0]["trigger"].params["RELATED"] == "END"
    assert client.post("/api/v1/auth/ics-token/rotate").status_code == 200
    assert client.get(old_link).status_code == 404
    assert (
        client.patch(f"/api/v1/todos/{created['id']}", json={"version": 2, "title": "冲突"}).status_code
        == 409
    )

    stolen = client.cookies["noticer_session"]
    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "strong-initial-password",
            "new_password": "strong-replacement-password",
        },
    )
    assert changed.status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {stolen}"}).status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout", json={"all_devices": True}).status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401
    for _ in range(5):
        assert login(client, "wrong").status_code == 401
    assert login(client, "strong-replacement-password").status_code == 429


def test_ingest_ai_muse_and_retention(system):
    client, app, config, events, prompts, outputs = system
    assert login(client).status_code == 200
    assert client.get("/api/v1/agent/status").status_code == 401
    assert client.get("/api/v1/agent/status", headers=MUSE).status_code == 200
    enable_channels(client)
    whitelist = client.get("/internal/v1/adapters/wechat_linux/whitelist", headers=ADAPTER)
    assert {row["external_channel_id"] for row in whitelist.json()["channels"]} == {"one", "two"}
    assert (
        client.get(
            "/internal/v1/adapters/wechat_linux/whitelist",
            headers={**ADAPTER, "If-None-Match": whitelist.headers["etag"]},
        ).status_code
        == 304
    )

    conf = client.get("/api/v1/settings").json()
    conf["text_profile"].update(
        base_url="https://model.test/v1", model="mock", api_key="private-model-secret"
    )
    saved = client.put("/api/v1/settings", json=conf)
    assert saved.status_code == 200
    assert saved.json()["text_profile"]["api_key"] == "********"
    conf = saved.json()
    conf["vision_profile"].update(base_url="http://localhost:9000/v1", model="mock-vision")
    assert client.put("/api/v1/settings", json=conf).status_code == 200
    with sqlite3.connect(config.database_url.split("///", 1)[1]) as db:
        settings = db.execute("SELECT value_json FROM system_configs").fetchall()
        assert "private-model-secret" not in str(settings)

    assert send(client, "private", "private", "私有会话")["status"] == "rejected"
    assert send(client, "one", "noise", "收到")["filter_reason"] == "noise_short_circuit"
    first = send(client, "one", "msg-1", "请提交课程实验报告，联系人 13812345678。")
    assert first["status"] == "accepted"
    assert send(client, "one", "msg-1", "请提交课程实验报告")["status"] == "duplicate"
    assert send(client, "one", "withdrawn", "撤回的实验要求")["status"] == "accepted"
    assert (
        send(client, "one", "recall1", msg_type="recalled", recalled_external_msg_id="withdrawn")["status"]
        == "accepted"
    )
    second = send(
        client,
        "one",
        "msg-2",
        "附件包含实验说明",
        msg_type="file",
        media={"filename": "实验说明.pdf", "size_bytes": 1024},
    )
    assert second["status"] == "accepted"

    due = now() + timedelta(hours=3)
    outputs.extend(
        [
            "could not parse",
            action(action="create", title="提交课程实验报告", confidence=0.98, due_at=due.isoformat()),
        ]
    )
    assert tick(client, app)
    assert "13812345678" not in prompts[0] and "[PHONE]" in prompts[0]
    assert "撤回的实验要求" not in prompts[0]
    [todo] = client.get("/api/v1/todos").json()["items"]
    assert todo["status"] == "todo" and todo["priority"] == "urgent"
    assert todo["requires_manual_check"] and todo["source_count"] == 2
    assert client.get("/api/v1/logs/llm").json()["total"] == 2
    client.portal.call(app.state.notifier.run_pending)
    [event] = events
    assert event.headers["X-Noticer-Event"] == "urgent_todo_created"
    assert (
        sign("muse-webhook-secret", event.headers["X-Noticer-Timestamp"], event.content)
        == event.headers["X-Noticer-Signature"]
    )

    send(client, "two", "duplicate", "请提交课程实验报告，截止时间不变")
    outputs.append(action(action="create", title="提交课程实验报告", confidence=0.95, due_at=due.isoformat()))
    assert tick(client, app)
    [todo] = client.get("/api/v1/todos").json()["items"]
    assert todo["source_count"] == 3
    send(client, "two", "deadline", "课程实验报告提交时间推迟一天")
    outputs.append(
        action(
            action="update",
            target_todo_id=todo["id"],
            confidence=0.99,
            due_at=(due + timedelta(days=1)).isoformat(),
            change_summary="截止时间推迟一天",
        )
    )
    assert tick(client, app)
    detail = client.get(f"/api/v1/todos/{todo['id']}").json()
    assert len(detail["sources"]) == 4 and detail["revisions"][0]["action"] == "ddl_changed"

    send(client, "two", "question", "可能要报名参加交流会")
    outputs.append(action(action="create", title="报名参加交流会", confidence=0.54))
    assert tick(client, app)
    [candidate] = client.get("/api/v1/agent/todos?status=pending_confirm", headers=MUSE).json()["items"]
    assert (
        client.post(f"/api/v1/agent/todos/{candidate['id']}/confirm", headers=MUSE).json()["status"] == "todo"
    )
    assert client.post(f"/api/v1/agent/todos/{todo['id']}/complete", headers=MUSE).json()["status"] == "done"

    async def expire():
        async with app.state.sessions() as db, write_transaction(db):
            await db.execute(update(RawMessage).values(expires_at=now() - timedelta(seconds=1)))
        assert await purge(app.state.sessions, config) == 8
        async with app.state.sessions() as db:
            assert len((await db.scalars(select(Todo))).all()) == 2
            assert len((await db.scalars(select(TodoSource))).all()) == 5
            assert (
                await db.scalar(select(RawMessage.content_text).where(RawMessage.external_msg_id == "msg-1"))
                is None
            )

    client.portal.call(expire)
    after = client.get(f"/api/v1/todos/{todo['id']}").json()["sources"]
    assert all(source["expired"] and source["excerpt_snapshot"] for source in after)
    assert backup(config).is_file()


def test_media_scope_and_fallback(system, monkeypatch):
    client, app, _, events, _, _ = system
    login(client)
    enable_channels(client)
    image = io.BytesIO()
    Image.new("RGB", (256, 256), "white").save(image, "PNG")

    def upload(channel):
        return client.post(
            "/internal/v1/ingest/media",
            headers=ADAPTER,
            data={"platform": "wechat_linux", "external_channel_id": channel},
            files={"file": ("notice.png", image.getvalue(), "image/png")},
        )

    assert upload("private").status_code == 403
    media_id = upload("one").json()["media_id"]
    wrong = send(client, "two", "wrong-scope", msg_type="image", media={"media_id": media_id})
    assert client.get("/api/v1/media/" + wrong["raw_message_id"]).status_code == 410
    saved = send(client, "one", "image", msg_type="image", media={"media_id": media_id})
    assert client.get("/api/v1/media/" + saved["raw_message_id"]).content == image.getvalue()

    settings = client.get("/api/v1/settings").json()
    settings.update(
        muse_webhook_url="http://muse.test/unavailable", fallback_webhook_url="http://fallback.test/"
    )
    assert client.put("/api/v1/settings", json=settings).status_code == 200
    rules = client.get("/api/v1/notification-rules").json()
    rules["fallback_channel"] = "webhook"
    assert client.put("/api/v1/notification-rules", json=rules).status_code == 200

    async def skip_delay(_seconds):
        pass

    monkeypatch.setattr("app.services.notifier.asyncio.sleep", skip_delay)
    response = client.post("/api/v1/agent/test-notify", headers=MUSE, json={"channel": "muse_ilink"}).json()
    assert response["status"] == "fallback_sent"
    assert response["attempt_count"] == 4
    assert len(events) == 4
