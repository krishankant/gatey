# gatey

A course on **LLM gateways**: the one front door every model call goes through. You build your own gateway from scratch, one capability per chapter, then compare it with LiteLLM.

**Start here: [the course plan](COURSE_PLAN.md).** Or read the whole course as a website: <https://krishankant.github.io/gatey/>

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
| `ops/gatey.yaml` | providers, model aliases, reliability, auth, limits, budgets, caches, observability, guardrails |
| `ops/litellm.yaml` | LiteLLM configured to mirror gatey's aliases, for chapter 14 |
| `var/gatey.db` | gatey's state: keys (hashed), rate-limit buckets, spend, cache (git-ignored) |
| `scripts/ask.py` | ask gatey a question with the official OpenAI SDK |
| `examples/` | small programs used by individual chapters |
| `tests/` | the test suite (`uv run pytest`; `-m live` adds tests that need Ollama or the local embedding model) |
| `tools/check_listings.py` | checks that the code shown in a chapter matches the code at that chapter's tag |

Status: all chapters (00–14) ready.

Running it for real (chapters 12–13):

```bash
export GATEY_ADMIN_TOKEN=$(python3 -c "import secrets; print('adm-' + secrets.token_urlsafe(32))")
uv run gatey serve --port 4100                          # the admin API under /admin exists only when that token is set
curl -s localhost:4100/readyz                           # 200 when the config is loaded and the state file takes writes
kill -HUP <pid>                                         # or POST /admin/reload: re-read ops/gatey.yaml; a bad file changes nothing
uv build                                                # dist/gatey-0.1.0-py3-none-any.whl, with the `gatey` command
```
