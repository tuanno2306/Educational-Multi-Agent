"""OpenRouter JSON transport for the configured Qwen model."""

import json
import time
from pydantic import ValidationError

from app.agents.gemini import ModelReply, ModelResponseError
from app.ai_usage import record_usage
from app.observability import log_step
from app.processing_timings import processing_step


async def generate_json(client, settings, *, instruction, parts, schema, max_tokens,
                        thinking_level, timeout=None, debug=None):
    started = time.monotonic()
    attempts = []
    correction = ""
    for number in (1, 2):
        log = {}
        try:
            reply = await _generate_json(
                client, settings, instruction=instruction + correction, parts=parts,
                schema=schema, max_tokens=max_tokens, thinking_level=thinking_level,
                timeout=timeout, debug=log,
            )
            if not reply.text.strip() and reply.finish_reason == "error":
                raise ModelResponseError("OpenRouter kết thúc lỗi và trả nội dung rỗng.")
            if schema.__name__ in ("WorksheetOutput", "AnswerKeyWorksheetOutput", "ReaderOutput", "AnswerKeyReaderOutput"):
                try:
                    parsed = json.loads(reply.text)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and isinstance(parsed.get("readback"), list):
                    removed = False
                    for row in parsed["readback"]:
                        if isinstance(row, dict):
                            for field in ("diagram_description", "references", "source_pages"):
                                if field in row:
                                    row.pop(field)
                                    removed = True
                    if removed:
                        log["provider_raw_output"] = reply.text
                        reply = ModelReply(json.dumps(parsed, ensure_ascii=False), reply.finish_reason, reply.usage)
                        log["raw_output"] = reply.text
            # Keep truncated/refused responses for the caller's existing checks.
            if reply.finish_reason in (None, "stop", "error"):
                schema.model_validate_json(reply.text)
            return reply
        except (ValidationError, ModelResponseError) as exc:
            log["validation_error"] = type(exc).__name__
            if number == 2:
                raise ModelResponseError("OpenRouter chưa trả được JSON đúng schema sau 2 lần thử.") from exc
            issues = (
                [{"field": list(e["loc"]), "type": e["type"]} for e in exc.errors()[:12]]
                if isinstance(exc, ValidationError) else [{"type": "empty_or_invalid_response"}]
            )
            correction = (
                "\nLần trước trả sai cấu trúc. Tạo lại toàn bộ JSON theo schema, đủ mọi trường "
                "và đúng số phần tử. Trường có type=array phải là danh sách kể cả khi chỉ có "
                "một phần tử. Không tự thay đổi nội dung bài làm để sửa cấu trúc. Các lỗi: "
                + json.dumps(issues, ensure_ascii=False)
            )
        finally:
            attempts.extend([{**entry, "attempt": number} for entry in log.get("attempts", [])])
            if debug is not None:
                debug.update(log, attempts=attempts,
                             latency_seconds=round(time.monotonic() - started, 3))


async def _generate_json(client, settings, *, instruction, parts, schema, max_tokens,
                        thinking_level, timeout=None, debug=None):
    # Qwen's endpoint accepts JSON mode. Pydantic validates the complete schema
    # in each caller, as it does for the other providers.
    payload = {
        "model": settings.assessment_model,
        "messages": [
            {"role": "system", "content": instruction + "\nTrả JSON theo schema:\n"
             + json.dumps(schema.model_json_schema(), ensure_ascii=False)},
            {"role": "user", "content": parts},
        ],
        "max_tokens": max_tokens,
        "reasoning": {"effort": thinking_level.lower()},
        "response_format": {"type": "json_object"},
        "provider": {"require_parameters": True},
    }
    started = time.monotonic()
    attempt = {"attempt": 1}
    reply = None
    if debug is not None:
        debug.update(provider="openrouter", request=payload, attempts=[attempt],
                     thinking_level=thinking_level)
    try:
        with log_step("llm.request", provider="openrouter", model=settings.assessment_model,
                      schema=schema.__name__, thinking=thinking_level, max_tokens=max_tokens):
            with processing_step("llm." + schema.__name__):
                options = {"timeout": timeout} if timeout is not None else {}
                response = await client.post(
                    settings.openrouter_base_url.rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + settings.openrouter_api_key},
                    json=payload, **options,
                )
                attempt["http_status"] = response.status_code
                response.raise_for_status()
                try:
                    body = response.json()
                    if body.get("error"):
                        raise ModelResponseError(str(body["error"].get("message", "OpenRouter error")))
                    choice = body["choices"][0]
                    reply = ModelReply(choice["message"].get("content") or "",
                                       choice.get("finish_reason"), body.get("usage"))
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    raise ModelResponseError("OpenRouter trả phản hồi sai cấu trúc") from exc
                attempt.update(status="ok", finish_reason=reply.finish_reason)
                if debug is not None:
                    debug.update(raw_output=reply.text, finish_reason=reply.finish_reason,
                                 usage=reply.usage, max_tokens=max_tokens)
                return reply
    except BaseException as exc:
        attempt.update(status="error", error_type=type(exc).__name__)
        raise
    finally:
        record_usage(settings.assessment_model, "ok" if reply else "error",
                     reply.usage if reply else None, 1)
        attempt["seconds"] = round(time.monotonic() - started, 3)
        if debug is not None:
            debug["latency_seconds"] = attempt["seconds"]
