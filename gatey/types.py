"""The gateway's own request and response types.

Every provider adapter translates to and from these, so the rest of the
gateway only ever deals with one shape.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[Message]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    stream_options: dict | None = None


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ChatResponse(BaseModel):
    content: str
    finish_reason: str
    usage: Usage


class StreamChunk(BaseModel):
    delta: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None


def usage_dict(u: Usage) -> dict:
    return {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens, "total_tokens": u.total_tokens}


def to_openai(resp: ChatResponse, *, alias: str, response_id: str, created: int) -> dict:
    """The OpenAI `chat.completion` object. `model` is the alias the client asked for."""
    return {
        "id": response_id,
        "object": "chat.completion",
        "created": created,
        "model": alias,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": resp.content},
                "finish_reason": resp.finish_reason,
            }
        ],
        "usage": usage_dict(resp.usage),
    }
