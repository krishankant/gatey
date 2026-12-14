"""App A: a support bot that calls Ollama directly. No gateway."""

import os
import sys
import time

import httpx

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")  # where the model lives
MODEL = "llama3.2:3b"  # which model, hard-coded


def ask(question: str) -> str:
    for attempt in range(3):  # app A's own retry rule: 3 tries, 1 s apart
        try:
            r = httpx.post(
                f"{OLLAMA_URL}/api/chat",
                json={"model": MODEL, "stream": False, "messages": [{"role": "user", "content": question}]},
                timeout=60,
            )
            r.raise_for_status()
            return r.json()["message"]["content"]
        except httpx.HTTPError as e:
            print(f"app A: attempt {attempt + 1} failed: {type(e).__name__}", file=sys.stderr)
            time.sleep(1)
    raise SystemExit("app A: gave up")


if __name__ == "__main__":
    print("app A:", ask(sys.argv[1] if len(sys.argv) > 1 else "Name one colour."))
