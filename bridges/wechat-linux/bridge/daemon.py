import asyncio
import hmac
import logging
import mimetypes
import os
import sqlite3
import subprocess
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx
from bridge.key_manager import SourceReadError
from bridge.outbox import Outbox
from bridge.parser import parse
from bridge.watcher import next_poll, watch
from bridge.wcdb_reader import ReadOnlySource, SourceSchemaError
from fastapi import FastAPI, Header, HTTPException

logger = logging.getLogger("noticer.bridge")
PLATFORM = "wechat_linux"
NOTIFY_BASE = f"/internal/v1/adapters/{PLATFORM}"
IMAGES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
MAX_IMAGE = 10 * 1024 * 1024


class Bridge:
    def __init__(self, http):
        self.http = http
        self.source_path = option_path("WECHAT_SOURCE_DB")
        self.image_root = option_path("WECHAT_IMAGE_ROOT")
        self.source = (
            ReadOnlySource(self.source_path, option_path("WECHAT_SQLCIPHER_KEY_FILE"))
            if self.source_path
            else None
        )
        self.own_id = os.getenv("WECHAT_SELF_ID", "")
        self.outbox = Outbox(
            Path(os.getenv("BRIDGE_STATE_DIR", "./bridge_state")) / "bridge_cursor.db"
        )
        self.whitelist = {}
        self.etag = ""
        self.desktop_enabled = os.getenv("WECHAT_DESKTOP_ENABLED") == "true"
        self.status = "waiting_qr_login" if self.desktop_enabled else "degraded"
        self.detail = "等待授权只读数据源"
        self.last_message_at = None
        self.wake = asyncio.Event()

    async def request(self, method, path, **options):
        response = await self.http.request(method, path, **options)
        if response.status_code != 304:
            response.raise_for_status()
        return response

    async def refresh_whitelist(self):
        response = await self.request(
            "GET", NOTIFY_BASE + "/whitelist", headers={"If-None-Match": self.etag}
        )
        if response.status_code != 304:
            self.etag = response.headers.get("etag", "")
            self.whitelist = {
                row["external_channel_id"]: row for row in response.json()["channels"]
            }
            self.outbox.discard_disallowed(self.whitelist)

    async def sync(self):
        if not self.source_path or not self.source_path.is_file():
            raise ValueError("授权只读数据源尚未就绪")
        channels = await asyncio.to_thread(self.source.channels)
        discovered = list(channels.values())
        for index in range(0, len(discovered), 1000):
            await self.request(
                "POST",
                NOTIFY_BASE + "/channels/sync",
                json={"channels": discovered[index : index + 1000]},
            )
        return len(discovered)

    async def scan(self):
        if self.desktop_enabled:
            desktop_status = await asyncio.to_thread(desktop_health)
            if desktop_status:
                self.status, self.detail = desktop_status
                return
        if not self.source_path or not self.source_path.is_file():
            self.status = "degraded"
            self.detail = "等待提供授权只读数据源"
            return
        try:
            channels, batches = await asyncio.to_thread(
                self.source.read,
                self.whitelist,
                self.outbox.cursors(),
                int(time.time()) - 600,
            )
            for key, (channel_id, rows, cursor) in batches.items():
                records = []
                channel = channels[channel_id]
                for row in rows:
                    try:
                        msg = parse(row, channel, self.own_id, key_hash(key))
                    except (ValueError, TypeError, OverflowError, OSError):
                        logger.warning("Skipping a malformed source record")
                        continue
                    image = None
                    if (
                        msg["msg_type"] == "image"
                        and self.whitelist[channel_id]["enable_image_vision"]
                    ):
                        image = row.get("image_path")
                    records.append((msg, image))
                self.outbox.add(key, cursor, records)
            self.status, self.detail = "online", "授权只读数据源正常"
        except (SourceReadError, SourceSchemaError, sqlite3.Error, OSError) as exc:
            self.status, self.detail = (
                "degraded",
                f"只读数据源不可用（{type(exc).__name__}）",
            )

    async def media(self, msg, candidate, queued_at):
        if not self.image_root or not candidate:
            return True
        channel = self.whitelist.get(msg["external_channel_id"], {})
        if not channel.get("enable_image_vision"):
            return True
        path = (self.image_root / candidate).resolve()
        if not path.is_relative_to(self.image_root):
            return True
        mime, _ = mimetypes.guess_type(path)
        if mime not in IMAGES:
            return True
        if not path.is_file():
            return time.time() - queued_at >= 15
        try:
            if path.stat().st_size > MAX_IMAGE:
                return True
            response = await self.request(
                "POST",
                "/internal/v1/ingest/media",
                data={
                    "platform": PLATFORM,
                    "external_channel_id": msg["external_channel_id"],
                },
                files={"file": (path.name, path.read_bytes(), mime)},
            )
            msg["media"] = {"media_id": response.json()["media_id"], "mime_type": mime}
            self.outbox.update_payload(msg)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in {403, 413, 415}:
                raise
        except OSError:
            return time.time() - queued_at >= 15
        return True

    async def flush(self):
        messages = []
        for msg, image, queued_at in self.outbox.page():
            if msg["external_channel_id"] not in self.whitelist:
                continue
            if await self.media(msg, image, queued_at):
                messages.append(msg)
        if not messages:
            return
        response = await self.request(
            "POST",
            "/internal/v1/ingest/messages",
            json={
                "platform": PLATFORM,
                "messages": messages,
                "cursor_snapshot": self.outbox.cursors(),
            },
        )
        outcomes = response.json()["results"]
        acknowledged = {
            result["external_msg_id"]
            for result in outcomes
            if result["status"] in {"accepted", "duplicate", "rejected"}
        }
        self.outbox.complete(
            acknowledged & {message["external_msg_id"] for message in messages}
        )
        if any(result["status"] == "accepted" for result in outcomes):
            self.last_message_at = messages[-1]["sent_at"]

    async def heartbeat(self):
        await self.request(
            "POST",
            NOTIFY_BASE + "/heartbeat",
            json={
                "health_status": self.status,
                "status_detail": self.detail,
                "last_message_at": self.last_message_at,
            },
        )

    async def run(self):
        next_heartbeat, next_sync, retry_until = 0, 0, 0
        failures = 0
        while True:
            current = time.monotonic()
            try:
                if current >= retry_until:
                    await self.refresh_whitelist()
                    if (
                        current >= next_sync
                        and self.source_path
                        and self.source_path.is_file()
                    ):
                        try:
                            await self.sync()
                            next_sync = current + 1800
                        except (SourceReadError, SourceSchemaError, ValueError) as exc:
                            logger.warning(
                                "Channel index unavailable (%s)", type(exc).__name__
                            )
                            next_sync = current + 30
                    await self.scan()
                    await self.flush()
                    failures = 0
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                delay = (2, 5, 15, 60)[min(failures, 3)]
                failures += 1
                retry_until = current + delay
                logger.warning(
                    "Core unavailable or returned invalid data (%s); retrying in %ss",
                    type(exc).__name__,
                    delay,
                )
            if current >= next_heartbeat:
                try:
                    await self.heartbeat()
                except httpx.HTTPError:
                    pass
                next_heartbeat = current + 30
            await next_poll(self.wake)


def option_path(name):
    value = os.getenv(name)
    return Path(value).resolve() if value else None


def desktop_health():
    try:
        for process in ("Xvfb", "wechat"):
            if subprocess.run(
                ["pgrep", "-x", process], check=False, capture_output=True, timeout=2
            ).returncode:
                return "offline", "微信桌面或 Xvfb 进程未运行"
        windows = subprocess.run(
            ["wmctrl", "-l"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "degraded", "无法读取微信桌面状态"
    terms = (
        "微信登录",
        "扫码登录",
        "重新登录",
        "已在其他设备退出",
        "log in to wechat",
        "scan to log in",
    )
    if any(term in windows.stdout.casefold() for term in terms):
        return "waiting_qr_login", "微信桌面显示登录界面"
    return None


def key_hash(key):
    from hashlib import sha256

    return sha256(key.encode()).hexdigest()[:16]


@asynccontextmanager
async def lifespan(app):
    token = os.environ["NOTICER_ADAPTER_TOKEN"]
    async with httpx.AsyncClient(
        base_url=os.getenv("NOTICER_CORE_URL", "http://127.0.0.1:8000"),
        timeout=15,
        headers={"Authorization": f"Bearer {token}"},
        trust_env=False,
    ) as client:
        bridge = app.state.bridge = Bridge(client)
        worker = asyncio.create_task(bridge.run())
        watcher = asyncio.create_task(watch(bridge.source_path, bridge.wake))
        try:
            yield
        finally:
            for task in (worker, watcher):
                task.cancel()
            for task in (worker, watcher):
                with suppress(asyncio.CancelledError):
                    await task


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def check_secret(value):
    expected = os.getenv("NOTICER_BRIDGE_SECRET")
    if (
        not expected
        or not value
        or not hmac.compare_digest(value.encode(), expected.encode())
    ):
        raise HTTPException(401, "Invalid bridge secret")


@app.get("/health")
async def health(x_bridge_secret: str | None = Header(None)):
    check_secret(x_bridge_secret)
    return {
        "health_status": app.state.bridge.status,
        "status_detail": app.state.bridge.detail,
    }


@app.post("/actions/sync-channels")
async def sync_channels(x_bridge_secret: str | None = Header(None)):
    check_secret(x_bridge_secret)
    try:
        synced = await app.state.bridge.sync()
    except (SourceReadError, ValueError, httpx.HTTPError):
        raise HTTPException(503, "Authorized source or Core unavailable") from None
    app.state.bridge.wake.set()
    return {"synced": synced}
