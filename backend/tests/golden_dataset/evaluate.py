"""Evaluate labeled, redacted examples with the configured text model."""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.db.session import make_engine, sessions
from app.services.configuration import load_config
from app.services.extractor import SYSTEM_PROMPT, Extraction
from app.services.llm_client import LLMClient, LLMError


class MeteredClient(LLMClient):
    def __init__(self, http):
        super().__init__(http, None)
        self.tokens = 0

    async def log(self, profile, task, batch_id, started, status, usage=None, error=None):
        if isinstance(usage, dict):
            self.tokens += sum(usage.get(key) or 0 for key in ("prompt_tokens", "completion_tokens"))


def prompt(case):
    active = case.get("active")
    context = f"[{active['id']} todo {active['due_at']}] {active['title']}" if active else "无"
    zone = ZoneInfo(case.get("timezone", "Asia/Shanghai"))
    reference = datetime.fromisoformat(case.get("reference_time", "2026-12-01T10:00:00+08:00"))
    if reference.tzinfo is None:
        raise ValueError("reference_time must include an offset")
    local = reference.astimezone(zone)
    stamp = local.isoformat()
    weekday = "一二三四五六日"[local.weekday()]
    messages = "\n".join(
        f"[msg_id={index} {stamp}]\n{body}" for index, body in enumerate(case["messages"], 1)
    )
    return (
        f"当前本地时间 {stamp}（星期{weekday}，{zone.key}）\n"
        f"来源 wechat_linux {case['channel']}（group）\n已有活跃待办\n{context}\n"
        f"本批消息（按发送时间排序）\n{messages}"
    )


def fraction(correct, total):
    return round(correct / total, 4) if total else None


async def evaluate(dataset, check=False):
    settings = Settings()
    engine = make_engine(settings.database_url)
    try:
        async with sessions(engine)() as db:
            config = await load_config(db, settings)
    finally:
        await engine.dispose()
    if not config.text_profile.base_url or not config.text_profile.model:
        print("请先配置真实文本模型")
        return 1
    with dataset.open(encoding="utf-8") as file:
        examples = json.load(file)
    actions_found = action_correct = true_positive = actual = expected = 0
    dues = due_detected = due_correct = duplicates = duplicate_creates = 0
    reschedules = reschedule_correct = model_errors = 0
    async with httpx.AsyncClient(trust_env=False) as http:
        client = MeteredClient(http)
        for case in examples:
            expected += case["expect"] != "ignore"
            duplicates += case["expect"] == "merge_source"
            reschedules += case["expect"] == "update"
            dues += bool(case.get("due_at") and case["expect"] != "merge_source")
            try:
                result = await client.call(
                    config.text_profile,
                    [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt(case)},
                    ],
                    Extraction,
                    "extract_todo",
                )
            except LLMError as error:
                model_errors += 1
                print(f"{case['id']}: {error}")
                continue
            actions = (
                [
                    action
                    for action in result.actions
                    if action.action != "ignore" and action.confidence >= config.inbox_threshold
                ]
                if result.has_actionable_item
                else []
            )
            selected = next((action for action in actions if action.action == case["expect"]), None)
            actual += bool(actions)
            true_positive += bool(actions) and case["expect"] != "ignore"
            action_correct += bool(selected) or (case["expect"] == "ignore" and not actions)
            actions_found += len(actions)
            if case["expect"] == "merge_source":
                duplicate_creates += any(action.action == "create" for action in actions)
            target_ok = not case.get("active") or bool(
                selected and selected.target_todo_id == case["active"]["id"]
            )
            deadline = case.get("due_at")
            due_ok = bool(
                selected
                and selected.due_at
                and deadline
                and selected.due_at == datetime.fromisoformat(deadline)
            )
            if deadline and case["expect"] != "merge_source":
                due_detected += bool(selected and selected.due_at and target_ok)
                due_correct += due_ok
            if case["expect"] == "update":
                reschedule_correct += target_ok and due_ok
            if case["expect"] != "ignore" and (
                not selected
                or not target_ok
                or (deadline and case["expect"] != "merge_source" and not due_ok)
            ):
                print(f"{case['id']}: 期望 {case['expect']}，实际 {[action.action for action in actions]}")
        report = {
            "model": config.text_profile.model,
            "dataset": dataset.name,
            "cases": len(examples),
            "model_errors": model_errors,
            "actions_found": actions_found,
            "precision": fraction(true_positive, actual),
            "recall": fraction(true_positive, expected),
            "action_accuracy": fraction(action_correct, len(examples)),
            "deadline_accuracy": fraction(due_correct, dues),
            "deadline_recall": fraction(due_detected, dues),
            "duplicate_create_rate": fraction(duplicate_creates, duplicates),
            "reschedule_accuracy": fraction(reschedule_correct, reschedules),
            "avg_tokens": fraction(client.tokens, len(examples)),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    if model_errors:
        return 1
    if check:
        return int(
            not (
                dues
                and duplicates
                and reschedules
                and due_detected / dues >= 0.95
                and duplicate_creates / duplicates < 0.05
                and reschedule_correct / reschedules >= 0.90
            )
        )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("synthetic.json"))
    parser.add_argument("--check", action="store_true", help="Enforce the three documented metrics")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(evaluate(args.dataset, args.check)))
