"""Async consumption of the same bounded, thread-owned HTTP shot pool.

Blocking HTTP, parsing and file acquisition remain on the existing workers.
The event loop awaits one controller instead of sharing sessions or adding a
second implementation of shots, queues or savers.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import copy_context

from .shots import shot_pool


def _next_event(iterator):
    try:
        return False, next(iterator)
    except StopIteration:
        return True, None


@asynccontextmanager
async def async_shot_pool(**options):
    """Yield an async job stream; cancellation joins in-flight HTTP owners."""
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fh-async-controller")
    manager = shot_pool(**options)
    closed = False

    def submit(function, *args):
        return loop.run_in_executor(executor, copy_context().run, function, *args)

    entering = submit(manager.__enter__)
    entered = False
    cancellation = None

    async def finish(future):
        nonlocal cancellation
        while True:
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError as error:
                if future.cancelled():
                    raise
                cancellation = error

    try:
        run = await asyncio.shield(entering)
        entered = True

        async def stream(jobs):
            if closed:
                raise RuntimeError("The HTTP shot pool is closed")
            iterator = await asyncio.shield(submit(run, jobs))
            try:
                while True:
                    done, event = await asyncio.shield(submit(_next_event, iterator))
                    if done:
                        break
                    yield event
            finally:
                if not closed:
                    await asyncio.shield(submit(iterator.close))

        yield stream
    finally:
        try:
            # A cancellation while opening still waits for the pool before closing it.
            if not entered:
                await finish(entering)
                entered = True
            if entered:
                await finish(submit(manager.__exit__, None, None, None))
        finally:
            closed = True
            await finish(loop.run_in_executor(None, executor.shutdown, True))
        if cancellation is not None:
            raise cancellation
