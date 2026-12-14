# gatey: course design

**Date:** 2026-12-14 · **Status:** awaiting approval

## Intent and the why

gatey is the sixth standalone course in the series (harnessy, raggy, evally, guardy, shippy). It teaches **LLM gateways**: the single front door that every model call in an organisation goes through. The existing courses touch gateways only in passing: shippy ch05 configures LiteLLM for fallback, and agentbook ch26 wraps the model in an in-process spend cap. Nothing yet makes the gateway the subject.

The learner **builds their own gateway from scratch**, one capability per chapter, so they understand why each feature exists and how it fails. The capstone sets it beside LiteLLM to compare and to decide when to build and when to buy.

## Goals

- A reader who finishes can explain, draw and implement every core gateway capability: an OpenAI-compatible surface, provider adapters, streaming, routing, reliability, virtual keys, rate limits, cost and budgets, caching, observability, guardrails, and operating the gateway.
- Every chapter teaches on its own page, with full explanations and code. External links are citations only.
- Every tutorial runs on a laptop, offline, with no account and no Docker.

## Non-goals

- A production-grade gateway product. The lab is a teaching artefact, and the capstone says plainly where it falls short.
- A survey of every vendor's configuration. Portkey, Kong, Cloudflare AI Gateway and OpenRouter are named in ch14 as examples of the market; only LiteLLM is run.
- Re-teaching RAG, agents, evals or deployment basics. Each chapter repeats the short version of anything it borrows.

## Anti-goals (it fails even if it works)

- Concepts explained only through the lab code. Each chapter must explain the idea generically first.
- Invented incidents or numbers. Every incident is sourced and its link checked; secondary-source-only details are labelled as such. Any number not measured in a tutorial is marked *illustrative*.
- Tutorials that need a paid key to make the point.
- Jargon without a definition.

## Constraints (probed 2026-12-14)

| Thing | State | Consequence |
|---|---|---|
| Ollama | running; llama3.2:3b, qwen3.5:4b, mistral, gemma4:12b, llama-guard3:1b | real local "providers"; llama-guard3 serves the guardrails chapter |
| Python | 3.13 via uv | project pins `requires-python >=3.12`, managed with uv |
| Docker | **not installed** | nothing may depend on it |
| Redis | **not installed** | shared state (limits, budgets, cache) uses SQLite; ch13 explains when Redis would be used instead |
| LiteLLM | via `uvx --from 'litellm[proxy]'` (as in shippy) | ch14 runs it without Docker |
| Real API keys | optional | Anthropic/OpenAI adapters are tested with recorded fixtures; live use is an optional extra |

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | Build your own gateway from scratch, compare with LiteLLM at the end | Deepest understanding of how each feature works and fails; more code; not production-ready | **Chosen by the user** |
| B | Teach operating LiteLLM well | Faster and directly useful, but mostly YAML; overlaps shippy ch05 | Rejected |
| C | Compare gateway products side by side | Good for a buying decision, but shallow; needs accounts or Docker; goes stale quickly | Rejected; a short version is folded into ch14 |

## Format (same as the series)

The repository follows shippy's layout: `README.md`, `COURSE_PLAN.md`, `concepts/NN-*.md`, the lab package, `tests/`, `scripts/`, and `ops/` for configs.

Every chapter, and every concept inside it, follows the same sequence:

1. **Words you'll meet**: a table with the term, its plain meaning, and where it shows up in gatey.
2. **The idea in one sentence.**
3. **An everyday analogy**, with a note on where it breaks down.
4. **A generic architecture**: a Mermaid diagram, followed by an "In words:" caption.
5. **A real example**: a published incident, postmortem or official documentation, with a checked link.
6. **The tutorial**: exact commands and real output, plus a walk-through of one specific case (one request, one trace, one bad answer).
7. A **self-check**, **Key terms** and **Sources** at the end.

Code is explained with "in plain words" notes or line tables. Numeric methods are worked step by step, for example cosine similarity on two short vectors in ch09.

## The lab: `gatey`

The lab is a FastAPI service that exposes the **OpenAI Chat Completions API** (`POST /v1/chat/completions`, `GET /v1/models`), so any OpenAI SDK or `curl` can talk to it. It grows chapter by chapter. A small client script (`scripts/ask.py`) uses the official `openai` Python SDK pointed at the gateway, which proves the compatibility.

Providers behind it:

- **fake**: deterministic, no key needed, with faults switched on per request through a model alias or header: `slow`, `error500`, `rate429`, `timeout`, `garbage`, `stream_cut`. This is how every incident in the course gets caused on purpose and then tracked down.
- **ollama**: the local models, reached through Ollama's own API (not its OpenAI-compatible endpoint), so that the adapter chapter performs a real translation.
- **anthropic** (optional): the Messages API, which has a different request and response shape. Unit-tested with fixtures built from the documented example responses (builder's call: no key is available to record real ones); live use only if `ANTHROPIC_API_KEY` is set.

Configuration lives in one YAML file (`ops/gatey.yaml`): model aliases, providers, routes, keys, limits, prices and cache settings. State (keys, spend, limits, cache, request log) lives in SQLite under `var/`.

## Chapters

| # | Chapter | The lab gains | Tutorial proves |
|---|---|---|---|
| 00 | Why a gateway | — (two toy apps calling models directly) | keys scattered across apps, no shared limit, an outage hits every app at once |
| 01 | A pass-through proxy | `/v1/chat/completions` forwarding to the fake provider | the OpenAI SDK works unchanged against gatey |
| 02 | Provider adapters | Ollama + Anthropic adapters; one internal request/response type | the same request answered by fake, llama3.2 and Claude (fixture) |
| 03 | Streaming | SSE pass-through and translation; handling a client disconnect | tokens arrive progressively; the `stream_cut` fault is handled cleanly |
| 04 | Routing | aliases, weighted load balancing, cheapest/fastest choice | `gatey-fast` spreads across two backends in the configured ratio |
| 05 | Reliability | timeouts, retries with backoff and jitter, fallback chains, circuit breaker | break the primary; watch the fallback and the breaker open and then close |
| 06 | Virtual keys | issued keys, hashed at rest, mapped to allowed models; provider secrets only inside the gateway | a revoked key is refused; the app never sees a provider key |
| 07 | Rate limits and quotas | token buckets per key for requests/min and tokens/min, `429` with `Retry-After` | a burst gets throttled exactly as configured |
| 08 | Cost and budgets | price table, cost from usage, budgets per key/team, refuse before the call starts | a team hits its cap mid-day; the spend report matches the log |
| 09 | Caching | exact-match cache, then semantic cache with embeddings and a similarity threshold | a hit is faster and free; a near-miss question returns a **wrong** cached answer, then the threshold and cache-key fixes |
| 10 | Observability | structured request log, OpenTelemetry spans using the GenAI semantic conventions, a metrics endpoint | trace one slow request to the retry that caused it |
| 11 | Guardrails | pre/post hooks: personal-data redaction, a prompt-injection check, output moderation with llama-guard3 | a request with a card number is redacted; an unsafe output is blocked |
| 12 | The gateway as a risk | hardening: no secrets in logs, a request size cap, auth on admin routes, failing open vs closed | the single-point-of-failure and supply-chain problems, using published gateway security advisories |
| 13 | Running it for real | config reload, health/readiness endpoints, two instances sharing SQLite state, packaging | budgets and limits hold across two instances |
| 14 | Capstone: gatey vs LiteLLM | `ops/litellm.yaml` that mirrors gatey's config | the same scenarios through both; a feature/gap table; a build-vs-buy checklist naming the wider market |

Real examples are researched per chapter at writing time. Candidates to check: provider outages on public status pages (ch00/05), the Samsung code-leak report (ch06/11), the Air Canada chatbot ruling (ch11), published LiteLLM/gateway CVEs (ch12), and OpenAI's March 2023 incident, where a Redis client bug exposed other users' chat titles (ch09/12, cache and shared-state risk). None are used without a verified link.

## Verification

- Every lab feature is built test-first (pytest) against the fake provider; adapters are tested against recorded fixtures.
- Code listings in chapters must match the source byte for byte; this is checked by a listing script (as in agentbook's `tools/check_listings.py`).
- **Light runs:** each tutorial's shown output comes from a real run of that chapter's new example plus a few basic ones; full suites and big live grids are not re-run.
- Every link is checked with `curl` before publishing.

## Decided by the user

- A standalone course, not part of agentbook (2026-12-14).
- Approach A: build the gateway yourself, then compare with LiteLLM.
- The chapter list above ("go ahead" on the playback).

## Builder's calls (stated, can be overridden)

- Name `gatey`; repository at `~/claudecode/gatey`, published under the same GitHub account as the series **only when the user asks**.
- Same format and lesson structure as shippy; English, plain language.
- FastAPI + httpx + Pydantic; uv-managed; SQLite for state; the `openai` SDK only as a client.
- Ollama via its native API, so the adapter chapter performs a real translation.
- Branching (one branch per chapter vs only `main`) follows the series convention used in harnessy; settled during planning.

## Left to the builder

The internal module layout, exact config schema, test names, chapter-level code size (aim: lab under ~2,000 lines at the end), and the choice of embedding model for ch09 (an Ollama embedding model if one is pulled, otherwise fastembed, which is already proven in agentbook).
