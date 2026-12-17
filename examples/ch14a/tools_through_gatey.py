"""What happens to tool calling when it goes through gatey (which doesn't support it).

Sends the same question with a `get_weather` tool twice: straight to Ollama's
OpenAI-compatible endpoint, then through gatey. Then sends gatey the second step of a
tool conversation (the tool's result, as a `role: "tool"` message).

Run (with Ollama and `gatey serve` running):
    uv run python examples/ch14a/tools_through_gatey.py --key $GATEY_KEY
"""

import argparse

import httpx

QUESTION = [{"role": "user", "content": "What's the weather in Paris right now?"}]
TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}]

p = argparse.ArgumentParser()
p.add_argument("--ollama-url", default="http://localhost:11434/v1")
p.add_argument("--gatey-url", default="http://localhost:4100/v1")
p.add_argument("--key", required=True)
a = p.parse_args()


def ask(url: str, model: str, headers: dict, tools: list | None) -> None:
    body = {"model": model, "temperature": 0, "max_tokens": 60, "messages": QUESTION}
    if tools:
        body["tools"] = tools
    r = httpx.post(f"{url}/chat/completions", json=body, headers=headers, timeout=120)
    choice = r.json()["choices"][0]
    calls = choice["message"].get("tool_calls") or []
    called = ", ".join(f"{c['function']['name']}({c['function']['arguments']})" for c in calls) or "-"
    print(f"  tools sent: {'yes' if tools else 'no ':<4} HTTP {r.status_code}  tokens in: "
          f"{r.json()['usage']['prompt_tokens']:>3}  finish: {choice['finish_reason']:<10}  tool call: {called}")


gatey = {"Authorization": f"Bearer {a.key}"}
print("1. Straight to Ollama (llama3.2:3b)")
ask(a.ollama_url, "llama3.2:3b", {}, None)
ask(a.ollama_url, "llama3.2:3b", {}, TOOLS)
print("2. Through gatey (gatey-small -> the same model)")
ask(a.gatey_url, "gatey-small", gatey, None)
ask(a.gatey_url, "gatey-small", gatey, TOOLS)

print("3. Through gatey: send back the tool's result (the second step of the loop)")
follow_up = QUESTION + [
    {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call_1", "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'}}]},
    {"role": "tool", "tool_call_id": "call_1", "content": '{"temp_c": 14, "sky": "cloudy"}'},
]
r = httpx.post(f"{a.gatey_url}/chat/completions", headers=gatey, timeout=120,
               json={"model": "gatey-small", "max_tokens": 60, "tools": TOOLS, "messages": follow_up})
print(f"  HTTP {r.status_code}: {r.text[:160]}")
