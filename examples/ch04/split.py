"""Send 40 short requests to gatey-fast and count which deployment answered each one."""

import collections, time, httpx
counts = collections.Counter()
t0 = time.time()
for i in range(40):
    r = httpx.post("http://localhost:4100/v1/chat/completions", timeout=120, json={
        "model": "gatey-fast", "max_tokens": 20,
        "messages": [{"role": "user", "content": f"Say the number {i}."}]})
    counts[r.headers["x-gatey-deployment"]] += 1
for dep, n in counts.most_common():
    print(f"{dep:24} {n:3}  ({n/40:.0%})")
print(f"40 requests in {time.time()-t0:.1f}s")
