"""Streaming: provider chunks out as OpenAI-style server-sent events (SSE).

Once the first event is sent, the HTTP status (200) is already on the wire and
can't be changed. So an error after that point is sent as one last `error`
event, and the stream ends without the `[DONE]` marker a client waits for.
"""

from __future__ import annotations

import json
from typing import AsyncIterator, Callable

from gatey.errors import ProviderError
from gatey.types import StreamChunk, Usage, usage_dict


async def primed(chunks: AsyncIterator[StreamChunk]) -> AsyncIterator[StreamChunk]:
    """Wait for the first chunk now, so an error before it can still become a normal HTTP error.

    Returns an iterator that yields that first chunk and then the rest.
    """
    try:
        first = await chunks.__anext__()
    except StopAsyncIteration:
        first = None
    except BaseException:
        await chunks.aclose()
        raise

    async def rest() -> AsyncIterator[StreamChunk]:
        try:
            if first is not None:
                yield first
            async for chunk in chunks:
                yield chunk
        finally:
            await chunks.aclose()

    return rest()


def _event(payload: dict) -> bytes:
    return f"data: {json.dumps(payload)}\n\n".encode()


async def sse_events(
    chunks: AsyncIterator[StreamChunk],
    *,
    alias: str,
    response_id: str,
    created: int,
    include_usage: bool = False,
    on_done: Callable[[Usage | None, str], None] | None = None,
) -> AsyncIterator[bytes]:
    """`on_done(usage, text)` is called exactly once at the end: with the real usage if the stream
    finished, or with None and the text actually sent if it was cut or the client left."""
    base = {"id": response_id, "object": "chat.completion.chunk", "created": created, "model": alias}
    first = True
    usage = None
    finished = False
    sent: list[str] = []
    try:
        async for chunk in chunks:
            sent.append(chunk.delta)
            delta: dict = {"content": chunk.delta}
            if first:
                delta["role"] = "assistant"
                first = False
            yield _event({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": chunk.finish_reason}]})
            usage = chunk.usage or usage
        if include_usage and usage is not None:
            yield _event({**base, "choices": [], "usage": usage_dict(usage)})
        finished = True
        yield b"data: [DONE]\n\n"
    except ProviderError as e:
        yield _event({"error": {"message": e.message, "type": "api_error", "code": str(e.status)}})
    finally:
        try:
            await chunks.aclose()  # the client left, or we are done: stop reading (and paying for) the upstream
        finally:
            if on_done is not None:
                on_done(usage if finished else None, "".join(sent))
