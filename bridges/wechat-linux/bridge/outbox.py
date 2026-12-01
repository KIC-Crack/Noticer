import json
import sqlite3
import time
from contextlib import contextmanager


class Outbox:
    def __init__(self, file):
        file.parent.mkdir(parents=True, exist_ok=True)
        self.file = file
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS cursors (
                  source_key TEXT PRIMARY KEY, last_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending (
                  external_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, payload TEXT NOT NULL, image TEXT,
                  queued_at REAL NOT NULL DEFAULT (unixepoch())
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.file, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def cursors(self):
        with self.connect() as db:
            return dict(
                db.execute("SELECT source_key, last_id FROM cursors").fetchall()
            )

    def add(self, key, cursor, records):
        with self.connect() as db:
            db.executemany(
                "INSERT OR IGNORE INTO pending(external_id, channel_id, payload, image) VALUES (?, ?, ?, ?)",
                [
                    (
                        msg["external_msg_id"],
                        msg["external_channel_id"],
                        json.dumps(msg),
                        image,
                    )
                    for msg, image in records
                ],
            )
            db.execute(
                "INSERT INTO cursors VALUES (?, ?) ON CONFLICT(source_key) DO UPDATE SET last_id=excluded.last_id",
                (key, cursor),
            )

    def page(self, limit=50):
        with self.connect() as db:
            return [
                (json.loads(payload), image, queued_at)
                for payload, image, queued_at in db.execute(
                    "SELECT payload, image, queued_at FROM pending ORDER BY rowid LIMIT ?",
                    (limit,),
                )
            ]

    def discard_disallowed(self, whitelist):
        with self.connect() as db:
            pending = db.execute("SELECT DISTINCT channel_id FROM pending").fetchall()
            db.executemany(
                "DELETE FROM pending WHERE channel_id=?",
                [row for row in pending if row[0] not in whitelist],
            )
            db.execute(
                "DELETE FROM pending WHERE queued_at < ?", (time.time() - 30 * 86400,)
            )

    def update_payload(self, msg):
        with self.connect() as db:
            db.execute(
                "UPDATE pending SET payload=?, image=NULL WHERE external_id=?",
                (json.dumps(msg), msg["external_msg_id"]),
            )

    def complete(self, ids):
        with self.connect() as db:
            db.executemany(
                "DELETE FROM pending WHERE external_id=?", [(key,) for key in ids]
            )
