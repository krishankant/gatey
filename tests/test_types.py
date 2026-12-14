from gatey.types import ChatRequest, ChatResponse, Usage, to_openai


def test_to_openai_shape():
    resp = ChatResponse(content="hello", finish_reason="stop", usage=Usage(prompt_tokens=3, completion_tokens=1))
    body = to_openai(resp, alias="gatey-echo", response_id="chatcmpl-1", created=123)
    assert body["id"] == "chatcmpl-1"
    assert body["object"] == "chat.completion"
    assert body["created"] == 123
    assert body["model"] == "gatey-echo"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "hello"}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["index"] == 0
    assert body["usage"] == {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}


def test_chat_request_ignores_unknown_fields():
    r = ChatRequest.model_validate({"model": "x", "messages": [], "top_p": 1})
    assert r.model == "x"
