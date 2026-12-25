"""One representative processing batch per step, excluding provider/queue waits."""

import functools
import inspect
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from app.observability import event


_collector = ContextVar("processing_timings", default=None)
_active = ContextVar("processing_timers", default=())


class TimingCollector:
    def __init__(self):
        self._steps = {}
        self._lock = threading.Lock()

    def record(self, name, seconds, *, items=1, capacity=1, unit="requests", error=False):
        if items < 1:
            return
        row = {"step": name, "seconds": None if error else round(max(0., seconds), 4),
               "batch_items": items, "batch_capacity": capacity, "unit": unit,
               "full_batch": items >= capacity, "status": "error" if error else "ok"}
        with self._lock:
            old = self._steps.get(name)
            if old is None or (not old["full_batch"] and row["full_batch"]):
                self._steps[name] = row

    def report(self):
        with self._lock:
            return {"policy": "first_full_batch", "parallel_duration": "max_item_processing_seconds",
                    "excludes": ["quota_wait", "retry_backoff", "semaphore_queue", "failed_attempts"],
                    "steps": [dict(row) for row in self._steps.values()]}


@contextmanager
def collect_timings(workflow, *, reuse=False):
    if reuse and _collector.get() is not None:
        yield _collector.get()
        return
    collector = TimingCollector()
    token = _collector.set(collector)
    timers = _active.set(())
    try:
        yield collector
    finally:
        _active.reset(timers)
        _collector.reset(token)
        event("processing.timings", workflow=workflow, **collector.report())


def record_batch(name, seconds, **fields):
    collector = _collector.get()
    if collector is not None:
        collector.record(name, seconds, **fields)


def current_report():
    collector = _collector.get()
    return collector.report() if collector is not None else None


class ActiveTimer:
    def __init__(self):
        self.excluded = 0.
        self.seconds = 0.
        self.error = False


def mark_processing_error():
    for timer in _active.get():
        timer.error = True


@contextmanager
def active_timer():
    timer = ActiveTimer()
    started = time.monotonic()
    token = _active.set((*_active.get(), timer))
    try:
        yield timer
    except BaseException:
        mark_processing_error()
        raise
    finally:
        timer.seconds = max(0., time.monotonic() - started - timer.excluded)
        _active.reset(token)


def exclude_duration(seconds):
    for timer in _active.get():
        timer.excluded += max(0., seconds)


@contextmanager
def exclude_time():
    started = time.monotonic()
    try:
        yield
    finally:
        exclude_duration(time.monotonic() - started)


@contextmanager
def processing_step(name, *, items=1, capacity=1, unit="requests"):
    timer = None
    try:
        with active_timer() as timer:
            yield timer
    finally:
        if timer is not None:
            record_batch(name, timer.seconds, items=items, capacity=capacity, unit=unit, error=timer.error)


def profile_step(name, *, unit="requests"):
    def decorate(function):
        if inspect.iscoroutinefunction(function):
            @functools.wraps(function)
            async def asynchronous(*args, **kwargs):
                with processing_step(name, unit=unit):
                    return await function(*args, **kwargs)
            return asynchronous
        @functools.wraps(function)
        def synchronous(*args, **kwargs):
            with processing_step(name, unit=unit):
                return function(*args, **kwargs)
        return synchronous
    return decorate
