"""One small thread pool for Pillow renders, so image work never freezes the event loop.

Scorecards, points tables, career cards and live-match cards are built with Pillow.
Called straight from a coroutine, a render blocks the whole bot for its full length:
no heartbeats, no other commands, and interactions waiting on a response can expire.
`await run_render(fn, *args)` runs the render on a worker thread instead.

Pillow's text drawing holds the GIL, so two renders do not draw text in parallel, but
the event loop still gets a turn every switch interval instead of waiting for the
whole render; resizes and filters release the GIL and do run in parallel.

The pool has two workers (CRICVERSE_RENDER_WORKERS overrides it). Each render holds
full-size RGBA canvases, so the cap is also a cap on peak render memory: a burst of
renders queues instead of all allocating at once. Blocking I/O such as Mongo calls
belongs in asyncio.to_thread, not here, so it never waits behind a render.
"""
import asyncio
import contextvars
import functools
import os
from concurrent.futures import ThreadPoolExecutor

_DEFAULT_WORKERS = 2


def _workers_from_env() -> int:
    try:
        n = int(os.environ.get("CRICVERSE_RENDER_WORKERS", _DEFAULT_WORKERS))
    except ValueError:
        return _DEFAULT_WORKERS
    return n if n >= 1 else _DEFAULT_WORKERS


RENDER_WORKERS = _workers_from_env()
_pool = ThreadPoolExecutor(max_workers=RENDER_WORKERS, thread_name_prefix="render")


async def run_render(fn, /, *args, **kwargs):
    """Run fn(*args, **kwargs) on the render pool and return its result.

    Like asyncio.to_thread, the caller's contextvars are copied into the job, and an
    exception raised by fn is raised here unchanged.
    """
    loop = asyncio.get_running_loop()
    job = functools.partial(contextvars.copy_context().run, fn, *args, **kwargs)
    return await loop.run_in_executor(_pool, job)
