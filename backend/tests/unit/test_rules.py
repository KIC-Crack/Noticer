from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.models import Batch, Channel, RawMessage
from app.db.session import now, write_transaction
from app.schemas import NormalizedMessage
from app.services.aggregator import enqueue
from app.services.rule_engine import evaluate
from app.services.todo_router import similarity


def sample(**changes):
    values = dict(
        platform="wechat_linux",
        external_msg_id="example",
        external_channel_id="group",
        channel_type="group",
        channel_name="测试群",
        sender_external_id="teacher",
        sender_name="王老师",
        msg_type="text",
        content_text="请提交课程作业",
        sent_at=now(),
    )
    return NormalizedMessage(**{**values, **changes})


@pytest.mark.parametrize(
    ("changes", "channel", "expect"),
    [
        ({}, {"is_enabled": False}, "channel_disabled"),
        ({"msg_type": "recalled"}, {}, "recalled_event"),
        ({"is_at_all": True}, {"filter_rules_json": {"block_senders": ["teacher"]}}, "blocked_sender"),
        ({"is_announcement": True}, {}, "override:announcement"),
        ({"is_at_me": True, "content_text": "收到"}, {}, "override:at_me"),
        ({"content_text": "  收到 "}, {}, "noise_short_circuit"),
        ({}, {"filter_mode": "all"}, "mode:all"),
        ({}, {"filter_rules_json": {"allow_senders": ["王老师"]}}, "rule:sender"),
        ({}, {"filter_rules_json": {"include_keywords": ["课程"]}}, "rule:keyword"),
        (
            {"content_text": "请于 12 月 8 日截止"},
            {"filter_rules_json": {"include_regexes": [r"\d+\s*月"]}},
            "rule:regex",
        ),
        ({"msg_type": "file"}, {}, "rule:media"),
        ({}, {}, "rule_miss"),
    ],
)
def test_rule_order(changes, channel, expect):
    defaults = {"is_enabled": True, "filter_mode": "rule_match", "filter_rules_json": {}}
    assert evaluate(sample(**changes), SimpleNamespace(**{**defaults, **channel}))[1] == expect


def test_numbered_assignments_are_distinct():
    assert similarity("提交第十次课程报告", "提交第九次课程报告") < 85
    assert similarity("请提交第十次课程报告", "提交第十次课程报告") == 100


def test_sliding_window_limits(system):
    client, app, *_ = system

    async def run():
        async with app.state.sessions() as db, write_transaction(db):
            channel = Channel(
                platform="wechat_linux",
                external_channel_id="test-window",
                channel_type="group",
                display_name="窗口测试",
                window_seconds=75,
            )
            db.add(channel)
            await db.flush()
            at = now()

            async def add(index, seconds):
                received = at + timedelta(seconds=seconds)
                message = RawMessage(
                    platform=channel.platform,
                    channel_id=channel.id,
                    external_msg_id=str(index),
                    sender_external_id="teacher",
                    sender_name="王老师",
                    msg_type="text",
                    content_text="聚合测试",
                    sent_at=received,
                    expires_at=received + timedelta(days=1),
                )
                await enqueue(db, message, channel, received)
                db.add(message)
                return message.batch_id

            main = await add(0, 0)
            assert await add(1, 70) == main
            assert await add(2, 140) == main
            batch = await db.get(Batch, main)
            assert batch.window_expires_at == at + timedelta(seconds=180)
            new = await add(3, 181)
            assert new != main
            for index in range(4, 23):
                assert await add(index, 181) == new
            records = (await db.scalars(select(Batch).order_by(Batch.window_started_at))).all()
            assert records[-1].message_count == 20
            assert records[-1].window_expires_at == at + timedelta(seconds=181)
            assert await add(23, 182) not in {main, new}

    client.portal.call(run)
