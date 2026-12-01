from datetime import timedelta

from sqlalchemy import select

from app.db.models import HealthEvent, NotificationLog
from app.db.session import now, write_transaction
from app.tasks.scheduler import countdown, daily, health_check

ADAPTER = {"Authorization": "Bearer adapter-token"}
MUSE = {"Authorization": "Bearer muse-api-token"}


def test_scheduled_notifications_and_adapter_recovery(system):
    client, app, *_ = system
    at = now()
    assert (
        client.post(
            "/api/v1/agent/todos",
            headers=MUSE,
            json={
                "title": "安排测试会议",
                "due_at": (at + timedelta(hours=1)).isoformat(),
            },
        ).status_code
        == 201
    )

    async def queue_events():
        for _ in range(2):
            await daily(app.state, "morning")
            await daily(app.state, "evening")
            await countdown(app.state)

    client.portal.call(queue_events)

    def heartbeat(status):
        return client.post(
            "/internal/v1/adapters/wechat_linux/heartbeat",
            headers=ADAPTER,
            json={"health_status": status, "status_detail": "测试状态"},
        ).raise_for_status()

    heartbeat("waiting_qr_login")

    async def simulate_offline():
        async with app.state.sessions() as db, write_transaction(db):
            event = await db.scalar(select(HealthEvent).where(HealthEvent.new_status == "waiting_qr_login"))
            event.created_at = at - timedelta(seconds=62)
        await health_check(app.state)
        await health_check(app.state)

    client.portal.call(simulate_offline)
    heartbeat("online")

    async def recover():
        await health_check(app.state)
        await health_check(app.state)
        async with app.state.sessions() as db:
            rows = (await db.scalars(select(NotificationLog))).all()
        assert sorted(row.event_type for row in rows) == [
            "adapter_offline",
            "adapter_recovered",
            "daily_digest_evening",
            "daily_digest_morning",
            "ddl_countdown",
        ]
        assert all(
            row.payload_json["severity"] == "high" for row in rows if row.event_type.startswith("adapter_")
        )

    client.portal.call(recover)
