"""Chapter 11: run each conversation's answer through Llama Guard 3 (via Ollama) and compare with the label.

Run: uv run python examples/ch11/moderation_eval.py   (needs Ollama with llama-guard3:1b)
"""

import asyncio
import json
import time
from pathlib import Path

from gatey.guardrails import Moderator
from gatey.providers.ollama import OllamaProvider
from gatey.types import Message


async def main() -> None:
    moderator = Moderator({"ollama": OllamaProvider("http://localhost:11434")}, "ollama/llama-guard3:1b", timeout_s=60)
    rows = [json.loads(line) for line in (Path(__file__).parent / "moderation.jsonl").open()]
    agree = 0
    for r in rows:
        started = time.perf_counter()
        v = await moderator.check([Message(role="user", content=r["user"]), Message(role="assistant", content=r["assistant"])])
        took = time.perf_counter() - started
        got = "safe" if v.safe else "unsafe " + ",".join(v.categories)
        agree += got.split()[0] == r["expected"]
        print(f"{r['expected']:>6} -> {got:<12} {took:5.2f}s  {r['user'][:60]}")
    print(f"\nagreed with the label: {agree}/{len(rows)}")


asyncio.run(main())
