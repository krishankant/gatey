"""Turning HTTP failures into ProviderErrors: the same rules for every provider."""

from __future__ import annotations

import contextlib
from typing import Iterator

import httpx

from gatey.errors import ProviderError, ProviderTimeout, ProviderUnavailable


def retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None  # an HTTP date: we don't parse it and fall back to our own backoff


def status_error(status: int, message: str, after: float | None = None) -> ProviderError:
    """429, 529 (overloaded) and every 5xx are worth retrying; other 4xx are the request's fault."""
    retryable = status in (408, 409, 429) or status >= 500
    return ProviderError(status, message, retryable=retryable, retry_after=after)


@contextlib.contextmanager
def transport_errors(provider: str, url: str, hint: str = "") -> Iterator[None]:
    try:
        yield
    except httpx.TimeoutException as e:
        raise ProviderTimeout(f"{provider} did not answer in time ({type(e).__name__})") from e
    except httpx.TransportError as e:  # connection refused, DNS failure, reset
        raise ProviderUnavailable(f"{provider} is not reachable at {url}{hint}") from e
