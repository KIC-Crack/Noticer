import sqlite3
import time
from pathlib import Path

import pytest


@pytest.fixture
def bridge_modules(monkeypatch):
    bridge = Path(__file__).resolve().parents[3] / "bridges" / "wechat-linux"
    monkeypatch.syspath_prepend(str(bridge))
    from bridge.outbox import Outbox
    from bridge.parser import parse
    from bridge.wcdb_reader import ReadOnlySource

    return ReadOnlySource, parse, Outbox


def test_privacy_gate_cursor_and_outbox(tmp_path, bridge_modules):
    source_type, parse, outbox_type = bridge_modules
    from bridge.key_manager import SourceReadError

    path = tmp_path / "source.db"
    now = int(time.time())
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE channels (external_channel_id, display_name, channel_type);
            CREATE TABLE messages (external_channel_id, local_id INTEGER, sent_at INTEGER,
                  local_type INTEGER, external_msg_id, content, image_path);
            INSERT INTO channels VALUES ('group@chatroom', '允许群聊', 'group');
            INSERT INTO channels VALUES ('private', '私聊', 'direct');
        """)
        rows = [
            ("group@chatroom", 1, now - 601, 1, "stale", "超过回看范围", None),
            ("group@chatroom", 2, now, 1, "allowed", "wxid_teacher:\n请提交课程作业", None),
            ("private", 3, now, 3, "private", "不可读取", "private.png"),
        ]
        db.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    outbox = outbox_type(tmp_path / "state.db")
    source = source_type(path)
    whitelist = {"group@chatroom": {"enable_image_vision": True}}
    channels, page = source.read(whitelist, {}, now - 600)
    [(key, (channel, rows, cursor))] = page.items()
    assert channel == "group@chatroom" and [row["external_msg_id"] for row in rows] == ["allowed"]
    message = parse(rows[0], channels[channel], "", key)
    assert message["content_text"] == "请提交课程作业"
    assert message["sender_external_id"] == "wxid_teacher"
    outbox.add(key, cursor, [(message, None)])
    assert outbox_type(tmp_path / "state.db").page()[0][0] == message
    assert source.read(whitelist, outbox.cursors(), now - 600)[1][key][1] == []
    with pytest.raises(SourceReadError, match="以只读模式"):
        with source.connect() as conn:
            conn.execute("DELETE FROM channels")
    outbox.discard_disallowed({})
    assert outbox.page() == []


@pytest.mark.parametrize(
    ("type_id", "content", "checks"),
    [
        (
            49,
            "<msg><appmsg><type>5</type><title>报名</title><url>https://example.com/</url></appmsg></msg>",
            {"msg_type": "card"},
        ),
        (49, "<msg><appmsg><type>6</type><title>说明.pdf</title></appmsg></msg>", {"msg_type": "file"}),
        (49, "<appmsg><type>19</type><title>聊天记录</title></appmsg>", {"msg_type": "card"}),
        (49, "<appmsg><type>33</type><title>腾讯文档</title></appmsg>", {"msg_type": "card"}),
        (
            49,
            "<appmsg><type>57</type><title>延迟一周</title><refermsg><content>交报告</content></refermsg></appmsg>",
            {"msg_type": "text", "content_text": "延迟一周"},
        ),
        (
            49,
            "<appmsg><type>87</type><des>今晚前提交</des></appmsg>",
            {"is_announcement": True, "is_at_all": True},
        ),
        (34, '<msg><voicemsg voicelength="3000"/></msg>', {"media": {"duration_sec": 3}}),
        (
            10002,
            "<sysmsg><revokemsg><newmsgid>1337</newmsgid></revokemsg></sysmsg>",
            {"msg_type": "recalled", "recalled_external_msg_id": "1337"},
        ),
    ],
)
def test_wechat_message_types(bridge_modules, type_id, content, checks):
    _, parse, _ = bridge_modules
    channel = {"channel_type": "group", "display_name": "测试群", "external_channel_id": "group"}
    row = {
        "content": content,
        "sent_at": int(time.time()),
        "local_type": type_id,
        "local_id": 1,
        "external_msg_id": "id",
        "sender_external_id": "teacher",
        "sender_name": "王老师",
        "msg_extra": None,
    }
    result = parse(row, channel, "", "source")
    assert {key: result[key] for key in checks} == checks
