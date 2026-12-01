"""Local Muse receiver. Bind its sender to the host's existing Muse runtime."""

import asyncio
import hashlib
import hmac
import json
import os
import shlex
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
send_lock = asyncio.Lock()
last_sent = 0.0


def verify(secret, raw, timestamp, signature):
    try:
        seconds = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - seconds) > 300:
        return False
    expected = (
        "sha256="
        + hmac.new(
            secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256
        ).hexdigest()
    )
    return hmac.compare_digest(expected.encode(), signature.encode())


def state_db():
    path = Path(os.getenv("MUSE_NOTICER_STATE", "./data/muse_delivery.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY, next_chunk INTEGER, sent_at REAL)"
    )
    return db


async def deliver(payload):
    global last_sent

    delivery = payload["delivery_id"]
    text = payload["markdown_text"]
    chunks = [text[index : index + 1800] for index in range(0, len(text), 1800)]
    # The configured sender reads UTF-8 text from stdin and reuses the live Muse session.
    command = shlex.split(os.getenv("MUSE_NOTICER_SENDER", ""))
    if not command or not chunks:
        raise RuntimeError("Muse sender or message not configured")
    async with send_lock:
        with closing(state_db()) as db:
            with db:
                db.execute(
                    "DELETE FROM deliveries WHERE sent_at < ?", (time.time() - 86400,)
                )
            entry = db.execute(
                "SELECT next_chunk FROM deliveries WHERE id=?", (delivery,)
            ).fetchone()
            first = entry[0] if entry else 0
            if first >= len(chunks):
                return "duplicate_ignored"
            for index, chunk in enumerate(chunks[first:], first):
                await asyncio.sleep(max(0, 3 - (time.monotonic() - last_sent)))
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(process.communicate(chunk.encode()), 12)
                except BaseException:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                    raise
                finally:
                    last_sent = time.monotonic()
                if process.returncode:
                    raise RuntimeError("Muse sender failed")
                with db:
                    db.execute(
                        "INSERT INTO deliveries VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
                        "SET next_chunk=excluded.next_chunk, sent_at=excluded.sent_at",
                        (delivery, index + 1, time.time()),
                    )
    return "delivered"


@app.post("/noticer/webhook")
async def receive(
    request: Request,
    x_noticer_delivery_id: str = Header(...),
    x_noticer_event: str = Header(...),
    x_noticer_timestamp: str = Header(...),
    x_noticer_signature: str = Header(...),
):
    raw = await request.body()
    secret = os.getenv("NOTICER_MUSE_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Muse receiver secret not configured")
    if not verify(secret, raw, x_noticer_timestamp, x_noticer_signature):
        raise HTTPException(401, "Invalid signature or expired timestamp")
    try:
        data = json.loads(raw)
        if (
            data["delivery_id"] != x_noticer_delivery_id
            or data["event_type"] != x_noticer_event
        ):
            raise ValueError
        if not isinstance(data["markdown_text"], str):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Invalid delivery payload") from None
    try:
        return {"status": await deliver(data)}
    except (OSError, RuntimeError, TimeoutError, sqlite3.Error):
        raise HTTPException(503, "Muse sender failed") from None


async def consume_files(root):
    root = Path(root)
    for name in ("pending", "sent", "failed"):
        (root / name).mkdir(parents=True, exist_ok=True)
    while True:
        for file in sorted((root / "pending").glob("*.json")):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                await deliver(data)
                file.replace(root / "sent" / file.name)
            except FileNotFoundError:
                continue
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                TimeoutError,
                sqlite3.Error,
            ):
                file.replace(root / "failed" / file.name)
        await asyncio.sleep(30)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--outbox":
        raise SystemExit(
            "Usage: python webhook_bridge_example.py --outbox /path/to/muse_outbox"
        )
    asyncio.run(consume_files(sys.argv[2]))
