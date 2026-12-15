# gatey

A course on **LLM gateways**: the one front door every model call goes through. You build your own gateway from scratch, one capability per chapter, then compare it with LiteLLM.

**Start here: [the course plan](COURSE_PLAN.md).**

```bash
uv sync
uv run pytest                                          # offline, no keys
uv run gatey keys create --name me --team dev          # prints a gk-… key, once
export GATEY_KEY=gk-…                                  # the key it printed
uv run gatey serve                                     # http://localhost:4100
uv run python scripts/ask.py "hello" --model gatey-echo
```

| Folder | What's in it |
| --- | --- |
| `concepts/` | the chapters |
| `gatey/` | the lab gateway |
| `ops/gatey.yaml` | providers, model aliases, reliability, auth, limits, budgets, caches |
| `var/gatey.db` | gatey's state: keys (hashed), rate-limit buckets, spend, cache (git-ignored) |
| `scripts/ask.py` | ask gatey a question with the official OpenAI SDK |
| `examples/` | small programs used by individual chapters |
| `tests/` | the test suite (`uv run pytest`; `-m live` adds tests that need Ollama or the local embedding model) |
| `tools/check_listings.py` | checks that the code shown in a chapter matches the code at that chapter's tag |

Status: chapters 00–09 ready; 10–14 coming.
