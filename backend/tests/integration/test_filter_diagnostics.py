import json
from datetime import timedelta

from sqlalchemy import select

from app.db.models import Channel, NotificationRule, RawMessage, Todo, TodoSource
from app.db.session import now, write_transaction
from app.services.notifier import queue_todo


def sign_in(client):
    client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "strong-initial-password"}
    ).raise_for_status()


def test_diagnostic_logs_and_inbox_excerpts(system):
    client, app, *_ = system
    assert client.get("/api/v1/logs/messages").status_code == 401
    sign_in(client)

    async def seed():
        at = now()
        async with app.state.sessions() as db, write_transaction(db):
            first = Channel(
                platform="wechat_linux",
                external_channel_id="group1",
                channel_type="group",
                display_name="测试频道",
            )
            second = Channel(
                platform="wechat_linux",
                external_channel_id="group2",
                channel_type="group",
                display_name="另一频道",
            )
            db.add_all((first, second))
            await db.flush()
            for channel, msg_id, status, reason, expired in (
                (first, "include", "filtered_out", "rule_miss", False),
                (first, "other-status", "processed", "mode:all", False),
                (second, "other-channel", "filtered_out", "rule_miss", False),
                (first, "expired", "filtered_out", "rule_miss", True),
            ):
                db.add(
                    RawMessage(
                        platform=channel.platform,
                        channel_id=channel.id,
                        external_msg_id=msg_id,
                        sender_external_id="author",
                        sender_name="测试发件人",
                        msg_type="text",
                        content_text=msg_id * 100,
                        sent_at=at,
                        received_at=at,
                        process_status=status,
                        filter_reason=reason,
                        expires_at=at + timedelta(minutes=-1 if expired else 1),
                    )
                )
            candidate = Todo(
                title="样例待确认", category="课程", status="pending_confirm", requires_manual_check=True
            )
            other = Todo(title="手工待确认", category="工作", status="pending_confirm")
            db.add_all((candidate, other))
            await db.flush()
            for excerpt, offset in (("后续来源", 1), ("首条来源", 0)):
                db.add(
                    TodoSource(
                        todo_id=candidate.id,
                        platform="wechat_linux",
                        channel_name="测试频道",
                        sender_name="测试发件人",
                        sent_at=at + timedelta(seconds=offset),
                        excerpt_snapshot=excerpt,
                    )
                )
            return first.id, candidate.id

    channel, candidate = client.portal.call(seed)
    logs = (
        client.get(
            "/api/v1/logs/messages",
            params={
                "channel_id": channel,
                "process_status": "filtered_out",
                "filter_reason": "rule_miss",
                "limit": 20,
            },
        )
        .raise_for_status()
        .json()
    )
    assert logs["total"] == 1 and logs["items"][0]["excerpt"] == ("include" * 100)[:200]
    assert "external_msg_id" not in logs["items"][0]
    rows = (
        client.get(
            "/api/v1/todos",
            params={
                "status": "pending_confirm",
                "category": "课程",
                "requires_manual_check": True,
            },
        )
        .raise_for_status()
        .json()["items"]
    )
    assert [(item["id"], item["latest_excerpt"]) for item in rows] == [(candidate, "首条来源")]
    categories = client.get("/api/v1/todos/categories").raise_for_status().json()["items"]
    assert set(categories) == {"工作", "课程"}
    assert any(
        item["latest_excerpt"] is None
        for item in client.get("/api/v1/todos?status=pending_confirm").raise_for_status().json()["items"]
    )


def test_short_id_consistent_with_agent_and_rechecks_collision_before_delivery(system):
    client, app, config, events, *_ = system
    unique = "01ABE001" + "0" * 18
    will_collide = "01ABE002" + "1" * 18
    collision = "01ABE002" + "2" * 18
    config.noticer_public_base_url = "https://noticer.example.com/"
    muse = {"Authorization": "Bearer muse-api-token"}

    async def seed():
        async with app.state.sessions() as db, write_transaction(db):
            rule = await db.scalar(select(NotificationRule))
            for identifier, title in ((unique, "唯一编号"), (will_collide, "冲突编号")):
                todo = Todo(id=identifier, title=title)
                db.add(todo)
                await db.flush()
                row = await queue_todo(db, rule, config, todo, "urgent_todo_created", "测试", now())
                assert row.payload_json["data"]["short_id"] == identifier[:8]
            db.add(Todo(id=collision, title="已完成的冲突待办", status="done"))
        await app.state.notifier.run_pending()

    client.portal.call(seed)
    items = {
        row["id"]: row["short_id"]
        for row in client.get(
            "/api/v1/agent/todos",
            headers=muse,
        )
        .raise_for_status()
        .json()["items"]
    }
    assert items == {unique: unique[:8], will_collide: will_collide}
    digest = (
        client.get("/api/v1/agent/digest?scope=all", headers=muse).raise_for_status().json()["markdown_text"]
    )
    assert "\x60" + unique[:8] + "\x60" in digest and "\x60" + will_collide + "\x60" in digest
    for event in events:
        payload = json.loads(event.content)
        data = payload["data"]
        assert data["short_id"] == items[data["todo_id"]]
        assert "• 编号：" + data["short_id"] in payload["markdown_text"]
        assert data["web_url"].startswith("https://noticer.example.com/?todo=")
