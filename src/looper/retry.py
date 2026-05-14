"""Retry logic with exponential backoff for rate-limited API calls."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import TypeVar

from rich.console import Console

console = Console()

T = TypeVar("T")

RETRYABLE_STATUS_CODES = {429, 529, 502, 503}
MAX_RETRIES = 5
BASE_DELAY = 2.0
MAX_DELAY = 60.0


def _is_retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status in RETRYABLE_STATUS_CODES:
        return True
    exc_str = str(exc).lower()
    return "rate" in exc_str and "limit" in exc_str


def _get_retry_after(exc: Exception) -> float | None:
    """Extract retry-after hint from exception headers if available."""
    response = getattr(exc, "response", None)
    if response is not None:
        headers = getattr(response, "headers", {})
        val = headers.get("retry-after")
        if val:
            try:
                return float(val)
            except ValueError:
                pass
    return None


def retry_sync(fn: Callable[..., T], *args, **kwargs) -> T:
    """Call fn with retries on rate limit errors."""
    for attempt in range(MAX_RETRIES + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if not _is_retryable(exc) or attempt == MAX_RETRIES:
                raise
            delay = _get_retry_after(exc) or min(BASE_DELAY * (2**attempt), MAX_DELAY)
            console.print(
                f"  [yellow]Rate limited, retrying in {delay:.0f}s "
                f"(attempt {attempt + 1}/{MAX_RETRIES})...[/]"
            )
            time.sleep(delay)
    raise RuntimeError("unreachable")


async def retry_async_generator(create_gen, handler):
    """Run an async generator with retries on rate limit errors.

    create_gen: callable that returns the async generator (so we can recreate on retry)
    handler: async callable(message) -- return True to stop consuming the generator.
    """
    for attempt in range(MAX_RETRIES + 1):
        try:
            async for message in create_gen():
                stop = await handler(message)
                if stop:
                    return
            return
        except Exception as exc:
            if not _is_retryable(exc) or attempt == MAX_RETRIES:
                raise
            delay = _get_retry_after(exc) or min(BASE_DELAY * (2**attempt), MAX_DELAY)
            console.print(
                f"  [yellow]Rate limited, retrying in {delay:.0f}s "
                f"(attempt {attempt + 1}/{MAX_RETRIES})...[/]"
            )
            await asyncio.sleep(delay)
