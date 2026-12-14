"""Anthropic's Messages API. Its shape differs from OpenAI's in four ways that the adapter translates:
the system prompt is a top-level field, max_tokens is required, the reply is a list of content
blocks, and the stop reasons have different names."""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from gatey.providers._http import retry_after, status_error, transport_errors
from gatey.types import ChatRequest, ChatResponse, StreamChunk, Usage

STOP_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "refusal": "content_filter"}
DEFAULT_MAX_TOKENS = 16000


class AnthropicProvider:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        client: httpx.AsyncClient | None = None,
        name: str = "anthropic",
    ):
        self.name = name
        self.base_url = base_url
        self.client = client or httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(600, connect=5))
        self.headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}

    def _body(self, req: ChatRequest, model: str, stream: bool) -> dict:
        system = "\n\n".join(m.content for m in req.messages if m.role == "system")
        body: dict = {
            "model": model,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
            "messages": [m.model_dump() for m in req.messages if m.role != "system"],
        }
        if system:
            body["system"] = system
        if stream:
            body["stream"] = True
        # temperature is not forwarded: current Claude models reject sampling parameters.
        return body

    @staticmethod
    def _message(data: dict, fallback: str) -> str:
        return (data.get("error") or {}).get("message", fallback) if isinstance(data, dict) else fallback

    def _error(self, resp: httpx.Response) -> Exception:
        try:
            message = self._message(resp.json(), resp.text)
        except ValueError:
            message = resp.text
        return status_error(resp.status_code, f"anthropic: {message}", retry_after(resp))

    async def complete(self, req: ChatRequest, model: str) -> ChatResponse:
        with transport_errors("anthropic", self.base_url):
            resp = await self.client.post("/v1/messages", json=self._body(req, model, False), headers=self.headers)
        if resp.status_code != 200:
            raise self._error(resp)
        data = resp.json()
        text = "".join(b["text"] for b in data["content"] if b["type"] == "text")
        return ChatResponse(
            content=text,
            finish_reason=STOP_REASONS.get(data.get("stop_reason"), "stop"),
            usage=Usage(prompt_tokens=data["usage"]["input_tokens"], completion_tokens=data["usage"]["output_tokens"]),
        )

    async def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]:
        prompt_tokens = 0
        finish = "stop"
        output_tokens = 0
        with transport_errors("anthropic", self.base_url):
            async with self.client.stream(
                "POST", "/v1/messages", json=self._body(req, model, True), headers=self.headers
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise self._error(resp)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue  # event names, blank separators, comments
                    event = json.loads(line[5:])
                    kind = event.get("type")
                    if kind == "message_start":
                        prompt_tokens = event["message"]["usage"]["input_tokens"]
                    elif kind == "content_block_delta" and event["delta"].get("type") == "text_delta":
                        yield StreamChunk(delta=event["delta"]["text"])
                    elif kind == "message_delta":
                        finish = STOP_REASONS.get(event["delta"].get("stop_reason"), "stop")
                        output_tokens = event.get("usage", {}).get("output_tokens", output_tokens)
                    elif kind == "error":
                        err = event.get("error", {})
                        status = 529 if err.get("type") == "overloaded_error" else 500
                        raise status_error(status, f"anthropic: {err.get('message', 'stream error')}")
        yield StreamChunk(finish_reason=finish, usage=Usage(prompt_tokens=prompt_tokens, completion_tokens=output_tokens))
