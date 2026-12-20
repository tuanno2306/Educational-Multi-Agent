"""Gemini generateContent transport shared by all agents.

Each call is a normal online request. The existing bounded_map callers control
concurrency; this module does not submit jobs to Google's asynchronous Batch API.
"""

import asyncio
import logging
import math
import time
import threading
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel

from app.observability import event, log_step


UNAVAILABLE_RETRY_DELAYS = (2.0, 5.0)
RATE_WINDOW_SECONDS = 70.0
_rate_lock = threading.Lock()
_request_times = defaultdict(deque)


async def _reserve_request(settings):
    """Share the rolling budget across agents, students, event loops and retries."""
    limit = min(15, max(1, getattr(settings, "gemini_requests_per_window", 15)))
    key = (settings.gemini_base_url.rstrip("/"), settings.assessment_model, settings.gemini_api_key)
    while True:
        with _rate_lock:
            now = time.monotonic()
            window = _request_times[key]
            while window and now - window[0] >= RATE_WINDOW_SECONDS:
                window.popleft()
            if len(window) < limit:
                window.append(now)
                return
            remaining = max(.001, window[0] + RATE_WINDOW_SECONDS - now)
        event("llm.rate_limit.wait", model=settings.assessment_model, limit=limit,
              window_seconds=RATE_WINDOW_SECONDS, seconds=round(remaining, 3))
        # Sleep only the time remaining; cancellation never consumes a slot.
        await asyncio.sleep(remaining)


def _retry_delay(response, default):
    value = response.headers.get("retry-after")
    if value is None:
        return default
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return default
    if not math.isfinite(seconds):
        return default
    return max(0, seconds) if seconds <= 30 else None


class ModelResponseError(ValueError):
    """Gemini returned an invalid response envelope."""


@dataclass(frozen=True)
class ModelReply:
    text: str
    finish_reason: str | None
    usage: dict | None

    @property
    def truncated(self):
        return self.finish_reason == "length"


def _to_gemini_part(part: dict) -> dict:
    if part["type"] == "text":
        return {"text": part["text"]}
    if part["type"] != "image_url":
        raise ValueError("Loại nội dung gửi Gemini không được hỗ trợ.")
    header, _, data = part["image_url"]["url"].partition(",")
    if not header.startswith("data:image/") or not header.endswith(";base64") or not data:
        raise ValueError("Ảnh gửi Gemini cần dữ liệu base64.")
    return {"inlineData": {"mimeType": header.removeprefix("data:").removesuffix(";base64"), "data": data}}


def _remove_array_bounds(schema):
    # Nested bounded arrays can exceed Gemini's decoding-state budget. Keep the
    # original Pydantic models for local validation of the returned counts.
    if isinstance(schema, dict):
        if schema.get("type") == "array":
            schema.pop("minItems", None)
            schema.pop("maxItems", None)
        children = schema.values()
    else:
        children = schema
    for child in children:
        if isinstance(child, (dict, list)):
            _remove_array_bounds(child)


def _parse_reply(response):
    try:
        body = response.json()
        candidates = body.get("candidates") or []
        feedback = body.get("promptFeedback") or {}
        if not candidates and not feedback.get("blockReason"):
            raise ValueError("missing candidates")
        candidate = candidates[0] if candidates else {}
        finish = candidate.get("finishReason") or feedback.get("blockReason")
        content = (candidate.get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in content if not part.get("thought"))
        raw_usage = body.get("usageMetadata") or {}
        usage = {name: raw_usage[key] for key, name in (
            ("promptTokenCount", "prompt_tokens"),
            ("candidatesTokenCount", "completion_tokens"),
            ("totalTokenCount", "total_tokens"),
        ) if key in raw_usage}
        if "thoughtsTokenCount" in raw_usage:
            usage["completion_tokens_details"] = {"reasoning_tokens": raw_usage["thoughtsTokenCount"]}
        if "cachedContentTokenCount" in raw_usage:
            usage["prompt_tokens_details"] = {"cached_tokens": raw_usage["cachedContentTokenCount"]}
        # Retain a common finish-reason contract for the existing agent callers.
        normalized = {"STOP": "stop", "MAX_TOKENS": "length", "CONTINUATION": "length"}.get(finish, finish)
        return ModelReply(text, normalized, usage or None)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ModelResponseError("Phản hồi Gemini sai cấu trúc.") from exc


async def generate_json(
    client: httpx.AsyncClient, settings, *, instruction: str, parts: list[dict],
    schema: type[BaseModel], max_tokens: int, thinking_level: Literal["MINIMAL", "LOW", "MEDIUM", "HIGH"],
    timeout: httpx.Timeout | None = None, debug: dict | None = None,
) -> ModelReply:
    response_schema = schema.model_json_schema()
    _remove_array_bounds(response_schema)
    payload = {
        "systemInstruction": {"parts": [{"text": instruction}]},
        "contents": [{"role": "user", "parts": [_to_gemini_part(part) for part in parts]}],
        "generationConfig": {
            "thinkingConfig": {"thinkingLevel": thinking_level},
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
            "responseJsonSchema": response_schema,
        },
    }
    started = time.monotonic()
    attempts = []
    if debug is not None:
        # This canonical snapshot keeps image previews and saved artifacts
        # compatible with the existing UI without recording credentials.
        debug["request"] = {
            "provider": "gemini", "model": settings.assessment_model,
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": parts}],
            "max_tokens": max_tokens, "thinking_level": thinking_level,
            "response_json_schema": response_schema,
        }
        debug["attempts"] = attempts
    with log_step("llm.request", call_id=uuid4().hex[:8], provider="gemini", model=settings.assessment_model,
                  schema=schema.__name__, thinking=thinking_level, max_tokens=max_tokens,
                  images=sum(part.get("type") == "image_url" for part in parts),
                  text_chars=sum(len(part.get("text", "")) for part in parts)) as metrics:
        try:
            for number in range(1, len(UNAVAILABLE_RETRY_DELAYS) + 2):
                attempt = {"attempt": number}
                attempts.append(attempt)
                attempt_started = time.monotonic()
                metrics.update(attempts=number, retries=number - 1)
                event("llm.attempt.start", attempt=number)
                try:
                    options = {"timeout": timeout} if timeout is not None else {}
                    queue_started = time.monotonic()
                    await _reserve_request(settings)
                    attempt["rate_limit_wait_seconds"] = round(time.monotonic() - queue_started, 3)
                    response = await client.post(
                        f"{settings.gemini_base_url.rstrip('/')}/models/{settings.assessment_model}:generateContent",
                        headers={"x-goog-api-key": settings.gemini_api_key}, json=payload, **options,
                    )
                    response.raise_for_status()
                    reply = _parse_reply(response)
                    attempt.update(status="ok", http_status=response.status_code, finish_reason=reply.finish_reason)
                    break
                except httpx.HTTPStatusError as exc:
                    attempt.update(status="error", http_status=exc.response.status_code, detail=model_error_detail(exc.response))
                    delay = _retry_delay(exc.response, UNAVAILABLE_RETRY_DELAYS[number - 1]) if (
                        exc.response.status_code == 503 and number <= len(UNAVAILABLE_RETRY_DELAYS)
                    ) else None
                    event("llm.provider_error", level=logging.WARNING if delay is not None else logging.ERROR,
                          **attempt, will_retry=delay is not None)
                    if delay is None:
                        raise
                except BaseException as exc:
                    attempt.update(status="cancelled" if isinstance(exc, asyncio.CancelledError) else "error", error_type=type(exc).__name__)
                    raise
                finally:
                    attempt["seconds"] = round(time.monotonic() - attempt_started, 3)
                    event("llm.attempt.end", **attempt)
                event("llm.retry.wait", next_attempt=number + 1, seconds=delay, reason="gemini_unavailable")
                await asyncio.sleep(delay)
            usage = reply.usage or {}
            metrics.update(finish_reason=reply.finish_reason, output_chars=len(reply.text),
                           prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                           reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                           cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                           total_tokens=usage.get("total_tokens"))
            if debug is not None:
                debug.update(raw_output=reply.text, finish_reason=reply.finish_reason, usage=reply.usage, max_tokens=max_tokens)
            return reply
        finally:
            if debug is not None:
                debug["latency_seconds"] = round(time.monotonic() - started, 3)


def model_error_detail(response: httpx.Response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return " ".join(message.split())[:500] if isinstance(message, str) else ""
