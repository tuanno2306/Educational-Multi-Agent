"""Timings and correlation IDs; never log prompts, PDF contents or credentials."""

import asyncio
import functools
import inspect
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4


logger = logging.getLogger("eduagent")
_context = ContextVar("log_context", default={})


class ContextFilter(logging.Filter):
    def filter(self, record):
        record.context = " ".join(f"{key}={value}" for key, value in _context.get().items())
        return True


def configure_logging(level="INFO"):
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.addFilter(ContextFilter())
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(context)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
    logger.setLevel(str(level).upper())
    logger.propagate = False


@contextmanager
def bind_log_context(**fields):
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def event(name, *, level=logging.INFO, **fields):
    values = " ".join(f"{key}={json.dumps(value, ensure_ascii=False, default=str, separators=(',', ':'))}"
                      for key, value in fields.items())
    logger.log(level, "%s %s", name, values)


@contextmanager
def log_step(name, **fields):
    started = time.monotonic()
    result = {}
    status = "ok"
    event(f"{name}.start", **fields)
    try:
        yield result
    except BaseException as exc:
        status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
        result["error_type"] = type(exc).__name__
        if getattr(exc, "response", None) is not None:
            result["http_status"] = exc.response.status_code
        raise
    finally:
        status = result.pop("status", status)
        event(f"{name}.end", level=logging.INFO if status == "ok" else logging.WARNING,
              **{**fields, **result, "status": status, "seconds": round(time.monotonic() - started, 3)})


def timed(name):
    """Instrument whole operations, including errors and cancellation."""
    def decorate(function):
        if inspect.iscoroutinefunction(function):
            @functools.wraps(function)
            async def asynchronous(*args, **kwargs):
                with log_step(name):
                    return await function(*args, **kwargs)
            return asynchronous
        @functools.wraps(function)
        def synchronous(*args, **kwargs):
            with log_step(name):
                return function(*args, **kwargs)
        return synchronous
    return decorate


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.monotonic()
        status = 500
        request_id = uuid4().hex[:12]
        method, path = scope["method"], scope["path"]
        verbose = method not in ("GET", "HEAD")

        async def tracked_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), (b"x-request-id", request_id.encode())]}
            await send(message)

        with bind_log_context(request_id=request_id):
            if verbose:
                event("http.start", method=method, path=path)
            try:
                await self.app(scope, receive, tracked_send)
            except asyncio.CancelledError:
                status = 499
                raise
            finally:
                elapsed = round(time.monotonic() - started, 3)
                event("http.end", level=logging.INFO if verbose or status >= 400 or elapsed >= 1 else logging.DEBUG,
                      method=method, path=path, http_status=status, seconds=elapsed)
