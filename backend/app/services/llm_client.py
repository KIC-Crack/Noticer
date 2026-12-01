import asyncio
import json
from time import monotonic

import httpx
from pydantic import ValidationError

from app.db.models import LLMCallLog


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, http, sessions):
        self.http = http
        self.sessions = sessions

    async def log(self, profile, task, batch_id, started, status, usage=None, error=None):
        usage = usage if isinstance(usage, dict) else {}

        def count(key):
            value = usage.get(key)
            return min(max(value, 0), 2_147_483_647) if isinstance(value, int) else 0

        async with self.sessions() as db:
            db.add(
                LLMCallLog(
                    batch_id=batch_id,
                    task_type=task,
                    provider_name=profile.provider_name,
                    model_name=profile.model,
                    prompt_tokens=count("prompt_tokens"),
                    completion_tokens=count("completion_tokens"),
                    latency_ms=int((monotonic() - started) * 1000),
                    status=status,
                    error_message=error,
                )
            )
            await db.commit()

    async def call(self, profile, messages, schema, task, batch_id=None):
        if not profile.base_url or not profile.model:
            raise LLMError("模型尚未配置")
        endpoint = str(profile.base_url).rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {profile.api_key}"} if profile.api_key else {}
        payload = {
            "model": profile.model,
            "messages": list(messages),
            "temperature": profile.temperature,
            "max_tokens": profile.max_tokens,
        }
        if profile.supports_json_object:
            payload["response_format"] = {"type": "json_object"}
        transport_retries = 0
        repaired = False
        while True:
            started = monotonic()
            usage = None
            try:
                async with asyncio.timeout(profile.timeout_seconds):
                    response = await self.http.post(
                        endpoint, json=payload, headers=headers, timeout=profile.timeout_seconds
                    )
                response.raise_for_status()
            except (httpx.HTTPError, TimeoutError) as exc:
                timed_out = isinstance(exc, (httpx.TimeoutException, TimeoutError))
                status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                error = f"HTTP {status_code}" if status_code else type(exc).__name__
                await self.log(
                    profile, task, batch_id, started, "timeout" if timed_out else "failed", error=error
                )
                if transport_retries < 3 and (
                    status_code is None or status_code == 429 or status_code >= 500
                ):
                    await asyncio.sleep(2**transport_retries)
                    transport_retries += 1
                    continue
                raise LLMError(error) from None

            try:
                output = response.json()
                usage = output.get("usage")
                content = output["choices"][0]["message"]["content"].strip()
                if content.startswith("```") and content.endswith("```"):
                    content = content.partition("\n")[2].removesuffix("```").strip()
                result = schema.model_validate_json(content)
            except (
                ValidationError,
                json.JSONDecodeError,
                ValueError,
                AttributeError,
                TypeError,
                KeyError,
                IndexError,
            ) as exc:
                await self.log(profile, task, batch_id, started, "parse_error", usage, "模型响应格式无效")
                if repaired:
                    raise LLMError("模型响应两次未通过 JSON 校验") from None
                detail = ""
                if isinstance(exc, ValidationError):
                    detail = "；".join(
                        f"{'.'.join(map(str, item['loc']))}: {item['type']}"
                        for item in exc.errors(include_input=False, include_context=False)[:8]
                    )
                payload["messages"].append(
                    {
                        "role": "user",
                        "content": "上次响应没有通过 JSON 校验。仅按原 Schema 输出合法 JSON。" + detail,
                    }
                )
                repaired = True
                continue
            await self.log(profile, task, batch_id, started, "success", usage)
            return result
