"""Ollama, through its own API (/api/chat), not its OpenAI-compatible one."""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from gatey.providers._http import status_error, transport_errors
from gatey.types import ChatRequest, ChatResponse, StreamChunk, Usage


class OllamaProvider:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None, name: str = "ollama"):
        self.name = name
        self.base_url = base_url
        self.client = client or httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(300, connect=5))

    def _body(self, req: ChatRequest, model: str, stream: bool) -> dict:
        body: dict = {"model": model, "messages": [m.model_dump() for m in req.messages], "stream": stream}
        options = {}
        if req.temperature is not None:
            options["temperature"] = req.temperature
        if req.max_tokens is not None:
            options["num_predict"] = req.max_tokens
        if options:
            body["options"] = options
        return body

    def _error(self, resp: httpx.Response, model: str) -> Exception:
        try:
            message = resp.json().get("error", resp.text)
        except ValueError:
            message = resp.text
        if resp.status_code == 404 and "not found" in message:
            message += f" (download it with: ollama pull {model})"
        return status_error(resp.status_code, f"ollama: {message}")

    @staticmethod
    def _usage(data: dict) -> Usage:
        return Usage(prompt_tokens=data.get("prompt_eval_count", 0), completion_tokens=data.get("eval_count", 0))

    async def complete(self, req: ChatRequest, model: str) -> ChatResponse:
        with transport_errors("ollama", self.base_url, " (start it with `ollama serve`)"):
            resp = await self.client.post("/api/chat", json=self._body(req, model, stream=False))
        if resp.status_code != 200:
            raise self._error(resp, model)
        data = resp.json()
        return ChatResponse(
            content=data["message"]["content"],
            finish_reason=data.get("done_reason") or "stop",
            usage=self._usage(data),
        )

    async def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]:
        with transport_errors("ollama", self.base_url, " (start it with `ollama serve`)"):
            async with self.client.stream("POST", "/api/chat", json=self._body(req, model, stream=True)) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise self._error(resp, model)
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise status_error(502, f"ollama: {data['error']}")
                    if data.get("done"):
                        yield StreamChunk(
                            delta=data["message"]["content"],
                            finish_reason=data.get("done_reason") or "stop",
                            usage=self._usage(data),
                        )
                    elif data["message"]["content"]:
                        yield StreamChunk(delta=data["message"]["content"])
