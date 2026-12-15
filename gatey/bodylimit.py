"""Refuse request bodies over a size cap before anything parses them."""

from __future__ import annotations

import json

from gatey.errors import GatewayHTTPError
from gatey.telemetry import current


class BodyLimitMiddleware:
    """Pure ASGI. Checks Content-Length, and also counts the bytes of a chunked body as they arrive."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None and length.isdigit() and int(length) > self.max_bytes:
            return await self.refuse(send)
        # Read the body up to the cap, then hand the app the buffered copy.
        chunks, total, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return await self.app(scope, _replay([message]), send)
            chunks.append(message.get("body", b""))
            total += len(chunks[-1])
            if total > self.max_bytes:
                return await self.refuse(send)
            more = message.get("more_body", False)
        await self.app(scope, _replay([{"type": "http.request", "body": b"".join(chunks), "more_body": False}], receive), send)

    async def refuse(self, send) -> None:
        current().error_code = "request_too_large"
        err = GatewayHTTPError(413, f"request body is larger than the {self.max_bytes}-byte limit", "invalid_request_error", "request_too_large")
        body = json.dumps(err.body(), separators=(",", ":")).encode()  # the same JSON every other gatey error has
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def _replay(messages, then=None):
    queue = list(messages)

    async def receive():
        if queue:
            return queue.pop(0)
        if then is not None:
            return await then()  # after the body: pass through (e.g. http.disconnect)
        return {"type": "http.disconnect"}

    return receive
