"""Run a sync guard call on a worker thread so the event loop can proceed."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


async def run_blocking(func: Callable[..., T], /, *args: object, **kwargs: object) -> T:
    """``asyncio.to_thread`` around a guard that already detaches in Rust."""
    return await asyncio.to_thread(func, *args, **kwargs)
