"""Online Gemini Embedding 2, shared by indexing and retrieval."""

import logging
import threading
import time
from collections import defaultdict, deque

import httpx
import numpy as np

from app.config import get_settings
from app.observability import event, log_step
from app.processing_timings import processing_step, exclude_time, exclude_duration


_rate_lock = threading.Lock()
_reservations = defaultdict(deque)


def _reserve(settings, items):
    limit = settings.embedding_items_per_minute
    if not limit:
        return
    base_url, api_key, _ = _provider(settings)
    key = (base_url, settings.embedding_model, api_key)
    while True:
        with _rate_lock:
            now = time.monotonic()
            window = _reservations[key]
            while window and now - window[0][0] >= 61:
                window.popleft()
            if sum(count for _, count in window) + items <= limit:
                window.append((now, items))
                return
            delay = max(.1, 61 - (now - window[0][0]))
        event("embedding.rate_limit.wait", items=items, limit_per_minute=limit, seconds=round(delay, 3))
        with exclude_time():
            time.sleep(min(delay, 60))


def _provider(settings):
    provider = getattr(settings, "embedding_provider", None) or getattr(settings, "llm_provider", "gemini")
    if provider == "openrouter":
        return settings.openrouter_base_url, settings.openrouter_api_key, "openrouter"
    if provider == "nvidia":
        return settings.nvidia_base_url, settings.nvidia_api_key, "nvidia"
    return settings.gemini_base_url, settings.gemini_api_key, "gemini"


def embedding_health(settings):
    base_url, api_key, provider = _provider(settings)
    configured = bool(api_key and not api_key.startswith(("your-", "nvapi-your-")))
    return {"ok": configured, "provider": provider, "model": settings.embedding_model,
            "dimensions": settings.embedding_dimensions, "base_url": base_url,
            "message": "Embedding đã cấu hình" if configured else "Thiếu API key cho embedding"}


def _error_detail(response):
    try:
        body = response.json()
        message = body.get("detail") or body["error"]["message"]
        return " ".join(message.split())[:500] if isinstance(message, str) else ""
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def _retry_delay(response, attempt):
    if response.status_code not in (429, 503) or attempt >= 3:
        return None
    value = response.headers.get("retry-after")
    try:
        details = response.json().get("error", {}).get("details", [])
        for detail in details:
            if detail.get("@type", "").endswith("QuotaFailure"):
                if any(str(row.get("quotaValue")) == "0" for row in detail.get("violations", [])):
                    return None
            if not value and detail.get("@type", "").endswith("RetryInfo"):
                value = detail.get("retryDelay")
    except (ValueError, TypeError, AttributeError):
        pass
    if value is None:
        return (2.0, 5.0)[attempt - 1] if response.status_code == 503 else None
    try:
        delay = float(value.removesuffix("s"))
    except (ValueError, AttributeError):
        return None
    return min(60, max(1, delay + 1)) if np.isfinite(delay) and delay <= 60 else None


def embed_texts(texts: list[str], input_type: str) -> list[list[float]]:
    if not texts:
        return []
    if input_type not in ("query", "passage"):
        raise ValueError("input_type phải là query hoặc passage")
    if any(not isinstance(text, str) or not text.strip() or text.startswith("data:image/") for text in texts):
        raise ValueError("RAG chỉ nhận văn bản; không gửi ảnh/base64 để tạo embedding")
    settings = get_settings()
    base_url, api_key, provider = _provider(settings)
    if not api_key:
        raise RuntimeError("Chưa cấu hình API key để tạo embedding")
    base_url = base_url.rstrip("/")
    nvidia = provider == "nvidia"
    compatible = provider in ("nvidia", "openrouter")
    url = f"{base_url}/embeddings" if compatible else f"{base_url}/models/{settings.embedding_model}:batchEmbedContents"
    headers = {"Authorization": f"Bearer {api_key}"} if compatible else {"x-goog-api-key": api_key}
    prefix = "task: search result | query: " if input_type == "query" else "title: none | text: "
    with log_step("embedding.request", provider=provider, model=settings.embedding_model,
                  items=len(texts), input_type=input_type, dimensions=settings.embedding_dimensions):
        vectors = []
        with httpx.Client(timeout=settings.embedding_timeout_seconds) as client:
            batch_size = min(settings.embedding_batch_size, settings.embedding_items_per_minute or settings.embedding_batch_size)
            for offset in range(0, len(texts), batch_size):
                batch = texts[offset:offset + batch_size]
                with processing_step("embedding." + input_type, items=len(batch), capacity=batch_size, unit="nodes"):
                    if nvidia:
                        payload = {"model": settings.embedding_model, "input": batch, "input_type": input_type,
                                   "encoding_format": "float", "dimensions": settings.embedding_dimensions}
                    elif provider == "openrouter":
                        # Qwen embedding instructions apply to queries only.
                        inputs = [f"Instruct: Retrieve passages relevant to the query.\nQuery: {text}"
                                  for text in batch] if input_type == "query" else batch
                        payload = {"model": settings.embedding_model, "input": inputs,
                                   "encoding_format": "float"}
                    else:
                        payload = {"requests": [{"model": f"models/{settings.embedding_model}",
                            "content": {"parts": [{"text": prefix + text}]},
                            "outputDimensionality": settings.embedding_dimensions} for text in batch]}
                    started = time.monotonic()
                    for attempt in range(1, 4):
                        _reserve(settings, len(batch))
                        http_started = time.monotonic()
                        response = client.post(url, headers=headers, json=payload)
                        if response.is_error:
                            exclude_duration(time.monotonic() - http_started)
                            delay = _retry_delay(response, attempt)
                            event("embedding.provider_error", level=logging.WARNING if delay is not None else logging.ERROR,
                                  http_status=response.status_code, attempt=attempt, detail=_error_detail(response),
                                  retry_seconds=delay)
                            if delay is not None:
                                with exclude_time():
                                    time.sleep(delay)
                                continue
                        response.raise_for_status()
                        break
                    try:
                        data = response.json()
                        if compatible:
                            rows = sorted(data["data"], key=lambda row: row["index"])
                            if [row["index"] for row in rows] != list(range(len(batch))):
                                raise ValueError("Chỉ số vector không khớp đầu vào")
                            values = [row["embedding"] for row in rows]
                        else:
                            values = [row["values"] for row in data["embeddings"]]
                        array = np.asarray(values, dtype=np.float32)
                    except (ValueError, KeyError, TypeError) as exc:
                        raise RuntimeError("Dịch vụ trả phản hồi embedding sai cấu trúc") from exc
                    if array.shape != (len(batch), settings.embedding_dimensions) or not np.all(np.isfinite(array)):
                        raise RuntimeError("Dịch vụ trả sai số lượng/kích thước vector embedding")
                    norms = np.linalg.norm(array, axis=1, keepdims=True)
                    if np.any(norms == 0):
                        raise RuntimeError("Dịch vụ trả vector embedding rỗng")
                    vectors.extend((array / norms).tolist())
                    event("embedding.batch", provider=provider, first_item=offset + 1, items=len(batch), attempts=attempt,
                          http_status=response.status_code, seconds=round(time.monotonic() - started, 3),
                          tokens=(data.get("usageMetadata") or {}).get("totalTokenCount"))
        return vectors
