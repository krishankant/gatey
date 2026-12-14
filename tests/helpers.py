from gatey.types import ChatRequest, Message


def req(text: str, model: str = "gatey-echo", **kw) -> ChatRequest:
    return ChatRequest(model=model, messages=[Message(role="user", content=text)], **kw)
