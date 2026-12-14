from __future__ import annotations

from typing import AsyncIterator, Protocol

from gatey.types import ChatRequest, ChatResponse, StreamChunk


class Provider(Protocol):
    """One backend. `model` is the provider's own model name, not the gateway alias."""

    name: str

    async def complete(self, req: ChatRequest, model: str) -> ChatResponse: ...

    def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]: ...
