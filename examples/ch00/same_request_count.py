"""Why not a plain API gateway: two requests, one each by count, very different by tokens and cost.

Run (with `gatey serve` running):
    uv run python examples/ch00/same_request_count.py --key $GATEY_KEY
"""

import argparse

import httpx

SHORT = "Reply with one word: OK."
# A long prompt: the same kind of request an app sends when it pastes a document in to be summarised.
LONG = ("Our returns policy: unused items can be returned within 30 days with a receipt. " * 120
        + "\n\nReply with one word: OK.")

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:4100/v1")
p.add_argument("--key", required=True)
a = p.parse_args()

print(f"{'request':<8} {'HTTP':<5} {'requests':>8} {'bytes sent':>10} {'tokens in':>9} {'tokens out':>10} {'cost (USD)':>11}")
for name, text in (("short", SHORT), ("long", LONG)):
    body = {"model": "gatey-small", "max_tokens": 5, "temperature": 0,
            "messages": [{"role": "user", "content": text}]}
    r = httpx.post(f"{a.base_url}/chat/completions", json=body, timeout=120,
                   headers={"Authorization": f"Bearer {a.key}"})
    usage = r.json()["usage"]
    print(f"{name:<8} {r.status_code:<5} {1:>8} {len(r.request.content):>10} {usage['prompt_tokens']:>9} "
          f"{usage['completion_tokens']:>10} {r.headers['x-gatey-cost-usd']:>11}")
