import json
import re

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def system(tmp_path):
    config = Settings(
        database_url="sqlite+aiosqlite:///" + (tmp_path / "noticer.db").as_posix(),
        noticer_master_key=Fernet.generate_key().decode(),
        noticer_jwt_secret="jwt-secret-for-" * 5,
        noticer_admin_init_password="strong-initial-password",
        noticer_adapter_token="adapter-token",
        noticer_muse_api_token="muse-api-token",
        noticer_muse_webhook_secret="muse-webhook-secret",
        muse_webhook_url="http://muse.test/webhook",
        media_cache_dir=tmp_path / "media",
        backup_dir=tmp_path / "backups",
        muse_outbox_dir=tmp_path / "outbox",
        noticer_secure_cookie=True,
        scheduler_enabled=False,
    )
    events = []
    prompts = []
    outputs = []

    def mocked(request):
        if request.url.host == "muse.test":
            events.append(request)
            return httpx.Response(
                503 if request.url.path == "/unavailable" else 200, json={"status": "delivered"}
            )
        if request.url.host == "fallback.test":
            events.append(request)
            return httpx.Response(200, json={"status": "delivered"})
        data = json.loads(request.content)
        prompt = data["messages"][-1]["content"]
        prompts.append(prompt)
        available = re.findall(r"msg_id=([A-Z0-9]{26})", prompt) if isinstance(prompt, str) else []
        decision = outputs.pop(0) if outputs else {"ok": True}
        if isinstance(decision, str):
            content = decision
        else:
            for action in decision.get("actions", []):
                action.setdefault("source_msg_ids", available)
            content = json.dumps(decision, ensure_ascii=False)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 37, "completion_tokens": 12},
            },
        )

    app = create_app(config, transport=httpx.MockTransport(mocked))
    with TestClient(app, base_url="https://testserver") as client:
        yield client, app, config, events, prompts, outputs
