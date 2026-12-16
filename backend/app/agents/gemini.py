"""Gemini REST transport for the assessment and exercise agents."""

from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel

from app.config import Settings


ThinkingLevel = Literal["MINIMAL", "LOW", "MEDIUM", "HIGH"]
USAGE_FIELDS = {
    "promptTokenCount": "prompt_tokens",
    "candidatesTokenCount": "completion_tokens",
    "thoughtsTokenCount": "reasoning_tokens",
    "cachedContentTokenCount": "cached_tokens",
    "totalTokenCount": "total_tokens",
}


class GeminiResponseError(ValueError):
    """Gemini returned an unreadable response envelope."""


@dataclass(frozen=True)
class GeminiReply:
    text: str
    finish_reason: str | None
    usage: dict[str, int] | None

    @property
    def truncated(self) -> bool:
        return self.finish_reason in ("MAX_TOKENS", "CONTINUATION")


def _to_gemini_part(part: dict) -> dict:
    if part["type"] == "text":
        return {"text": part["text"]}
    header, _, data = part["image_url"]["url"].partition(",")
    if not header.startswith("data:image/") or not header.endswith(";base64") or not data:
        raise ValueError("Ảnh gửi Gemini cần dữ liệu base64.")
    return {"inlineData": {"mimeType": header.removeprefix("data:").removesuffix(";base64"), "data": data}}


def _remove_array_bounds(schema: dict | list) -> None:
    # Bounds on arrays of nested objects can exhaust Gemini's decoding state budget.
    # The original Pydantic models still enforce the bounds on returned data.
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


async def generate_json(
    client: httpx.AsyncClient, settings: Settings, *, instruction: str, parts: list[dict],
    schema: type[BaseModel], max_tokens: int, thinking_level: ThinkingLevel,
    timeout: httpx.Timeout | None = None, debug: dict | None = None,
) -> GeminiReply:
    response_schema = schema.model_json_schema()
    _remove_array_bounds(response_schema)
    body = {
        "systemInstruction": {"parts": [{"text": instruction}]},
        "contents": [{"role": "user", "parts": [_to_gemini_part(part) for part in parts]}],
        "generationConfig": {
            "thinkingConfig": {"thinkingLevel": thinking_level},
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
            "responseJsonSchema": response_schema,
        },
    }
    if debug is not None:
        # Keep the input snapshot readable by the assessment UI and artifact writer.
        debug["request"] = {
            "provider": "gemini", "model": settings.gemini_model,
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": parts}],
            "max_tokens": max_tokens, "thinking_level": thinking_level, "response_json_schema": response_schema,
        }
    options = {"timeout": timeout} if timeout is not None else {}
    response = await client.post(
        f"{settings.gemini_base_url.rstrip('/')}/models/{settings.gemini_model}:generateContent",
        headers={"x-goog-api-key": settings.gemini_api_key}, json=body, **options,
    )
    response.raise_for_status()
    try:
        data = response.json()
        candidates = data.get("candidates") or []
        candidate = candidates[0] if candidates else {}
        finish_reason = candidate.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason")
        content = (candidate.get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in content if not part.get("thought"))
        usage = data.get("usageMetadata") or {}
        return GeminiReply(text, finish_reason, {name: usage[key] for key, name in USAGE_FIELDS.items() if key in usage} or None)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise GeminiResponseError("Phản hồi Gemini sai cấu trúc.") from exc


def gemini_error_detail(response: httpx.Response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return " ".join(message.split())[:500] if isinstance(message, str) else ""
