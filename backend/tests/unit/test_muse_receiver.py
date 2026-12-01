import asyncio
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def receiver():
    path = Path(__file__).resolve().parents[3] / "muse" / "webhook_bridge_example.py"
    spec = importlib.util.spec_from_file_location("muse_test_receiver", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def event(key, severity="normal"):
    return {
        "delivery_id": key,
        "event_type": "system_alert",
        "markdown_text": key,
        "severity": severity,
    }


async def test_notifications_group_and_high_priority_bypasses(receiver, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setenv("MUSE_NOTICER_STATE", str(tmp_path / "state.sqlite"))
    monkeypatch.setattr(receiver, "WINDOW_SECONDS", 0.02)
    monkeypatch.setattr(receiver, "sender_command", lambda: ["mock"])

    async def send(_command, text):
        sent.append(text)

    monkeypatch.setattr(receiver, "send_text", send)
    normal = [asyncio.create_task(receiver.window.deliver(event(key))) for key in ("first", "second")]
    assert await receiver.window.deliver(event("urgent", "high")) == "delivered"
    assert await asyncio.gather(*normal) == ["delivered", "delivered"]
    assert sent == ["urgent", "first\n\nsecond"]
    assert await receiver.window.deliver(event("first")) == "duplicate_ignored"
    assert len(sent) == 2


async def test_file_retries_before_leaving_pending(receiver, tmp_path, monkeypatch):
    for directory in ("pending", "failed", "sent"):
        (tmp_path / directory).mkdir()
    file = tmp_path / "pending" / "message.json"
    file.write_text(json.dumps(event("test", "high")))
    attempts = []

    async def fail(_payload, active):
        assert active()
        attempts.append(1)
        raise RuntimeError("sender unavailable")

    monkeypatch.setattr(receiver.window, "deliver", fail)
    monkeypatch.setattr(receiver, "RETRIES", (0, 0, 0))
    await receiver.consume_file(tmp_path, file)
    assert len(attempts) == 4
    assert not file.exists()
    assert (tmp_path / "failed" / file.name).is_file()
