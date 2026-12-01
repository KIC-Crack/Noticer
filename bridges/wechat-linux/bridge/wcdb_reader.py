import hashlib
import os
import re
import time
from pathlib import Path

from bridge.key_manager import (
    SourceNotReady,
    SourceReadError,
    configured_manager,
    open_readonly,
)


class SourceSchemaError(ValueError):
    pass


def quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def columns(db, table):
    return {
        column[1].casefold(): column[1]
        for column in db.execute(f"PRAGMA table_info({quoted(table)})")
    }


def tables_of(db):
    return {
        name.casefold(): name
        for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }


def column(layout, *names, required=False):
    for name in names:
        if name.casefold() in layout:
            return quoted(layout[name.casefold()])
    if required:
        raise SourceSchemaError(f"数据源缺少字段 {names[0]}")
    return "NULL"


class ReadOnlySource:
    def __init__(self, path, key_file=None):
        self.path = path
        self.key_file = key_file
        self.prefix = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]

    def connect(self):
        return open_readonly(self.path, self.key_file)

    def channels(self):
        with self.connect() as db:
            return self._channels(db)

    def _channels(self, db):
        tables = tables_of(db)
        name = tables.get("channels")
        if not name:
            raise SourceSchemaError("缺少授权会话索引 channels，参见 Sidecar README")
        layout = columns(db, name)
        ext = column(layout, "external_channel_id", "username", required=True)
        label = column(layout, "display_name", "nickname", required=True)
        kind = column(layout, "channel_type")
        rows = db.execute(
            f"SELECT {ext}, {label}, {kind} FROM {quoted(name)}"
        ).fetchall()
        return {
            key: {
                "external_channel_id": key,
                "channel_type": channel_type or guess_type(key),
                "display_name": (title or key)[:128],
            }
            for key, title, channel_type in rows
            if isinstance(key, str) and 0 < len(key) <= 128
        }

    def read(self, whitelist, cursors, cutoff, limit=200):
        with self.connect() as db:
            channels = self._channels(db)
            return channels, self.read_messages(
                db, whitelist, channels, cursors, cutoff, limit
            )

    def read_messages(
        self, db, whitelist, channels, cursors, cutoff, limit, names=None
    ):
        discovered = {}
        tables = tables_of(db)
        shared = tables.get("messages") or tables.get("msg") or tables.get("message")
        channel_tables = {
            name for name in tables if re.fullmatch(r"msg_[0-9a-f]{32}", name)
        }
        if not shared and not channel_tables:
            raise SourceSchemaError("数据源缺少 messages 或可识别的 Msg_* 表")
        for channel_id in whitelist.keys() & channels.keys():
            if shared:
                # Apply the whitelist in SQL before loading any message body.
                key = f"{self.prefix}:{shared}:{channel_id}"
                rows, cursor = self._page(
                    db,
                    shared,
                    channel_id,
                    cursors.get(key),
                    cutoff,
                    limit,
                    shared=True,
                    names=names,
                )
                discovered[key] = (channel_id, rows, cursor)
            table = (
                "msg_"
                + hashlib.md5(channel_id.encode(), usedforsecurity=False).hexdigest()
            )
            if table in channel_tables:
                key = f"{self.prefix}:{table}"
                rows, cursor = self._page(
                    db,
                    tables[table],
                    channel_id,
                    cursors.get(key),
                    cutoff,
                    limit,
                    names=names,
                )
                discovered[key] = (channel_id, rows, cursor)
        return discovered

    def _page(
        self, db, table, channel_id, cursor, cutoff, limit, shared=False, names=None
    ):
        layout = columns(db, table)
        index = column(layout, "local_id", "localId", "msgLocalId", required=True)
        sent = column(layout, "sent_at", "create_time", "createTime", required=True)
        condition = ""
        parameters = []
        if shared:
            channel = column(
                layout,
                "external_channel_id",
                "talker",
                "strTalker",
                "chat_name",
                "username",
            )
            if channel == "NULL":
                channel = column(layout, "talker_id", "chat_id", required=True)
                channel_id = (names or {}).get(channel_id)
            condition = f"{channel} = ? AND "
            parameters.append(channel_id)
        if cursor is None:
            initial = db.execute(
                f"SELECT max({index}) FROM {quoted(table)} WHERE {condition}{sent} < ?",
                [*parameters, cutoff],
            ).fetchone()[0]
            cursor = initial or 0

        selected = (
            (index, "local_id"),
            (
                column(layout, "external_msg_id", "server_id", "msgSvrId"),
                "external_msg_id",
            ),
            (sent, "sent_at"),
            (column(layout, "local_type", "type", required=True), "local_type"),
            (column(layout, "content", "message_content", "strContent"), "content"),
            (
                column(
                    layout,
                    "sender_external_id",
                    "real_sender_id",
                    "sender_id",
                    "strSender",
                ),
                "sender_external_id",
            ),
            (column(layout, "sender_name"), "sender_name"),
            (
                column(
                    layout, "msg_extra", "extra", "msg_source", "source", "bytesExtra"
                ),
                "msg_extra",
            ),
            (column(layout, "image_path"), "image_path"),
        )
        projection = ", ".join(f'{sql} AS "{alias}"' for sql, alias in selected)
        rows = db.execute(
            f"SELECT {projection} FROM {quoted(table)} WHERE {condition}{index} > ? ORDER BY {index} LIMIT ?",
            [*parameters, cursor, limit],
        ).fetchall()
        return (
            [
                dict(zip((alias for _, alias in selected), row, strict=True))
                for row in rows
            ],
            rows[-1][0] if rows else cursor,
        )


def guess_type(channel):
    if channel.endswith("@chatroom"):
        return "group"
    return "official_account" if channel.startswith("gh_") else "direct"


def contained(path, root):
    return path.resolve().is_relative_to(root.resolve())


def database_files(storage):
    files = [storage / "contact/contact.db", storage / "session/session.db"]
    for pattern in ("message_*.db", "biz_message_*.db"):
        files.extend(sorted((storage / "message").glob(pattern)))
    return [path for path in files if path.is_file() and contained(path, storage)]


def discover_storage(root):
    if not root.is_dir():
        return None
    account = os.getenv("WECHAT_ACCOUNT_DIR")
    if account:
        candidate = root / account / "db_storage"
        return candidate if contained(candidate, root) and candidate.is_dir() else None
    direct = root / "db_storage"
    if direct.is_dir() and contained(direct, root):
        return direct
    options = [
        path
        for path in root.glob("*/db_storage")
        if path.is_dir() and contained(path, root)
    ]

    def activity(storage):
        result = 0
        for path in (storage, *database_files(storage)):
            for file in (path, path.with_name(path.name + "-wal")):
                try:
                    result = max(result, file.stat().st_mtime_ns)
                except FileNotFoundError:
                    continue
        return result, storage.name, storage.parent.name

    return max(options, key=activity, default=None)


def name_ids(db):
    table = tables_of(db).get("name2id")
    if not table:
        return {}
    layout = columns(db, table)
    identifier = column(layout, "id", "row_id", "user_id")
    if identifier == "NULL":
        identifier = "rowid"
    username = column(layout, "user_name", "username", "name", required=True)
    return {
        key: name
        for key, name in db.execute(
            f"SELECT {identifier}, {username} FROM {quoted(table)}"
        )
        if name
    }


class WeChat4WCDBSource:
    def __init__(self, root, manager=None):
        self.root = Path(root)
        self.manager = manager or configured_manager()
        self.catalog = None
        self.catalog_storage = None
        self.catalog_at = 0
        self.failed_shards = 0

    def storage(self):
        return discover_storage(self.root)

    def require_storage(self):
        storage = self.storage()
        if storage is None:
            raise SourceNotReady("等待扫码后的微信账户数据库目录")
        return storage

    def contact_index(self, storage, refresh=False):
        from bridge.contacts import ContactIndex

        at = time.monotonic()
        if self.catalog_storage == storage and self.catalog is not None:
            minimum_age = 5 if refresh else 1800
            if at - self.catalog_at < minimum_age:
                return self.catalog
        index = ContactIndex()
        available = False
        for name, loader in (
            ("contact/contact.db", index.add_contacts),
            ("session/session.db", index.add_sessions),
        ):
            path = storage / name
            if path.is_file() and contained(path, storage):
                with self.manager.open(path, storage) as db:
                    loader(db)
                available = True
        if not available:
            raise SourceNotReady("等待微信联系人和会话数据库")
        self.catalog, self.catalog_storage, self.catalog_at = index, storage, at
        return index

    def channels(self):
        return self.contact_index(self.require_storage(), refresh=True).channels()

    def read(self, whitelist, cursors, cutoff, limit=200):
        storage = self.require_storage()
        index = self.contact_index(storage)
        channels = index.channels()
        batches = {}
        errors = []
        shards = [
            file for file in database_files(storage) if file.parent.name == "message"
        ]
        if not shards:
            raise SourceNotReady("等待微信消息分片")
        for shard in shards:
            try:
                with self.manager.open(shard, storage) as db:
                    ids = name_ids(db)
                    reader = ReadOnlySource(shard)
                    pages = reader.read_messages(
                        db,
                        whitelist,
                        channels,
                        cursors,
                        cutoff,
                        limit,
                        names={name: key for key, name in ids.items()},
                    )
                for channel, rows, _ in pages.values():
                    for row in rows:
                        value = row["sender_external_id"]
                        if isinstance(value, str) and value.isdecimal():
                            value = int(value)
                        sender = (
                            ids.get(value, value) if isinstance(value, int) else value
                        )
                        row["sender_external_id"] = (
                            sender if isinstance(sender, str) else ""
                        )
                        row["account_dir"] = str(storage.parent)
                batches.update(pages)
            except (SourceReadError, SourceSchemaError) as exc:
                errors.append(exc)
        self.failed_shards = len(errors)
        if len(errors) == len(shards):
            raise errors[0]
        return channels, batches

    def sender_name(self, channel, username, fallback, account_dir):
        # Use the account associated with the row even if another account becomes active.
        storage = Path(account_dir) / "db_storage"
        index = self.contact_index(storage)
        if username and not index.knows(channel, username):
            index = self.contact_index(storage, refresh=True)
        resolved = index.nickname(channel, username)
        return resolved if resolved != username else fallback or username
