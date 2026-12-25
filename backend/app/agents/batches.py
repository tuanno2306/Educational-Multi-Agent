"""Bounded, ordered work with cancellation propagated to every active request."""

import asyncio
import time
from app.observability import event, log_step
from app.processing_timings import active_timer, record_batch


async def bounded_map(items, operation, concurrency, *, label="batch"):
    items = list(items)
    queued = time.monotonic()
    event("batch.start", batch=label, items=len(items), concurrency=concurrency)
    semaphore = asyncio.Semaphore(concurrency)
    measurements = [None] * len(items)

    async def run(index, item):
        async with semaphore:
            with active_timer() as timer:
                try:
                    with log_step("batch.item", batch=label, item=index, queue_seconds=round(time.monotonic() - queued, 3)):
                        return await operation(item)
                finally:
                    measurements[index - 1] = timer

    tasks = [asyncio.create_task(run(index, item)) for index, item in enumerate(items, 1)]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for offset in range(0, len(items), concurrency):
            batch = measurements[offset:offset + concurrency]
            valid = [timer for timer in batch if timer is not None]
            record_batch(label, max((timer.seconds for timer in valid), default=0.),
                         items=len(batch), capacity=concurrency,
                         error=len(valid) != len(batch) or any(timer.error for timer in valid))
        event("batch.end", batch=label, items=len(items), concurrency=concurrency, seconds=round(time.monotonic() - queued, 3))
