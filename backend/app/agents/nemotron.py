"""Structured Nemotron requests shared by assessment and generation."""

import asyncio
import time
import logging
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from uuid import uuid4
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel
from app.ai_usage import record_usage
from app.observability import event, log_step
from app.processing_timings import processing_step


# Retry only the provider's explicit temporary screening outage. Content
# rejections, timeouts and malformed model output must not be replayed here.
SCREENING_RETRY_DELAYS = (2.0, 5.0)
MAX_RETRY_AFTER_SECONDS = 30.0


def temporary_screening_outage(response: httpx.Response) -> bool:
    return response.status_code == 503 and "content safety screening is temporarily unavailable" in model_error_detail(response).lower()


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
    # Do not retry earlier than the provider asks, or wait indefinitely.
    return max(0, seconds) if seconds <= MAX_RETRY_AFTER_SECONDS else None


class ModelResponseError(ValueError):
    """The provider returned an invalid response envelope."""


@dataclass(frozen=True)
class ModelReply:
    text: str
    finish_reason: str | None
    usage: dict | None

    @property
    def truncated(self):
        return self.finish_reason == "length"


async def generate_json(client, settings, **kwargs) -> ModelReply:
    parts = kwargs["parts"]
    started = time.monotonic()
    debug = kwargs.get("debug")
    attempts = []
    recorded_reply = None
    if debug is not None:
        debug["provider"] = "nvidia"
        debug["attempts"] = attempts
    with log_step("llm.request", call_id=uuid4().hex[:8], provider="nvidia", model=settings.assessment_model,
                  schema=kwargs["schema"].__name__, thinking=kwargs["thinking_level"],
                  max_tokens=kwargs["max_tokens"], images=sum(part.get("type") == "image_url" for part in parts),
                  text_chars=sum(len(part.get("text", "")) for part in parts)) as metrics:
        try:
            for attempt in range(1, len(SCREENING_RETRY_DELAYS) + 2):
                entry = {"attempt": attempt}
                attempts.append(entry)
                metrics.update(attempts=attempt, retries=attempt - 1)
                attempt_started = time.monotonic()
                event("llm.attempt.start", attempt=attempt)
                try:
                    with processing_step("llm." + kwargs["schema"].__name__):
                        reply = await _generate_json(client, settings, **kwargs)
                except httpx.HTTPStatusError as exc:
                    response = exc.response
                    response.extensions["llm_attempts"] = attempt
                    entry.update(http_status=response.status_code, status="error", detail=model_error_detail(response),
                                 provider_request_id=response.headers.get("nvcf-reqid") or response.headers.get("x-request-id"))
                    delay = _retry_delay(response, SCREENING_RETRY_DELAYS[attempt - 1]) if (
                        temporary_screening_outage(response) and attempt <= len(SCREENING_RETRY_DELAYS)
                    ) else None
                    event("llm.provider_error", level=logging.WARNING if delay is not None else logging.ERROR,
                          attempt=attempt, http_status=response.status_code, detail=entry["detail"],
                          provider_request_id=entry["provider_request_id"], will_retry=delay is not None)
                    if delay is None:
                        raise
                except BaseException as exc:
                    entry.update(status="cancelled" if isinstance(exc, asyncio.CancelledError) else "error", error_type=type(exc).__name__)
                    raise
                else:
                    recorded_reply = reply
                    entry.update(status="ok", finish_reason=reply.finish_reason)
                    break
                finally:
                    entry["seconds"] = round(time.monotonic() - attempt_started, 3)
                    event("llm.attempt.end", **entry)
                event("llm.retry.wait", next_attempt=attempt + 1, seconds=delay, reason="temporary_screening_outage")
                await asyncio.sleep(delay)
        finally:
            if attempts:
                record_usage(settings.assessment_model, "ok" if recorded_reply is not None else "error",
                             recorded_reply.usage if recorded_reply is not None else None, len(attempts))
            if debug is not None:
                debug["latency_seconds"] = round(time.monotonic() - started, 3)
        usage = reply.usage or {}
        metrics.update(finish_reason=reply.finish_reason, output_chars=len(reply.text),
                       prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                       reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                       cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                       total_tokens=usage.get("total_tokens"))
        return reply


async def _generate_json(
    client: httpx.AsyncClient, settings, *, instruction: str, parts: list[dict],
    schema: type[BaseModel], max_tokens: int, thinking_level: Literal["MINIMAL", "LOW", "MEDIUM", "HIGH"],
    timeout: httpx.Timeout | None = None, debug: dict | None = None,
) -> ModelReply:
    payload = {
        "model": settings.assessment_model,
        "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": parts}],
        "max_tokens": max_tokens,
        "reasoning_effort": "low" if thinking_level == "MINIMAL" else thinking_level.lower(),
        "chat_template_kwargs": {"enable_thinking": True},
        "response_format": {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "strict": True, "schema": schema.model_json_schema(),
        }},
    }
    if debug is not None:
        debug["request"] = payload
    started = time.monotonic()
    try:
        options = {"timeout": timeout} if timeout is not None else {}
        response = await client.post(
            f"{settings.nvidia_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.nvidia_api_key}"}, json=payload, **options,
        )
        response.raise_for_status()
        try:
            body = response.json()
            choice = body["choices"][0]
            reply = ModelReply(choice["message"].get("content") or "", choice.get("finish_reason"), body.get("usage"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ModelResponseError("Phản hồi Nemotron sai cấu trúc.") from exc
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
