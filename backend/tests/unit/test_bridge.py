import asyncio
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing, suppress
from datetime import datetime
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


def test_wechat4_shards_and_nickname_precedence(tmp_path, bridge_modules):
    _, parse, _ = bridge_modules
    from bridge.key_manager import KeyManager, SourceNotReady
    from bridge.wcdb_reader import WeChat4WCDBSource

    root = tmp_path / "xwechat_files"
    source = WeChat4WCDBSource(root, KeyManager())
    with pytest.raises(SourceNotReady):
        source.channels()
    storage = root / "wxid_account" / "db_storage"
    for name in ("contact", "session", "message"):
        (storage / name).mkdir(parents=True)
    group = "course@chatroom"
    with closing(sqlite3.connect(storage / "contact/contact.db")) as db, db:
        db.executescript("""
            CREATE TABLE contact(username, nick_name, remark);
            INSERT INTO contact VALUES ('course@chatroom', '机器学习课程群', '');
            INSERT INTO contact VALUES ('teacher', '用户昵称', '老师备注');
            INSERT INTO contact VALUES ('student', '学生昵称', '');
            CREATE TABLE chat_room(username, room_data);
            CREATE TABLE chat_room_member(chat_room_name, member_username, chatroom_display_name);
            INSERT INTO chat_room_member VALUES ('course@chatroom', 'teacher', '老师群昵称');
        """)
        members = {"members": [{"username": "student", "display_name": "学生群昵称"}]}
        db.execute("INSERT INTO chat_room VALUES (?, ?)", (group, json.dumps(members)))
    with closing(sqlite3.connect(storage / "session/session.db")) as db, db:
        db.executescript("""
            CREATE TABLE SessionTable(username, display_name);
            INSERT INTO SessionTable VALUES ('private', '私聊会话');
        """)
    digest = hashlib.md5(group.encode(), usedforsecurity=False).hexdigest()
    with closing(sqlite3.connect(storage / "message/message_0.db")) as db, db:
        db.executescript(f"""CREATE TABLE Msg_{digest}(local_id INT, create_time INT,
                          local_type INT, server_id, real_sender_id INT, message_content);
                          CREATE TABLE Name2Id(user_name);
                          INSERT INTO Name2Id VALUES ('teacher');""")
        db.execute(f"INSERT INTO Msg_{digest} VALUES (1,?,1,1000,1,?)", (int(time.time()), "作业通知"))
    with closing(sqlite3.connect(storage / "message/biz_message_1.db")) as db, db:
        db.executescript("""CREATE TABLE MSG(localId INT, createTime INT, type INT,
                            msgSvrId, strTalker, real_sender_id, strContent);""")
        db.executemany(
            "INSERT INTO MSG VALUES (1,?,1,?,?,?,?)",
            [
                (int(time.time()), 1001, group, "student", "收到课程通知"),
                (int(time.time()), 2000, "private", "other", "不应加载的私聊正文"),
            ],
        )
    channels, batches = source.read({group: {"enable_image_vision": True}}, {}, int(time.time()) - 600)
    assert channels["private"]["display_name"] == "私聊会话"
    assert channels[group]["display_name"] == "机器学习课程群"
    assert len(batches) == 2
    rows = [row for channel, records, _ in batches.values() for row in records if channel == group]
    assert {row["external_msg_id"] for row in rows} == {1000, 1001}
    assert all(parse(row, channels[group], "", "fixture")["msg_type"] == "text" for row in rows)
    account = storage.parent
    assert source.sender_name(group, "teacher", "", account) == "老师备注"
    assert source.sender_name(group, "student", "", account) == "学生群昵称"
    assert source.sender_name("other", "student", "", account) == "学生昵称"
    assert source.sender_name(group, "unknown", "", account) == "unknown"
    cursors = {key: cursor for key, (_, _, cursor) in batches.items()}
    assert all(not page[1] for page in source.read({group: {}}, cursors, int(time.time()) - 600)[1].values())


@pytest.mark.parametrize(
    ("format_name", "mime"),
    [
        ("JPEG", "image/jpeg"),
        ("PNG", "image/png"),
        ("GIF", "image/gif"),
        ("WEBP", "image/webp"),
    ],
)
def test_authorized_xor_cache_decoding(tmp_path, bridge_modules, format_name, mime):
    import io

    from bridge.media_decoder import wechat_image
    from bridge.parser import image_details
    from PIL import Image

    account = tmp_path / "wxid_account"
    now_at = int(time.time())
    month = datetime.fromtimestamp(now_at).strftime("%Y-%m")
    group = "school@chatroom"
    hashed = hashlib.md5(group.encode(), usedforsecurity=False).hexdigest()
    image_dir = account / "msg" / "attach" / hashed / month / "Img"
    image_dir.mkdir(parents=True)
    photo = io.BytesIO()
    Image.new("RGB", (18, 20), "orange").save(photo, format=format_name)
    original = photo.getvalue()
    image_id = hashlib.md5(original, usedforsecurity=False).hexdigest()
    xor = bytes(value ^ 0x83 for value in original)
    file = image_dir / f"{image_id}_t.dat"
    file.write_bytes(xor)
    row = {
        "content": f'wxid_author:\n<msg><img md5="{image_id}" /></msg>',
        "local_id": 1,
        "sent_at": now_at,
        "account_dir": str(account),
    }
    info = image_details(row)
    assert wechat_image(tmp_path, info, group) is None
    assert wechat_image(tmp_path, info, group, thumbnails=True) == (file.name, mime, original)
    assert wechat_image(tmp_path, info, "private@chatroom", thumbnails=True) is None
    assert file.read_bytes() == xor


async def test_watcher_waits_for_login_and_follows_a_new_directory(tmp_path, bridge_modules):
    from bridge.watcher import watch

    wake = asyncio.Event()
    root = tmp_path / "absent"
    current = root
    task = asyncio.create_task(watch(root, wake, recursive=True, locate=lambda: current, poll_interval=0.05))
    try:
        await asyncio.sleep(0.12)
        assert not wake.is_set() and not task.done()
        folder = root / "message"
        folder.mkdir(parents=True)
        await asyncio.wait_for(wake.wait(), 4)
        wake.clear()
        await asyncio.sleep(0.15)
        (folder / "message_0.db-wal").write_bytes(b"WAL fixture")
        await asyncio.wait_for(wake.wait(), 4)
        wake.clear()
        current = tmp_path / "another-account"
        current.mkdir()
        await asyncio.wait_for(wake.wait(), 4)
        assert not task.done()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(("profile", "algorithm"), [("A", "SHA256"), ("B", "SHA512")])
def test_sqlcipher_profiles_and_authorized_cache(tmp_path, bridge_modules, profile, algorithm):
    from bridge.key_manager import KeyManager, SourceReadError
    from sqlcipher3 import dbapi2 as sqlcipher

    storage = tmp_path / "account" / "db_storage"
    storage.mkdir(parents=True)
    encrypted = storage / "message.db"
    key = "aa" * 32
    with closing(sqlcipher.connect(encrypted)) as db, db:
        db.execute(f"""PRAGMA key = "x'{key}'" """)
        db.execute("PRAGMA cipher_compatibility = 4")
        db.execute("PRAGMA cipher_page_size = 4096")
        db.execute("PRAGMA kdf_iter = 256000")
        db.execute(f"PRAGMA cipher_hmac_algorithm = HMAC_{algorithm}")
        db.execute(f"PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_{algorithm}")
        assert db.execute("PRAGMA cipher_hmac_algorithm").fetchone() == (f"HMAC_{algorithm}",)
        db.execute("CREATE TABLE local_fixture(id INT)")
        db.execute("INSERT INTO local_fixture VALUES (42)")
    key_file = tmp_path / "provided.key"
    key_file.write_text(json.dumps({"keys": {"message.db": key}}), encoding="ascii")
    cache = tmp_path / "state" / "key_cache.json"
    manager = KeyManager(key_file, cache)
    with manager.open(encrypted, storage) as db:
        assert db.execute("SELECT id FROM local_fixture").fetchone() == (42,)
        assert db.execute("PRAGMA query_only").fetchone() == (1,)
    record = json.loads(cache.read_text())["accounts"][str(storage.parent.resolve())]["message.db"]
    assert record["profile"] == profile
    if os.name != "nt":
        assert cache.stat().st_mode & 0o777 == 0o600
    with KeyManager(cache_file=cache).open(encrypted, storage) as db:
        assert db.execute("SELECT id FROM local_fixture").fetchone() == (42,)
    with pytest.raises(SourceReadError, match="验证"):
        with KeyManager(cache_file=cache, force=True).open(encrypted, storage):
            pass
