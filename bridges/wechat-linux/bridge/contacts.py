"""Build a local-only contact and room nickname index from a WeChat account."""

import json
from dataclasses import dataclass, field

from bridge.parser import xml
from bridge.wcdb_reader import column, columns, guess_type, quoted, tables_of


def rows(db, table, aliases):
    layout = columns(db, table)
    names = [column(layout, *fields) for fields in aliases]
    return db.execute(f"SELECT {', '.join(names)} FROM {quoted(table)}")


def first(record, *fields):
    for key in fields:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def room_members(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str) or len(raw) > 250000:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        root = xml(raw)
        if root is None:
            return
        for member in root.iter():
            fields = {child.tag.casefold(): child.text for child in member}
            fields.update(
                {key.casefold(): value for key, value in member.attrib.items()}
            )
            user = first(
                fields, "username", "user_name", "wxid", "membername", "member_name"
            )
            name = first(fields, "displayname", "display_name", "nickname", "nick_name")
            if user and name:
                yield user, name
        return
    if isinstance(data, dict):
        data = data.get("members", data.get("member_list", data))
        if isinstance(data, dict):
            yield from (
                (key, value)
                for key, value in data.items()
                if isinstance(value, str) and value
            )
            return
    if isinstance(data, list):
        for member in data:
            if isinstance(member, dict):
                user = first(member, "username", "user_name", "wxid", "member_name")
                name = first(
                    member,
                    "chatroom_display_name",
                    "display_name",
                    "displayName",
                    "nickname",
                )
                if user and name:
                    yield user, name


@dataclass
class ContactIndex:
    contacts: dict = field(default_factory=dict)
    members: dict = field(default_factory=dict)
    sessions: dict = field(default_factory=dict)

    def nickname(self, channel, username):
        remark, nickname = self.contacts.get(username, ("", ""))
        return remark or self.members.get((channel, username)) or nickname or username

    def knows(self, channel, username):
        return username in self.contacts or (channel, username) in self.members

    def channels(self):
        return {
            username: {
                "external_channel_id": username,
                "channel_type": guess_type(username),
                "display_name": (
                    next(
                        (value for value in self.contacts.get(username, ()) if value),
                        "",
                    )
                    or self.sessions.get(username)
                    or username
                )[:128],
            }
            for username in self.contacts.keys() | self.sessions.keys()
            if isinstance(username, str) and 0 < len(username) <= 128
        }

    def add_contacts(self, db):
        tables = tables_of(db)
        contact = tables.get("contact") or tables.get("contacts")
        if contact:
            for username, nickname, remark in rows(
                db,
                contact,
                [
                    ("username", "user_name", "strUsrName"),
                    ("nick_name", "nickname", "display_name"),
                    ("remark", "conremark", "alias_name"),
                ],
            ):
                if isinstance(username, str) and username:
                    self.contacts[username] = (
                        remark.strip() if isinstance(remark, str) else "",
                        nickname.strip() if isinstance(nickname, str) else "",
                    )
        room = tables.get("chat_room") or tables.get("chatroom")
        if room:
            for channel, raw in rows(
                db,
                room,
                [
                    ("username", "chatroom_name", "room_name", "chat_room_name"),
                    (
                        "room_data",
                        "roomdata",
                        "members",
                        "member_list",
                        "ext_buffer",
                        "extbuf",
                    ),
                ],
            ):
                if not isinstance(channel, str) or not channel:
                    continue
                self.sessions.setdefault(channel, "")
                self.members.update(
                    {(channel, user): name for user, name in room_members(raw)}
                )

        members = tables.get("chat_room_member") or tables.get("chatroommember")
        if members:
            for channel, user, name in rows(
                db,
                members,
                [
                    (
                        "chatroom_name",
                        "chat_room_name",
                        "chatroom_username",
                        "room_name",
                    ),
                    ("username", "user_name", "member_name", "member_username"),
                    ("chatroom_display_name", "display_name", "nick_name", "nickname"),
                ],
            ):
                if all(
                    isinstance(item, str) and item for item in (channel, user, name)
                ):
                    self.members[channel, user] = name

    def add_sessions(self, db):
        tables = tables_of(db)
        session = (
            tables.get("session")
            or tables.get("sessiontable")
            or tables.get("sessions")
        )
        if session:
            for username, name in rows(
                db,
                session,
                [
                    ("username", "user_name", "chat_name", "strUsrName", "talker"),
                    ("display_name", "nick_name", "nickname", "name"),
                ],
            ):
                if isinstance(username, str) and username:
                    self.sessions[username] = name if isinstance(name, str) else ""
