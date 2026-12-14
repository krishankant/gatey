"""App B: a summariser, written by another team, that also calls Ollama directly."""

import os
import sys

import httpx

BASE = os.environ.get("OLLAMA_URL", "http://localhost:11434")  # same setting, different name in code
MODEL_NAME = "qwen3.5:4b"  # a different model, chosen by this team


def summarise(text: str) -> str:
    # app B's own rule: no retry at all, 10 s timeout
    r = httpx.post(
        f"{BASE}/api/chat",
        json={
            "model": MODEL_NAME,
            "stream": False,
            "think": False,
            "messages": [{"role": "user", "content": f"Summarise in one short sentence: {text}"}],
        },
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["message"]["content"]


if __name__ == "__main__":
    print("app B:", summarise(sys.argv[1] if len(sys.argv) > 1 else "Gateways put one front door before every model."))
