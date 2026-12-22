"""Bounded, ordered work with cancellation propagated to every active request."""

import asyncio
import time
from app.observability import event, log_step


async def bounded_map(items, operation, concurrency, *, label="batch"):
    items = list(items)
    queued = time.monotonic()
    event("batch.start", batch=label, items=len(items), concurrency=concurrency)
    semaphore = asyncio.Semaphore(concurrency)

    async def run(index, item):
        async with semaphore:
            with log_step("batch.item", batch=label, item=index, queue_seconds=round(time.monotonic() - queued, 3)):
                return await operation(item)

    tasks = [asyncio.create_task(run(index, item)) for index, item in enumerate(items, 1)]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        event("batch.end", batch=label, items=len(items), concurrency=concurrency, seconds=round(time.monotonic() - queued, 3))
