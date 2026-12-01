from datetime import timedelta

from sqlalchemy import select

from app.db.models import NotificationLog, NotificationRule
from app.db.session import now, write_transaction
from app.services.notifier import outbox_name, queue


def test_stalled_outbox_is_quarantined_and_delivered_once(system):
    client, app, config, events, *_ = system
    client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "strong-initial-password"}
    ).raise_for_status()
    settings = client.get("/api/v1/settings").raise_for_status().json()
    settings.update(muse_push_mode="outbox_file", fallback_webhook_url="http://fallback.test/")
    client.put("/api/v1/settings", json=settings).raise_for_status()
    rules = client.get("/api/v1/notification-rules").raise_for_status().json()
    rules["fallback_channel"] = "webhook"
    client.put("/api/v1/notification-rules", json=rules).raise_for_status()

    async def run():
        state = app.state
        async with state.sessions() as db, write_transaction(db):
            rule = await db.scalar(select(NotificationRule))
            row = await queue(
                db, "test-stalled", "system_alert", rule, "测试", "测试", now(), severity="high"
            )
        await state.notifier.run_pending()
        pending = config.muse_outbox_dir / "pending" / outbox_name(row)
        assert pending.exists()
        await state.notifier.run_pending()
        assert pending.exists() and not events
        async with state.sessions() as db, write_transaction(db):
            stored = await db.get(NotificationLog, row.id)
            stored.created_at -= timedelta(minutes=config.muse_outbox_stale_minutes + 1)
            pending.rename(pending.with_name(outbox_name(stored)))
            pending = pending.with_name(outbox_name(stored))
        await state.notifier.run_pending()
        await state.notifier.run_pending()
        assert not pending.exists()
        assert (config.muse_outbox_dir / "failed" / pending.name).exists()
        async with state.sessions() as db:
            stored = await db.get(NotificationLog, row.id)
            assert stored.status == "fallback_sent"
            assert "超时" in stored.last_error
        assert len(events) == 1 and events[0].url.host == "fallback.test"

    client.portal.call(run)


def test_public_base_url_applies_to_ics(system):
    client, _, config, *_ = system
    config.noticer_domain = "old.example.com"
    config.noticer_public_base_url = "https://noticer.tailnet.ts.net/"
    client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "strong-initial-password"}
    ).raise_for_status()
    url = client.post("/api/v1/auth/ics-token/rotate").raise_for_status().json()["url"]
    assert url.startswith("https://noticer.tailnet.ts.net/ics/")
