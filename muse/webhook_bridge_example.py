"""Receive local Noticer events and pass them to the host's existing Muse sender."""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import shlex
import shutil
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
send_lock = asyncio.Lock()
last_sent = 0.0
WINDOW_SECONDS = 15
MAX_TEXT = 1800
RETRIES = (2, 6, 15)
SEND_ERRORS = (OSError, RuntimeError, TimeoutError, sqlite3.Error, ValueError)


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


def sender_command():
    command = shlex.split(os.getenv("MUSE_NOTICER_SENDER", ""))
    if not command or shutil.which(command[0]) is None:
        raise RuntimeError("Muse sender executable is unavailable")
    return command


async def send_text(command, chunk):
    global last_sent

    await asyncio.sleep(max(0, 3 - (time.monotonic() - last_sent)))
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(process.communicate(chunk.encode()), 12)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        last_sent = time.monotonic()
    if process.returncode:
        raise RuntimeError("Muse sender failed")


def pack_chunks(messages):
    text, acknowledgements = "", []
    for chunk, delivery, next_chunk in messages:
        if text and len(text) + 2 + len(chunk) > MAX_TEXT:
            yield text, acknowledgements
            text, acknowledgements = "", []
        text = f"{text}\n\n{chunk}" if text else chunk
        acknowledgements.append((delivery, next_chunk))
    if text:
        yield text, acknowledgements


async def deliver_many(entries):
    command = sender_command()
    results = {}
    async with send_lock:
        with closing(state_db()) as db:
            with db:
                db.execute(
                    "DELETE FROM deliveries WHERE sent_at < ?", (time.time() - 86400,)
                )
            messages = []
            for delivery, (payload, active) in entries.items():
                if not active():
                    results[delivery] = "expired"
                    continue
                text = payload["markdown_text"]
                chunks = [
                    text[index : index + MAX_TEXT]
                    for index in range(0, len(text), MAX_TEXT)
                ]
                entry = db.execute(
                    "SELECT next_chunk FROM deliveries WHERE id=?", (delivery,)
                ).fetchone()
                start = entry[0] if entry else 0
                results[delivery] = (
                    "delivered" if start < len(chunks) else "duplicate_ignored"
                )
                messages.extend(
                    (chunk, delivery, index + 1)
                    for index, chunk in enumerate(chunks[start:], start)
                )

            # Record how much of each event was sent, even when another chunk fails later.
            for chunk, acknowledgements in pack_chunks(
                message for message in messages if entries[message[1]][1]()
            ):
                await send_text(command, chunk)
                sent_at = time.time()
                with db:
                    db.executemany(
                        "INSERT INTO deliveries VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
                        "SET next_chunk=excluded.next_chunk, sent_at=excluded.sent_at",
                        [
                            (delivery, next_chunk, sent_at)
                            for delivery, next_chunk in acknowledgements
                        ],
                    )
    return results


class NotificationWindow:
    def __init__(self):
        self.pending = {}
        self.runner = None

    async def deliver(self, payload, active=lambda: True):
        key = payload["delivery_id"]
        if payload.get("severity") == "high":
            return (await deliver_many({key: (payload, active)}))[key]

        if key not in self.pending:
            self.pending[key] = (
                payload,
                active,
                asyncio.get_running_loop().create_future(),
            )
        result = self.pending[key][2]
        if self.runner is None:
            self.runner = asyncio.create_task(self.flush())
        return await asyncio.shield(result)

    async def flush(self):
        await asyncio.sleep(WINDOW_SECONDS)
        batch, self.pending = self.pending, {}
        self.runner = None
        try:
            results = await deliver_many(
                {key: (payload, active) for key, (payload, active, _) in batch.items()}
            )
        except SEND_ERRORS:
            for _, _, future in batch.values():
                future.set_exception(RuntimeError("Muse sender failed"))
        else:
            for key, (_, _, future) in batch.items():
                future.set_result(results[key])


window = NotificationWindow()


def validate_payload(payload):
    if not isinstance(payload, dict):
        raise TypeError("Invalid event")
    for key in ("delivery_id", "event_type", "markdown_text"):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValueError("Missing required delivery fields")
    return payload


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
        payload = validate_payload(json.loads(raw))
        if (
            payload["delivery_id"] != x_noticer_delivery_id
            or payload["event_type"] != x_noticer_event
        ):
            raise ValueError("Mismatched delivery headers")
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid delivery payload") from None
    try:
        return {"status": await window.deliver(payload)}
    except SEND_ERRORS:
        raise HTTPException(503, "Muse sender failed") from None


async def consume_file(root, file):
    try:
        payload = validate_payload(json.loads(file.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return
    except (OSError, ValueError, TypeError):
        with suppress(FileNotFoundError):
            file.replace(root / "failed" / file.name)
        return

    for delay in (*RETRIES, None):
        if not file.is_file():
            return
        try:
            result = await window.deliver(payload, file.is_file)
        except SEND_ERRORS:
            if delay is not None:
                await asyncio.sleep(delay)
                continue
            destination = "failed"
        else:
            if result == "expired":
                return
            destination = "sent"
        with suppress(FileNotFoundError):
            file.replace(root / destination / file.name)
        return


async def consume_files(root):
    for name in ("pending", "sent", "failed"):
        (root / name).mkdir(parents=True, exist_ok=True)
    running = {}
    try:
        while True:
            for file, task in tuple(running.items()):
                if task.done():
                    await task
                    del running[file]
            for file in (root / "pending").glob("*.json"):
                if len(running) == 50:
                    break
                if file not in running:
                    running[file] = asyncio.create_task(consume_file(root, file))
            await asyncio.sleep(1)
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)


async def serve(config, outbox=None):
    consumer = asyncio.create_task(consume_files(outbox)) if outbox else None
    try:
        await uvicorn.Server(config).serve()
    finally:
        if consumer:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-sender", action="store_true")
    modes.add_argument("--outbox", type=Path)
    args = parser.parse_args()
    if args.env:
        load_dotenv(args.env)
    if args.check_sender:
        try:
            sender_command()
        except (RuntimeError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        print("Muse sender executable is configured")
    elif args.outbox or os.getenv("MUSE_PUSH_MODE") == "outbox_file":
        asyncio.run(consume_files(args.outbox or Path(os.environ["MUSE_OUTBOX_DIR"])))
    else:
        config = uvicorn.Config(
            app,
            host=os.getenv("MUSE_BIND_HOST", "127.0.0.1"),
            port=int(os.getenv("MUSE_BIND_PORT", "18790")),
            access_log=False,
            proxy_headers=False,
        )
        outbox = (
            Path(os.environ["MUSE_OUTBOX_DIR"])
            if os.getenv("MUSE_PUSH_MODE") == "both"
            else None
        )
        asyncio.run(serve(config, outbox))


if __name__ == "__main__":
    main()
