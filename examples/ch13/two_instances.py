"""Chapter 13: two gatey processes, one state file. Do they share one rate limit and one budget?

Run: uv run python examples/ch13/two_instances.py
Starts `gatey serve` twice (ports 4100 and 4101) on a scratch config whose state_path is shared,
so it doesn't touch var/gatey.db.
"""

import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import httpx
import yaml

PORTS = (4100, 4101)


def wait_ready(port: int) -> None:
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/readyz").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise SystemExit(f"instance on {port} never became ready")


def scenario(title: str, workdir: Path, key_args: list[str], config: dict) -> None:
    cfg = workdir / f"{title}.yaml"
    config = {**config, "state_path": str(workdir / f"{title}.db")}
    cfg.write_text(yaml.safe_dump(config))
    gatey = [sys.executable, "-m", "gatey.cli"]
    out = subprocess.run([*gatey, "keys", "create", "--config", str(cfg), "--name", "app", "--team", "support", *key_args],
                         capture_output=True, text=True, check=True).stdout
    secret = next(word for word in out.split() if word.startswith("gk-"))
    procs = [subprocess.Popen([*gatey, "serve", "--config", str(cfg), "--port", str(p)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for p in PORTS]
    try:
        for p in PORTS:
            wait_ready(p)
        counts: dict[int, Counter] = {p: Counter() for p in PORTS}
        for i in range(10):
            port = PORTS[i % 2]
            r = httpx.post(f"http://127.0.0.1:{port}/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
                           json={"model": "echo", "messages": [{"role": "user", "content": f"request {i}"}], "max_tokens": 50})
            counts[port][r.status_code] += 1
        print(f"{title}: key {' '.join(key_args)}, 10 requests alternating between ports {PORTS[0]} and {PORTS[1]}")
        for p in PORTS:
            print(f"  port {p}: " + ", ".join(f"{n} x {status}" for status, n in sorted(counts[p].items())))
        print(f"  total 200s: {sum(c[200] for c in counts.values())}\n")
    finally:
        for proc in procs:
            proc.terminate()
            proc.wait()


base = {
    "providers": {"fake": {"type": "fake"}},
    "models": {"echo": {"deployments": [{"provider": "fake", "model": "echo", "price_in": 1000, "price_out": 1000}]}},
    "auth": {"required": True},
}
with tempfile.TemporaryDirectory() as tmp:
    os.environ.pop("GATEY_ADMIN_TOKEN", None)
    scenario("rate-limit", Path(tmp), ["--rpm", "4"], {**base, "limits": {"enabled": True}})
    # each echo call costs (2 + 5 tokens) x $1000 per million = $0.007. The budget is checked before a call,
    # so calls go through while spend is under $0.02: after 3 calls it is $0.021 and the 4th is refused.
    scenario("budget", Path(tmp), ["--budget", "0.02"], {**base, "budgets": {"enabled": True}})
