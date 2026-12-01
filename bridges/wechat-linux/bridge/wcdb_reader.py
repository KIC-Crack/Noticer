import hashlib
import re

from bridge.key_manager import open_readonly


class SourceSchemaError(ValueError):
    pass


def quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def columns(db, table):
    return {
        column[1].casefold(): column[1]
        for column in db.execute(f"PRAGMA table_info({quoted(table)})")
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
        tables = {
            name.casefold(): name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'",
            )
        }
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
        discovered = {}
        with self.connect() as db:
            tables = {
                name.casefold(): name
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table'",
                )
            }
            channels = self._channels(db)
            shared = tables.get("messages") or tables.get("msg")
            if shared:
                # Apply the whitelist in SQL before loading any message body.
                for channel_id in whitelist.keys() & channels.keys():
                    key = f"{self.prefix}:{shared}:{channel_id}"
                    rows, next_id = self._page(
                        db,
                        shared,
                        channel_id,
                        cursors.get(key),
                        cutoff,
                        limit,
                        shared=True,
                    )
                    discovered[key] = (channel_id, rows, next_id)
            else:
                channel_tables = {
                    name for name in tables if re.fullmatch(r"msg_[0-9a-f]{32}", name)
                }
                if not channel_tables:
                    raise SourceSchemaError("数据源缺少 messages 或可识别的 Msg_* 表")
                for channel_id in whitelist.keys() & channels.keys():
                    table = (
                        "msg_"
                        + hashlib.md5(
                            channel_id.encode(), usedforsecurity=False
                        ).hexdigest()
                    )
                    if table in channel_tables:
                        key = f"{self.prefix}:{table}"
                        rows, next_id = self._page(
                            db,
                            tables[table],
                            channel_id,
                            cursors.get(key),
                            cutoff,
                            limit,
                        )
                        discovered[key] = (channel_id, rows, next_id)
        return channels, discovered

    def _page(self, db, table, channel_id, cursor, cutoff, limit, shared=False):
        layout = columns(db, table)
        index = column(layout, "local_id", "localId", "msgLocalId", required=True)
        sent = column(layout, "sent_at", "create_time", "createTime", required=True)
        condition = ""
        parameters = []
        if shared:
            channel = column(
                layout, "external_channel_id", "talker", "strTalker", required=True
            )
            condition = f"{channel} = ? AND "
            parameters.append(channel_id)
        if cursor is None:
            initial = db.execute(
                f"SELECT max({index}) FROM {quoted(table)} WHERE {condition}{sent} < ?",
                [*parameters, cutoff],
            ).fetchone()[0]
            cursor = initial or 0

        names = (
            (index, "local_id"),
            (
                column(layout, "external_msg_id", "server_id", "msgSvrId"),
                "external_msg_id",
            ),
            (sent, "sent_at"),
            (column(layout, "local_type", "type", required=True), "local_type"),
            (column(layout, "content", "message_content", "strContent"), "content"),
            (column(layout, "sender_external_id", "sender_id"), "sender_external_id"),
            (column(layout, "sender_name"), "sender_name"),
            (column(layout, "msg_extra", "extra"), "msg_extra"),
            (column(layout, "image_path"), "image_path"),
        )
        projection = ", ".join(f'{sql} AS "{alias}"' for sql, alias in names)
        rows = db.execute(
            f"SELECT {projection} FROM {quoted(table)} WHERE {condition}{index} > ? ORDER BY {index} LIMIT ?",
            [*parameters, cursor, limit],
        ).fetchall()
        return (
            [dict(zip((alias for _, alias in names), row)) for row in rows],
            rows[-1][0] if rows else cursor,
        )


def guess_type(channel):
    if channel.endswith("@chatroom"):
        return "group"
    return "official_account" if channel.startswith("gh_") else "direct"
