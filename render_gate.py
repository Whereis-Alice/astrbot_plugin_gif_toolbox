"""Serialised, deadline-aware offload for the memory-heavy render work.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

``asyncio.to_thread`` was the wrong tool for the pure-Pillow paths, for two
independent reasons:

* It uses the shared default executor with *32* workers, so a busy group could
  start dozens of full-resolution GIF encodes at once. Each one is hundreds of
  megabytes of RGBA and none of them are on a diet, which is how a 2 GB VPS
  ends up swapping instead of answering.
* A thread cannot be cancelled. When the caller's ``asyncio.wait_for`` fires,
  the user is told it timed out while the encoder keeps running -- and an
  impatient retry stacks a second copy on top of the first.

This module fixes both: a dedicated pool sized by config, an asyncio semaphore
in front of it, and a :class:`~.media_ops.Deadline` published through a
``ContextVar`` so the worker aborts itself at roughly the same moment the caller
gives up. ffmpeg work already has its own gate in :mod:`ffmpeg_ops`; this one is
for everything that allocates inside the bot process.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .media_ops import DEADLINE, Deadline

#: One at a time by default. Small hosts are the common case, and a queued
#: request that finishes is strictly better than two that get OOM-killed.
DEFAULT_MAX_CONCURRENCY = 1

DEFAULT_TIMEOUT_SECONDS = 60.0

#: The worker deadline is kept slightly *inside* the caller timeout so the
#: friendly "too big" message wins the race against a bare TimeoutError.
_DEADLINE_RATIO = 0.92
_DEADLINE_MARGIN_SECONDS = 2.0

_LOCK = threading.Lock()
_MAX_CONCURRENCY = DEFAULT_MAX_CONCURRENCY
_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS
_POOL: ThreadPoolExecutor | None = None
_GATE: asyncio.Semaphore | None = None
_GATE_LOOP: asyncio.AbstractEventLoop | None = None


def configure(
    *,
    max_concurrency: int | None = None,
    timeout_seconds: float | None = None,
) -> None:
    """Apply runtime settings. Cheap and idempotent, safe to call per command."""

    global _MAX_CONCURRENCY, _TIMEOUT_SECONDS, _POOL, _GATE, _GATE_LOOP
    retired: ThreadPoolExecutor | None = None
    with _LOCK:
        if timeout_seconds is not None:
            _TIMEOUT_SECONDS = max(5.0, min(1800.0, float(timeout_seconds)))
        if max_concurrency is not None:
            wanted = max(1, min(8, int(max_concurrency)))
            if wanted != _MAX_CONCURRENCY:
                _MAX_CONCURRENCY = wanted
                # In-flight renders keep the old pool alive until they finish,
                # so swapping the reference never strands a running job.
                retired, _POOL = _POOL, None
                _GATE, _GATE_LOOP = None, None
    if retired is not None:
        retired.shutdown(wait=False)


def state() -> dict[str, Any]:
    """Return the current gate state for diagnostics and the WebUI."""

    with _LOCK:
        return {
            "max_concurrency": _MAX_CONCURRENCY,
            "timeout_seconds": _TIMEOUT_SECONDS,
            "worker_deadline_seconds": round(_worker_seconds(_TIMEOUT_SECONDS), 1),
            "started": _POOL is not None,
        }


def shutdown() -> None:
    """Release the pool on plugin teardown."""

    global _POOL, _GATE, _GATE_LOOP
    with _LOCK:
        retired, _POOL = _POOL, None
        _GATE, _GATE_LOOP = None, None
    if retired is not None:
        retired.shutdown(wait=False)


def _worker_seconds(limit: float) -> float:
    return max(1.0, min(limit * _DEADLINE_RATIO, max(1.0, limit - _DEADLINE_MARGIN_SECONDS)))


def deadline_seconds(timeout_seconds: float | None = None) -> float:
    """Seconds a worker may spend before it should abort on its own."""

    with _LOCK:
        limit = _TIMEOUT_SECONDS if timeout_seconds is None else float(timeout_seconds)
    return _worker_seconds(max(1.0, limit))


def _pool() -> ThreadPoolExecutor:
    global _POOL
    with _LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(
                max_workers=_MAX_CONCURRENCY,
                thread_name_prefix="gif-toolbox-render",
            )
        return _POOL


def _gate() -> asyncio.Semaphore:
    """One semaphore per event loop; AstrBot reloads can hand us a fresh loop."""

    global _GATE, _GATE_LOOP
    loop = asyncio.get_running_loop()
    with _LOCK:
        if _GATE is None or _GATE_LOOP is not loop:
            _GATE = asyncio.Semaphore(_MAX_CONCURRENCY)
            _GATE_LOOP = loop
        return _GATE


async def run_render(
    func: Callable[..., Any],
    /,
    *args: Any,
    label: str = "处理",
    timeout_seconds: float | None = None,
    **kwargs: Any,
) -> Any:
    """Run one heavy render on the dedicated pool, respecting the queue and clock.

    The deadline clock starts when the call is *queued*, not when it starts
    running: if a request sat behind others until the user already saw a timeout,
    there is nothing worth spending memory on.

    Never call this from inside another ``run_render`` body -- with the default
    single slot that would deadlock. Chain the steps in the async caller instead.
    """

    deadline = Deadline(deadline_seconds(timeout_seconds), label)
    context = contextvars.copy_context()
    context.run(DEADLINE.set, deadline)
    loop = asyncio.get_running_loop()
    async with _gate():
        deadline.check()
        # ``run_in_executor`` does not propagate contextvars the way
        # ``asyncio.to_thread`` does, so the context is carried by hand.
        return await loop.run_in_executor(
            _pool(), lambda: context.run(func, *args, **kwargs)
        )
