import asyncio
import socket
from contextlib import ExitStack, suppress

import httpx
from fastapi.testclient import TestClient

from app.main import create_ingest_app, create_public_app
from app.server import serve

PRIVATE = ("/internal", "/internal/v1/ingest/messages", "/api/v1/agent", "/api/v1/agent/status")
FORWARDING = ("X-Forwarded-For", "CF-Connecting-IP", "Tailscale-User-Login", "Forwarded")


def test_public_and_ingest_register_only_their_routes(system):
    _, app, *_ = system
    public = create_public_app(app.state)
    ingest = create_ingest_app(app.state)
    assert public.state is ingest.state is app.state
    schema_paths = public.openapi()["paths"]
    assert not any(path.startswith(("/api/v1/agent", "/internal")) for path in schema_paths)
    assert "/api/v1/todos" in schema_paths
    assert all(path.startswith("/internal/v1/") for path in ingest.openapi()["paths"])
    with TestClient(public) as client:
        for path in (*PRIVATE, "/docs", "/docs-extra", "/redoc", "/redoc/sub", "/openapi.json"):
            response = client.request("POST", path, follow_redirects=False)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "FORBIDDEN_INTERNAL_ROUTE"
        assert client.get("/api/v1/health").status_code == 200
    with TestClient(ingest) as client:
        assert client.get("/api/v1/todos").status_code == 403
        assert client.get("/api/v1/agent/status").status_code == 403
        # Auth is still required on the ingestion-only listener.
        assert client.get("/internal/v1/adapters/wechat_linux/whitelist").status_code == 401


def test_forwarding_headers_cannot_access_local_services(system):
    client, *_ = system
    auth = {"Authorization": "Bearer muse-api-token"}
    assert client.get("/api/v1/agent/status", headers=auth).status_code == 200
    for header in FORWARDING:
        for path in PRIVATE:
            assert client.get(path, headers={**auth, header: ""}).status_code == 403
        assert client.get("/api/v1/health", headers={header: "proxy"}).status_code == 200


async def test_single_process_serves_all_three_ports_and_shares_auth(system, tmp_path):
    _, _, config, *_ = system
    with ExitStack() as stack:
        ports = []
        for _ in range(3):
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(sock.getsockname()[1])
    local, public, ingest = (f"http://127.0.0.1:{port}" for port in ports)
    runtime = config.model_copy(
        update={
            "database_url": f"sqlite+aiosqlite:///{(tmp_path / 'listeners.db').as_posix()}",
            "noticer_local_port": ports[0],
            "noticer_public_port": ports[1],
            "noticer_ingest_host": "127.0.0.1",
            "noticer_ingest_port": ports[2],
            "noticer_secure_cookie": False,
        }
    )
    launch = asyncio.create_task(serve(runtime))
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            async with asyncio.timeout(15):
                while not launch.done():
                    try:
                        result = await client.get(local + "/api/v1/health")
                    except httpx.ConnectError:
                        await asyncio.sleep(0.05)
                    else:
                        assert result.status_code == 200
                        break
                if launch.done():
                    await launch
            result = await client.post(
                public + "/api/v1/auth/login",
                json={
                    "username": "admin",
                    "password": "strong-initial-password",
                },
            )
            assert result.status_code == 200
            assert (await client.get(local + "/api/v1/auth/me")).status_code == 200
            assert (await client.get(public + "/api/v1/agent/status")).status_code == 403
            assert (await client.get(ingest + "/api/v1/auth/me")).status_code == 403
            heading = {"Authorization": "Bearer adapter-token"}
            path = "/internal/v1/adapters/wechat_linux/whitelist"
            assert (await client.get(ingest + path, headers=heading)).status_code == 200
            assert (
                await client.get(local + path, headers={**heading, "CF-Connecting-IP": "proxy"})
            ).status_code == 403
    finally:
        launch.cancel()
        with suppress(asyncio.CancelledError):
            await launch
