# gatey: course plan

**[← Repository Home](README.md)** · **[The ideas in plain words](#the-ideas-in-plain-words)** · **[The chapters](#the-chapters)** · **[Setup](#setup)**

---

gatey teaches one thing: **what an LLM gateway does, and how each part of it works and fails, by building one.** A gateway is the single front door that every model call in an organisation goes through. You build your own, one capability per chapter, then put it next to LiteLLM, a widely used open-source gateway, and decide when to build and when to buy.

The ideas are general. They apply to any app that calls a language model, and to any gateway, whether bought, open-source or home-made. Every concept is explained first without reference to any product. Then it's shown in a **real, publicly reported incident or official documentation**, with a link. Only then is it built and tried on the lab gateway.

gatey is the sixth course in the series. You don't need the others.

| Course | Teaches |
| --- | --- |
| harnessy | Building an agent harness |
| raggy | Building RAG |
| evally | Measuring quality |
| guardy | Attacking and defending LLM apps |
| shippy | Running an LLM app in production |
| **gatey** | **The gateway every model call goes through** |

## How the chapters explain things

Every chapter follows the same steps:

1. **Words you'll meet**: a short glossary table.
2. **The idea in one sentence.**
3. **An everyday analogy**, with a note on where it breaks down.
4. **The generic architecture**: a Mermaid diagram with an "In words:" caption.
5. **A real example**, with a link to the source. Incidents are never invented, and secondary-source details are labelled.
6. **The tutorial**: exact commands and the real output, plus a walk-through of one specific case.
7. **Self-check, Key terms, Sources.**

Numbers you measure in a tutorial are real. Any other number is marked *illustrative*.

## The lab: gatey

gatey is a small gateway in Python (FastAPI). It speaks the **OpenAI Chat Completions API**, so any OpenAI SDK, or `curl`, can use it unchanged. Behind it are three kinds of provider:

| Provider | Needs | Used for |
| --- | --- | --- |
| **fake** | nothing | failures on demand: `slow`, `error500`, `rate429`, `timeout`, `garbage`, `stream_cut` |
| **ollama** | [Ollama](https://ollama.com) running locally | real local models: `llama3.2:3b`, `qwen3.5:4b` |
| **anthropic** | `ANTHROPIC_API_KEY` (optional) | a real hosted provider with a different API shape |

```mermaid
flowchart LR
    C[any OpenAI client] -->|POST /v1/chat/completions| GW
    subgraph GW[gatey]
        V[validate] --> D[Dispatcher]
        D --> RT[Router: pick a deployment]
        D --> RL[retries, circuit breaker,<br/>fallbacks]
        RL --> AD[provider adapters]
    end
    AD --> F[fake]
    AD --> O[Ollama]
    AD --> A[Anthropic]
```

*In words: a client sends an OpenAI-shaped request. gatey validates it; the Dispatcher asks the Router which deployment to try, calls it through an adapter that speaks that provider's API, and handles retries, broken deployments and fallbacks along the way.*

Everything runs on a laptop, offline, with no Docker and no paid key.

## The ideas in plain words

**A gateway is one front door.** Apps ask for an alias, such as "gatey-small", instead of a specific provider and model. The gateway holds the keys, decides which real model answers, copes with failures, enforces limits, and keeps the books. → [00](concepts/00-why-a-gateway.md)

**Why not the API gateway you already have?** It counts requests and routes by URL; model traffic is limited and billed in tokens, streamed, routed by a field inside the body, and answered by interchangeable models. You keep the API gateway and add a layer that reads the body. → [00a](concepts/00a-why-a-separate-gateway.md)

**One API in, many APIs out.** Apps speak one format (OpenAI's has become the common one), and an adapter per provider translates. → [01](concepts/01-pass-through.md), [02](concepts/02-adapters.md)

**Streaming changes the rules.** Once the first word has been sent, the gateway can't take it back, so retries and fallbacks have to happen before it. → [03](concepts/03-streaming.md)

**Routing and reliability.** Spread load over several deployments, try a backup when one fails, wait with jitter before retrying, and stop calling something that is clearly broken. → [04](concepts/04-routing.md), [05](concepts/05-reliability.md)

**Know who is calling, and how much they may use.** Each app gets its own gateway key; the provider keys never leave the gateway. Each key has a bucket of requests and of tokens per minute that refills steadily, so one busy app can't starve the rest. → [06](concepts/06-virtual-keys.md), [07](concepts/07-rate-limits.md)

**Keep the books, and skip calls safely.** Price every call from its real token usage, total it by key and team, and stop a team at its daily budget. A cache can answer repeated questions for free, but only within one team, and a "similar question" cache must have its threshold measured, because near-identical questions often have different answers. → [08](concepts/08-cost.md), [09](concepts/09-caching.md)

**See what happened, and check what passes through.** Record every request once, three ways: a log line to find it, a trace to see its retries and fallbacks step by step, and metrics to see all requests at once, never recording keys and recording message text only if asked. Redact card numbers and email addresses before anything else sees them; treat a phrase-based injection check as a tripwire, because measured, it catches only a few attacks; and let a second model judge answers, knowing it checks for harm, not truth. → [10](concepts/10-observability.md), [11](concepts/11-guardrails.md)

**The gateway is itself a risk, and has to be run.** It holds every key and sees every prompt, so the admin API is off unless configured and has its own token, big bodies are refused before parsing, logs never keep a secret, and every dependency has a decided failure mode. Configuration is input: check all of it before swapping it in, let running requests finish on the old one, answer readiness honestly, and share one set of books between copies. → [12](concepts/12-gateway-risk.md), [13](concepts/13-operations.md)

**Compare by running.** Send the same scenarios through your gateway and a product. On the request path they do the same things under different names; the real differences are where state lives and which decisions are yours. → [14](concepts/14-litellm.md)

**What gatey leaves out: tool calling and MCP.** The model never runs a tool; it asks your app to, over at least two requests, and a gateway has to carry and translate every step. gatey silently drops `tools` and rejects the tool-result step. Products support tool calling, and the larger ones add a separate MCP gateway in front of tool servers: keys, limits and logs for tools. → [14a](concepts/14a-tool-calling-and-mcp.md)

## The chapters

| # | Chapter | You build | Status |
| --- | --- | --- | --- |
| 00 | [Why a gateway](concepts/00-why-a-gateway.md) | — (two apps calling a model directly) | ready |
| 00a | [Why a separate LLM gateway? (not just your API gateway)](concepts/00a-why-a-separate-gateway.md) | two requests an API gateway counts the same | ready |
| 01 | [A pass-through proxy](concepts/01-pass-through.md) | an OpenAI-compatible front door | ready |
| 02 | [Provider adapters](concepts/02-adapters.md) | Ollama and Anthropic translators | ready |
| 03 | [Streaming](concepts/03-streaming.md) | server-sent events, safe mid-stream failure | ready |
| 04 | [Routing](concepts/04-routing.md) | weighted, cheapest and fastest choice | ready |
| 05 | [Reliability](concepts/05-reliability.md) | timeouts, retries, circuit breaker, fallbacks | ready |
| 06 | [Virtual keys](concepts/06-virtual-keys.md) | keys for apps; provider secrets only in the gateway | ready |
| 07 | [Rate limits](concepts/07-rate-limits.md) | token buckets per key | ready |
| 08 | [Cost and budgets](concepts/08-cost.md) | price table, spend per key and team | ready |
| 09 | [Caching](concepts/09-caching.md) | exact and semantic caches, and how they go wrong | ready |
| 10 | [Observability](concepts/10-observability.md) | one log line, OpenTelemetry spans, Prometheus metrics | ready |
| 11 | [Guardrails](concepts/11-guardrails.md) | card and email redaction, an injection check, output moderation | ready |
| 12 | [The gateway as a risk](concepts/12-gateway-risk.md) | admin API, size cap, log filter, failure modes | ready |
| 13 | [Running it for real](concepts/13-operations.md) | config reload, readiness, two instances, a wheel | ready |
| 14 | [Capstone: gatey vs LiteLLM](concepts/14-litellm.md) | the same scenarios through both | ready |
| 14a | [Tool calling and MCP: what gatey leaves out](concepts/14a-tool-calling-and-mcp.md) | a tool request straight to Ollama vs through gatey (information only, no gateway code) | ready |

Each chapter is tagged in git (`ch00`, `ch01`, …), so `git checkout ch03` shows the code exactly as that chapter describes it.

## Setup

```bash
# 1. Python tools
curl -LsSf https://astral.sh/uv/install.sh | sh   # if you don't have uv
uv sync

# 2. Local models (for chapters that use real models)
ollama pull llama3.2:3b
ollama pull qwen3.5:4b

# 3. Run the tests (no network, no Ollama needed)
uv run pytest

# 4. Run the gateway and ask it something
uv run gatey serve            # http://localhost:4100
uv run python scripts/ask.py "hello" --model gatey-echo
```

Optional: set `ANTHROPIC_API_KEY` to use the `gatey-claude` alias.
