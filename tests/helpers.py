from gatey.types import ChatRequest, Message


def req(text: str, model: str = "gatey-echo", **kw) -> ChatRequest:
    return ChatRequest(model=model, messages=[Message(role="user", content=text)], **kw)


class ScriptedProvider:
    """Returns (or raises) the given outcomes in order, one per call, and records each call."""

    def __init__(self, outcomes, name="scripted"):
        self.name = name
        self.outcomes = list(outcomes)
        self.calls = []

    def _next(self, model):
        self.calls.append(model)
        out = self.outcomes.pop(0) if self.outcomes else self.outcomes_exhausted()
        if isinstance(out, Exception):
            raise out
        return out

    def outcomes_exhausted(self):
        raise AssertionError(f"{self.name}: called more times than scripted")

    async def complete(self, req, model):
        return self._next(model)

    async def stream(self, req, model):
        from gatey.types import StreamChunk

        resp = self._next(model)
        yield StreamChunk(delta=resp.content, finish_reason="stop", usage=resp.usage)


def ok(text="ok"):
    from gatey.types import ChatResponse, Usage

    return ChatResponse(content=text, finish_reason="stop", usage=Usage(prompt_tokens=1, completion_tokens=1))
