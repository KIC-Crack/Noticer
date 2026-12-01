"""Exercise the local ingestion contract without a WeChat account."""

import argparse
import io
import os
import secrets
from datetime import UTC, datetime, timedelta

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from PIL import Image, ImageDraw

model = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@model.post("/v1/chat/completions")
async def completion(request: dict):
    last = request["messages"][-1]["content"]
    if isinstance(last, list):
        result = {
            "image_type": "notice_screenshot",
            "contains_actionable_text": True,
            "transcribed_text": "通知截图：课程实验报告需要上传至课程平台。",
        }
    elif "课程实验报告" in last:
        import re

        sources = re.findall(r"msg_id=([A-Z0-9]{26})", last)
        result = {
            "has_actionable_item": True,
            "batch_summary": "课程实验报告提交",
            "actions": [
                {
                    "action": "create",
                    "title": "提交课程实验报告",
                    "confidence": 0.96,
                    "description": "将实验报告上传至课程平台。",
                    "due_at": (datetime.now(UTC) + timedelta(hours=18)).isoformat(),
                    "due_precision": "exact_minute",
                    "source_msg_ids": sources,
                }
            ],
        }
    elif "ok" in last:
        result = {"ok": True}
    else:
        result = {"has_actionable_item": False, "batch_summary": "无待办", "actions": []}
    import json

    return {
        "choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 60},
    }


def inject(args):
    load_dotenv()
    token = os.environ["NOTICER_ADAPTER_TOKEN"]
    platform = "wechat_linux"
    external = "noticer-mock@chatroom"
    base = f"/internal/v1/adapters/{platform}"
    with httpx.Client(base_url=args.core, timeout=20, trust_env=False) as client:
        headers = {"Authorization": f"Bearer {token}"}
        client.post(
            base + "/heartbeat",
            headers=headers,
            json={
                "health_status": "online",
                "status_detail": "本地模拟注入器",
            },
        ).raise_for_status()
        client.post(
            base + "/channels/sync",
            headers=headers,
            json={
                "channels": [
                    {
                        "external_channel_id": external,
                        "display_name": "Noticer 模拟课程群",
                        "channel_type": "group",
                    }
                ],
            },
        ).raise_for_status()
        if args.configure_demo:
            client.post(
                "/api/v1/auth/login",
                json={
                    "username": os.getenv("NOTICER_ADMIN_USERNAME", "admin"),
                    "password": os.environ["NOTICER_ADMIN_INIT_PASSWORD"],
                },
            ).raise_for_status()
            row = (
                client.get("/api/v1/channels", params={"q": "Noticer 模拟课程群"})
                .raise_for_status()
                .json()["items"][0]
            )
            client.patch(
                "/api/v1/channels/" + row["id"],
                json={
                    "is_enabled": True,
                    "window_seconds": 2,
                },
            ).raise_for_status()
            config = client.get("/api/v1/settings").raise_for_status().json()
            for key in ("text_profile", "vision_profile"):
                config[key].update(base_url=args.model_url, model="noticer-mock", api_key="")
            client.put("/api/v1/settings", json=config).raise_for_status()
        rows = client.get(base + "/whitelist", headers=headers).raise_for_status().json()["channels"]
        if not any(row["external_channel_id"] == external for row in rows):
            print("请在看板启用「Noticer 模拟课程群」，再运行注入脚本。")
            return
        event = args.event_id or secrets.token_hex(8)
        image = Image.new("RGB", (520, 400), "#f2f5fa")
        draw = ImageDraw.Draw(image)
        for index in range(15):
            draw.rectangle((16, index * 22 + 16, 503, index * 22 + 30), fill=(40 + index * 5, 80, 120))
        buffer = io.BytesIO()
        image.save(buffer, "PNG", compress_level=0)
        media = (
            client.post(
                "/internal/v1/ingest/media",
                headers=headers,
                data={"platform": platform, "external_channel_id": external},
                files={"file": ("notice.png", buffer.getvalue(), "image/png")},
            )
            .raise_for_status()
            .json()
        )

        def message(suffix, text=None, **extra):
            return {
                "platform": platform,
                "external_msg_id": f"{event}:{suffix}",
                "external_channel_id": external,
                "channel_type": "group",
                "channel_name": "Noticer 模拟课程群",
                "sender_external_id": "teacher",
                "sender_name": "模拟助教",
                "msg_type": "text",
                "content_text": text,
                "sent_at": datetime.now(UTC).isoformat(),
                **extra,
            }

        payload = {
            "platform": platform,
            "messages": [
                message("text1", "请提交课程实验报告。"),
                message("text2", "明天中午前上传至课程平台。"),
                message("noise", "收到"),
                message("temp", "请到线下提交纸质材料。"),
                message("recall", msg_type="recalled", recalled_external_msg_id=f"{event}:temp"),
                message("image", msg_type="image", media=media),
            ],
        }
        response = client.post(
            "/internal/v1/ingest/messages", headers=headers, json=payload
        ).raise_for_status()
        print(response.text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", default="http://127.0.0.1:8000")
    parser.add_argument("--model-url", default="http://127.0.0.1:8010/v1")
    parser.add_argument("--serve-model", action="store_true")
    parser.add_argument("--configure-demo", action="store_true")
    parser.add_argument("--event-id", help="复用编号可验证幂等")
    args = parser.parse_args()
    if args.serve_model:
        uvicorn.run(model, host="127.0.0.1", port=8010, access_log=False)
    else:
        inject(args)
