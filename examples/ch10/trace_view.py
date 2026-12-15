"""Chapter 10: print one request's trace from gatey's span file as an indented timeline.

Run: uv run python examples/ch10/trace_view.py var/spans.jsonl <request-id>
"""

import json
import sys
from datetime import datetime


def t(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


spans = [json.loads(line) for line in open(sys.argv[1])]
(root,) = [s for s in spans if s["attributes"].get("gatey.request_id") == sys.argv[2]]
t0 = t(root["start_time"])
a = root["attributes"]
print(f"{root['name']}  [{root['kind'].split('.')[1]}]  0 → {1000 * (t(root['end_time']) - t0):.0f} ms  "
      f"status {a['http.response.status_code']}, attempts {a['gatey.attempts']}, answered by {a.get('gatey.deployment')}")
children = sorted((s for s in spans if s["parent_id"] == root["context"]["span_id"]), key=lambda s: s["start_time"])
for s in children:
    c = s["attributes"]
    start, end = 1000 * (t(s["start_time"]) - t0), 1000 * (t(s["end_time"]) - t0)
    detail = f"error.type={c['error.type']}" if "error.type" in c else f"tokens {c.get('gen_ai.usage.input_tokens')} in / {c.get('gen_ai.usage.output_tokens')} out"
    wait = f", then wait {1000 * c['gatey.retry_delay_s']:.0f} ms" if "gatey.retry_delay_s" in c else ""
    print(f"  #{c['gatey.attempt']} {s['name']:<18} [{s['kind'].split('.')[1]}]  {start:6.0f} → {end:6.0f} ms  "
          f"{c['gen_ai.provider.name']:<10} {c['gatey.outcome']:<5} {detail}{wait}")
