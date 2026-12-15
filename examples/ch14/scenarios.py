"""Chapter 14: the same five scenarios against any OpenAI-compatible gateway.

Run:  uv run python examples/ch14/scenarios.py --base-url http://localhost:4100/v1 --key $GATEY_KEY
      uv run python examples/ch14/scenarios.py --base-url http://localhost:4000/v1 --key sk-litellm-demo-key
"""

import argparse
import time

from openai import APIStatusError, OpenAI

SHOW = ("x-gatey-deployment", "x-gatey-attempts", "x-gatey-cache", "x-ratelimit-remaining-requests",
        "x-litellm-model-api-base", "x-litellm-attempted-retries", "x-litellm-attempted-fallbacks",
        "x-litellm-cache-key", "x-litellm-model-id")


def explain(headers) -> str:
    parts = []
    for h in SHOW:
        if h in headers:
            v = headers[h]
            parts.append(f"{h}={v[:12] + '…' if h.endswith(('cache-key', 'model-id')) and len(v) > 12 else v}")
    return " ".join(parts)


def chat(client, model, text, **kw):
    started = time.perf_counter()
    try:
        raw = client.chat.completions.with_raw_response.create(
            model=model, messages=[{"role": "user", "content": text}], max_tokens=30, temperature=0, **kw)
    except APIStatusError as e:
        return e.status_code, time.perf_counter() - started, explain(e.response.headers), ""
    body = raw.parse()
    if kw.get("stream"):
        first = None
        out = []
        for chunk in body:
            if chunk.choices and chunk.choices[0].delta.content:
                first = first or time.perf_counter() - started
                out.append(chunk.choices[0].delta.content)
        return 200, time.perf_counter() - started, explain(raw.headers) + f" first-token={first:.2f}s", "".join(out)
    return raw.http_response.status_code, time.perf_counter() - started, explain(raw.headers), body.choices[0].message.content


def line(name, status, took, why, text=""):
    print(f"{name:<14} {status}  {took:5.2f}s  {why}" + (f"  | {text[:40]!r}" if text else ""))


p = argparse.ArgumentParser()
p.add_argument("--base-url", required=True)
p.add_argument("--key", required=True)
a = p.parse_args()
client = OpenAI(base_url=a.base_url, api_key=a.key, max_retries=0)

line("chat", *chat(client, "gatey-small", "Name one use for a tent footprint, in five words."))
line("stream", *chat(client, "gatey-small", "Name one use for a sleeping bag liner, in five words.", stream=True))
line("fallback", *chat(client, "gatey-primary-broken", "Name one use for a bivy sack, in five words."))
for i in (1, 2):
    line(f"repeat #{i}", *chat(client, "gatey-small-cached", "What is a tent vestibule? One sentence."))
statuses = [chat(client, "gatey-small", f"Say the number {i}.")[0] for i in range(6)]
line("burst x6", " ".join(map(str, statuses)), 0, "(6 more requests to gatey-small, as fast as possible)")
