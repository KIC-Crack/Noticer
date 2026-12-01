import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import dotenv_values


def config_file():
    if configured := os.environ.get("NOTICER_AGENT_ENV"):
        return Path(configured).expanduser()
    candidates = (
        Path.home() / "noticer" / ".env.agent",
        Path("/opt/noticer/.env.agent"),
        Path(__file__).resolve().parents[2] / "deploy" / ".env.agent",
    )
    return next((path for path in candidates if path.is_file()), candidates[-1])


def due_at(value, timezone):
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(timezone))
    return dt.isoformat()


def parser():
    top = argparse.ArgumentParser(description="通过本机 Muse Agent API 管理 Noticer")
    top.add_argument("--json", action="store_true", help="输出 JSON")
    sub = top.add_subparsers(dest="command", required=True)
    commands = {
        name: sub.add_parser(name)
        for name in (
            "status",
            "test-notify",
            "digest",
            "list",
            "inbox",
            "done",
            "confirm",
            "dismiss",
            "add",
        )
    }
    for command in commands.values():
        command.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON"
        )
    commands["test-notify"].add_argument(
        "--channel", choices=("muse_ilink", "smtp", "webhook")
    )
    commands["digest"].add_argument(
        "--scope", choices=("today", "upcoming", "all"), default="today"
    )
    commands["list"].add_argument("--status", default="todo,in_progress")
    commands["list"].add_argument("--q")
    commands["list"].add_argument("--limit", type=int, default=20)
    commands["inbox"].add_argument("--limit", type=int, default=10)
    for name in ("done", "confirm", "dismiss"):
        commands[name].add_argument("todo_id")
    commands["confirm"].add_argument("--due")
    commands["confirm"].add_argument("--title")
    commands["dismiss"].add_argument("--reason")
    commands["add"].add_argument("--title", required=True)
    commands["add"].add_argument("--due")
    commands["add"].add_argument(
        "--priority", choices=("urgent", "high", "medium", "low"), default="medium"
    )
    return top


def execute(client, args, timezone):
    cmd = args.command
    if cmd == "status":
        return client.get("status")
    if cmd == "test-notify":
        return client.post("test-notify", json={"channel": args.channel})
    if cmd == "digest":
        return client.get("digest", params={"scope": args.scope})
    if cmd in {"list", "inbox"}:
        status = "pending_confirm" if cmd == "inbox" else args.status
        params = {"status": status, "limit": args.limit}
        if getattr(args, "q", None):
            params["q"] = args.q
        return client.get("todos", params=params)
    if cmd == "add":
        return client.post(
            "todos",
            json={
                "title": args.title,
                "due_at": due_at(args.due, timezone),
                "priority": args.priority,
            },
        )
    identifier = args.todo_id
    if not (
        8 <= len(identifier) <= 26 and identifier.isascii() and identifier.isalnum()
    ):
        raise ValueError("待办编号应为 8 至 26 位字母或数字")
    verb = "complete" if cmd == "done" else cmd
    body = {}
    if cmd == "confirm":
        if args.due:
            body["due_at"] = due_at(args.due, timezone)
        if args.title:
            body["title"] = args.title
    if cmd == "dismiss" and args.reason:
        body["reason"] = args.reason
    return client.post(f"todos/{identifier}/{verb}", json=body)


def emit(data, structured, stream):
    if not structured and "markdown_text" in data:
        print(data["markdown_text"], file=stream)
    elif not structured and "items" in data:
        for todo in data["items"]:
            print(
                f"{todo['short_id']}  {todo['title']}  {todo.get('due_local') or '无截止时间'}",
                file=stream,
            )
        if not data["items"]:
            print("未找到待办", file=stream)
    else:
        print(
            json.dumps(data, ensure_ascii=False, indent=None if structured else 2),
            file=stream,
        )


def main():
    args = parser().parse_args()
    options = {**dotenv_values(config_file()), **os.environ}
    token = options.get("NOTICER_MUSE_API_TOKEN")
    if not token:
        emit(
            {"error": {"message": "缺少 NOTICER_MUSE_API_TOKEN"}}, args.json, sys.stderr
        )
        return 2
    base = options.get("NOTICER_AGENT_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        with httpx.Client(
            base_url=base + "/api/v1/agent/",
            timeout=75,
            trust_env=False,
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            response = execute(
                client, args, options.get("NOTICER_TIMEZONE") or "Asia/Shanghai"
            )
            data = response.json()
        emit(data, args.json, sys.stdout if response.is_success else sys.stderr)
        return 0 if response.is_success and data.get("status") != "failed" else 1
    except httpx.HTTPError as exc:
        emit(
            {"error": {"message": f"Agent API 请求失败（{type(exc).__name__}）"}},
            args.json,
            sys.stderr,
        )
    except (ValueError, KeyError) as exc:
        emit(
            {"error": {"message": f"输入或响应格式无效（{type(exc).__name__}）"}},
            args.json,
            sys.stderr,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
