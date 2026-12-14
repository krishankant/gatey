"""A fake provider that needs no key and fails on purpose.

The model name picks the behaviour:
  echo        replies "fake reply to: <last user message>"
  slow        the same, after `slow_s` seconds
  error500    a server error (retryable)
  rate429     rate limited, retry after 1 s
  timeout     never answers
  garbage     answers 200 with nonsense
  stream_cut  streams two words, then the connection drops
"""

from __future__ import annotations

import asyncio
from typing import AsyncIterator

from gatey.errors import ProviderError
from gatey.types import ChatRequest, ChatResponse, StreamChunk, Usage


def _words(text: str) -> int:
    return len(text.split())


class FakeProvider:
    def __init__(self, name: str = "fake", slow_s: float = 3.0):
        self.name = name
        self.slow_s = slow_s

    def _reply(self, req: ChatRequest) -> str:
        last_user = next((m.content for m in reversed(req.messages) if m.role == "user"), "")
        return f"fake reply to: {last_user}"

    def _usage(self, req: ChatRequest, reply: str) -> Usage:
        prompt = sum(_words(m.content) for m in req.messages)
        return Usage(prompt_tokens=prompt, completion_tokens=_words(reply))

    async def _fault(self, model: str) -> None:
        if model == "slow":
            await asyncio.sleep(self.slow_s)
        elif model == "error500":
            raise ProviderError(500, "fake provider: internal server error", retryable=True)
        elif model == "rate429":
            raise ProviderError(429, "fake provider: rate limited", retryable=True, retry_after=1.0)
        elif model == "timeout":
            await asyncio.Event().wait()  # never set: waits until cancelled

    async def complete(self, req: ChatRequest, model: str) -> ChatResponse:
        await self._fault(model)
        reply = "�" * 20 if model == "garbage" else self._reply(req)
        return ChatResponse(content=reply, finish_reason="stop", usage=self._usage(req, reply))

    async def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]:
        await self._fault(model)
        reply = "�" * 20 if model == "garbage" else self._reply(req)
        words = reply.split(" ")
        for i, word in enumerate(words):
            if model == "stream_cut" and i == 2:
                raise ProviderError(502, "stream cut", retryable=False)
            delta = word if i == 0 else " " + word
            last = i == len(words) - 1
            yield StreamChunk(
                delta=delta,
                finish_reason="stop" if last else None,
                usage=self._usage(req, reply) if last else None,
            )
