# 14 · Capstone: gatey vs LiteLLM

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [13 Running it for real](13-operations.md)** · **Next: [14a Tool calling and MCP →](14a-tool-calling-and-mcp.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up |
| --- | --- | --- |
| **LiteLLM** | A widely used open-source LLM gateway (it calls itself the "LiteLLM AI Gateway"). | `ops/litellm.yaml` |
| **Model group** | LiteLLM's name for what gatey calls an alias: one `model_name` with one or more deployments behind it. | `model_name: gatey-small` |
| **Master key** | LiteLLM's admin key. Without a database it is the only key. | `general_settings.master_key` |
| **Cooldown** | LiteLLM's version of an open circuit: a failing deployment is skipped for a while. | `allowed_fails`, `cooldown_time` |
| **Scenario** | One fixed request pattern, sent identically to both gateways. | `examples/ch14/scenarios.py` |
| **Run / docs** | In the comparison table: we ran it and saw the result / we read it in the product's documentation (linked). | section 5 |
| **Build vs buy** | Whether to write and run your own component, or adopt an existing product. | the checklist |

## 1. The idea in one sentence

**Having built every part of a gateway, you can now read any gateway's feature list as a set of design decisions (where state lives, what fails open, what's scoped to whom), and compare products by running the same scenarios through them rather than by comparing feature lists.**

## 2. An analogy: cooking a dish you've learned, then ordering it

After a cooking course, you order the same dish at a restaurant. You don't just taste it, you notice things: they salt it earlier than you were taught; they use a stock you'd have to make for hours; one ingredient on the menu is only available on weekends. You can tell which differences are better technique, which are just different choices, and which depend on a kitchen you don't have.

**Where the analogy breaks:** a restaurant's kitchen is hidden. LiteLLM's is open source and documented, so every claim can be checked, and some of it (this chapter) can be run.

## 3. The generic architecture

```mermaid
flowchart LR
    S[scenarios.py<br/>OpenAI SDK] -->|same 5 scenarios| G[gatey<br/>:4100<br/>ops/gatey.yaml]
    S -->|same 5 scenarios| L[LiteLLM proxy<br/>:4000<br/>ops/litellm.yaml]
    G --> O[(Ollama<br/>llama3.2:3b)]
    L --> O
    G -.-> GS[(SQLite: keys, buckets,<br/>spend, cache)]
    L -.-> LS[(in memory only:<br/>no database configured)]
```

*In words: one script, using the official OpenAI SDK, sends the same five scenarios to each gateway: a plain chat, a stream, a request whose primary deployment fails, a repeated request that can be cached, and a burst. Both gateways call the same local model. gatey keeps its state in its SQLite file; LiteLLM, run without a database, keeps what it can in memory.*

## 4. Real example: LiteLLM, from its own documentation

LiteLLM describes itself like this: "The LiteLLM AI Gateway is a self-hosted server. It gives your applications one OpenAI-compatible endpoint for 100+ LLM providers, MCP tools, and A2A agents." That's chapter 00's definition of a gateway, at much larger scale than gatey's three adapters.

Two statements from its documentation matter most for this comparison, because they decide what can be run here without extra infrastructure:

- **Keys need a database.** Virtual keys (chapter 06), with their spend tracking and per-key limits, have this requirement: "Need a postgres database (e.g. Supabase, Neon, etc)".
- **The simple cache is per process.** The in-memory cache "needs no external infrastructure, and is not shared between workers or replicas, so use it for local development rather than production." Shared caching uses Redis.

gatey made the opposite trade: one SQLite file holds keys, buckets, spend and cache, which is enough for several processes on one machine (chapter 13) and not for several machines. LiteLLM's production setup puts the same state in Postgres and Redis, which works across machines and needs both to be run.

Chapter 12 looked at LiteLLM's published vulnerabilities. They're a reminder that a mature, widely used gateway faces the same risks as the one you built: the key check, the cache, the logs, the admin powers.

Sources: [LiteLLM AI Gateway](https://docs.litellm.ai/docs/simple_proxy) · [LiteLLM: virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys) · [LiteLLM: caching](https://docs.litellm.ai/docs/proxy/caching)

## 5. Tutorial: the same scenarios, both gateways

### LiteLLM's configuration

`ops/litellm.yaml` mirrors the gatey aliases that LiteLLM can serve without a database. Every key in it was checked against LiteLLM's documentation for version 1.113 (load balancing, reliability, caching, virtual keys):

```yaml title="ops/litellm.yaml"
model_list:
  - model_name: gatey-small
    litellm_params: {model: ollama/llama3.2:3b, api_base: "http://localhost:11434", rpm: 4}
  - model_name: gatey-small-cached
    litellm_params: {model: ollama/llama3.2:3b, api_base: "http://localhost:11434"}
  - model_name: gatey-fast            # two deployments, weighted 3:1 like gatey's
    litellm_params: {model: ollama/llama3.2:3b, api_base: "http://localhost:11434", weight: 3}
  - model_name: gatey-fast
    litellm_params: {model: ollama/qwen3.5:4b, api_base: "http://localhost:11434", weight: 1}
  - model_name: gatey-primary-broken  # a model Ollama doesn't have, so every call fails
    litellm_params: {model: ollama/no-such-model, api_base: "http://localhost:11434"}

router_settings:
  routing_strategy: simple-shuffle
  num_retries: 2
  allowed_fails: 3      # cool a deployment down after 3 failures (gatey: breaker_threshold 3)
  cooldown_time: 30     # seconds (gatey: breaker_cooldown_s 30)

litellm_settings:
  fallbacks: [{"gatey-primary-broken": ["gatey-small"]}]
  cache: true
  cache_params: {type: local}   # in-memory: per process, development only (the docs say so)

general_settings:
  master_key: sk-litellm-demo-key   # the proxy's admin key; per-app virtual keys need a Postgres database
```

Reading it with gatey's config in mind:

- `model_name` is an alias; each list entry with the same name is one more deployment behind it, with `weight` for weighted routing (chapter 04).
- `num_retries`, `allowed_fails` and `cooldown_time` are chapter 05's retries and circuit breaker, under different names.
- `fallbacks` is chapter 05's fallback chain, set globally rather than per alias.
- `rpm` on a deployment is a number the router uses to choose between deployments. The run below shows what it is *not*.
- There's no LiteLLM equivalent of gatey's fake provider, so `gatey-primary-broken` points at a model Ollama doesn't have. The failure is different from gatey's (a "model not found" error, rather than gatey's fake 500), and that matters in the fallback row below.

Start it next to gatey (`uvx` downloads and runs LiteLLM without installing it into the project):

```bash
uvx --from 'litellm[proxy]' litellm --config ops/litellm.yaml --port 4000
uv run python examples/ch14/scenarios.py --base-url http://localhost:4100/v1 --key $GATEY_KEY   # gatey, key with --rpm 8
uv run python examples/ch14/scenarios.py --base-url http://localhost:4000/v1 --key sk-litellm-demo-key
```

### The two runs

gatey:

```text
chat           200   3.22s  x-gatey-deployment=ollama/llama3.2:3b x-gatey-attempts=1 x-ratelimit-remaining-requests=7  | 'Protects tent from moisture damage.'
stream         200   0.26s  x-gatey-deployment=ollama/llama3.2:3b x-gatey-attempts=1 x-ratelimit-remaining-requests=6 first-token=0.09s  | 'Adds warmth to sleeping bags.'
fallback       200   0.36s  x-gatey-deployment=ollama/llama3.2:3b x-gatey-attempts=4 x-ratelimit-remaining-requests=5  | 'Emergency shelter in wilderness situatio'
repeat #1      200   0.92s  x-gatey-deployment=ollama/llama3.2:3b x-gatey-attempts=1 x-gatey-cache=miss x-ratelimit-remaining-requests=4  | 'A tent vestibule is a covered area attac'
repeat #2      200   0.01s  x-gatey-deployment=cache x-gatey-attempts=0 x-gatey-cache=hit x-ratelimit-remaining-requests=3  | 'A tent vestibule is a covered area attac'
burst x6       200 200 200 429 429 429   0.00s  (6 more requests to gatey-small, as fast as possible)
```

LiteLLM:

```text
chat           200   1.05s  x-ratelimit-remaining-requests=3 x-litellm-model-api-base=http://localhost:11434 x-litellm-attempted-retries=0 x-litellm-attempted-fallbacks=0 x-litellm-model-id=d522ab4bd98b…  | 'Protects tent from moisture damage.'
stream         200   0.50s  x-ratelimit-remaining-requests=2 x-litellm-model-api-base=http://localhost:11434 x-litellm-attempted-retries=0 x-litellm-attempted-fallbacks=0 x-litellm-model-id=d522ab4bd98b… first-token=0.43s  | 'Provides extra warmth in sleeping.'
fallback       200   0.55s  x-ratelimit-remaining-requests=1 x-litellm-model-api-base=http://localhost:11434 x-litellm-attempted-retries=0 x-litellm-attempted-fallbacks=1 x-litellm-model-id=d522ab4bd98b…  | 'Emergency shelter in extreme weather.'
repeat #1      200   1.21s  x-litellm-model-api-base=http://localhost:11434 x-litellm-attempted-retries=0 x-litellm-attempted-fallbacks=0 x-litellm-model-id=50699b814d03…  | 'A tent vestibule is a covered area attac'
repeat #2      200   0.08s  x-litellm-model-api-base=http://localhost:11434 x-litellm-attempted-retries=0 x-litellm-attempted-fallbacks=0 x-litellm-cache-key=bed71cf7b629… x-litellm-model-id=50699b814d03…  | 'A tent vestibule is a covered area attac'
burst x6       200 200 200 200 200 200   0.00s  (6 more requests to gatey-small, as fast as possible)
```

Each was run once, so read the timings as "roughly", not as a benchmark. Scenario by scenario:

1. **Chat.** Both answered, with the same words (temperature 0, same model). gatey's 3.22 s was the first request of the session, and most likely included Ollama loading the model; LiteLLM ran second, with the model already loaded. First-request timings don't compare.
2. **Stream.** Both stream. The first token arrived after 0.09 s through gatey and 0.43 s through LiteLLM; one run each isn't enough to say more than "both are well under a second".
3. **Fallback.** Both answered from `gatey-small`, but their headers show different paths, because the failures differ. gatey's primary returned 500s: it retried twice, the third failure opened the circuit, and it fell back (`attempts=4`, as in chapter 10's trace). LiteLLM's primary doesn't exist: that isn't worth retrying, so it fell back at once (`attempted-retries=0`, `attempted-fallbacks=1`). Both behave as chapter 05 argued a gateway should: retry what might recover, don't retry what can't.
4. **Repeat.** Both cached the answer: the second identical request came back in 0.01 s from gatey and 0.08 s from LiteLLM, with the same text. gatey's cache entry belongs to the calling key's team (chapter 09) and lives in the state file. LiteLLM's `local` cache lives in that one process's memory.
5. **Burst.** The biggest difference. gatey's key had a limit of 8 requests a minute; 5 were used, so 3 more succeeded and 3 got `429`. LiteLLM let all 6 through. Its `x-ratelimit-remaining-requests` header counted down from the deployment's `rpm: 4` (3, 2, 1), but that `rpm` is something the router uses to choose between deployments, not a limit on callers. In LiteLLM, per-caller limits belong to virtual keys, and virtual keys need Postgres.

### The comparison table

Every row says how we know: **run** (in this chapter, or the gatey chapter named) or **docs** (LiteLLM's documentation, linked; not run here).

| Capability | gatey | LiteLLM |
| --- | --- | --- |
| OpenAI-compatible chat and streaming | run (ch01, ch03; above) | run (above) |
| Providers | 3 adapters: fake, Ollama, Anthropic (ch02) | "100+ LLM providers" ([docs](https://docs.litellm.ai/docs/simple_proxy)) |
| Retries, fallbacks | run (ch05; above) | run (above) |
| Circuit breaker / cooldown | run (ch05, ch10) | docs: `allowed_fails`, `cooldown_time` ([reliability](https://docs.litellm.ai/docs/proxy/reliability)) |
| Weighted routing | run (ch04) | docs: `weight` ([routing](https://docs.litellm.ai/docs/routing)) |
| Exact cache | run (ch09; above), shared by processes on one host | run (above), in-memory per process; Redis to share ([caching](https://docs.litellm.ai/docs/proxy/caching)) |
| Semantic cache | run (ch09), local embedding model | docs: Redis, Valkey or Qdrant semantic caches ([caching](https://docs.litellm.ai/docs/proxy/caching)) |
| Per-app keys, per-key limits, budgets, spend | run (ch06–08), SQLite | docs: virtual keys, which need Postgres ([virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys)) |
| Per-caller rate limit without a database | run (above): enforced | run (above): not enforced; deployment `rpm` steers routing |
| Guardrails | run (ch11): built in (redaction, injection flag, Llama Guard) | docs: a `guardrails` section that plugs in guardrail providers, with `pre_call` / `post_call` modes ([guardrails](https://docs.litellm.ai/docs/proxy/guardrails/quick_start)) |
| Metrics | run (ch10): `/metrics` | docs: "LiteLLM Exposes a /metrics endpoint for Prometheus to Poll" ([prometheus](https://docs.litellm.ai/docs/proxy/prometheus)) |
| Traces | run (ch10): OpenTelemetry spans | docs: OpenTelemetry integration ([opentelemetry](https://docs.litellm.ai/docs/observability/opentelemetry_integration)) |
| Liveness / readiness | run (ch13): `/healthz`, `/readyz` | docs: `/health/liveliness`, `/health/readiness` ([health](https://docs.litellm.ai/docs/proxy/health)) |
| Config reload without restart | run (ch13) | not checked |
| Admin UI, SSO, teams, users | none | docs: part of the virtual-keys setup, with a database ([virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys)) |

The pattern: on the request path (routing, retries, fallbacks, caching), both do the same things under different names. The differences are in state: everything that has to remember callers (keys, limits, spend) needs somewhere to keep it, and LiteLLM's answer is a database you run, where gatey's is a file next to it.

### Build or buy: a checklist

Having built one, these are the questions that decide whether to run your own:

1. **How many providers do you need, and how fast do they change?** gatey has three adapters. Each new provider is chapter 02 again, plus keeping up with its API changes. A product with a hundred adapters is doing that work for you.
2. **Where will state live?** One host with a SQLite file is simple. Several hosts mean Redis and Postgres either way; if you'll run those anyway, a product that already uses them costs you less.
3. **Who answers for security?** Chapter 12's CVEs were found and fixed in public, by many people. A home-made gateway's bugs are found by you, or by an attacker.
4. **Which decisions do you need to control?** gatey's choices (fail closed on moderation, no key ids in metric labels, cache scoped per team, content capture off) are each a line of code you own. In a product, check that the same decision is made, and configurable if it matters to you.
5. **How much do you need to understand it?** You now know what each part does and how it fails. That's what lets you configure a product well, read its incident reports, and notice when its defaults don't fit you. That knowledge is the point of this course, whichever you choose.

### The wider market

LiteLLM is one of many. A few others, described only as their own pages describe them:

- **Portkey**: its docs list gateway features including "Cache (Simple & Semantic)", "Fallbacks" and "Circuit Breaker", and its open-source gateway runs locally "with a single command: npx @portkey-ai/gateway". ([docs](https://portkey.ai/docs/product/ai-gateway))
- **Kong AI Gateway**: AI features on Kong's API gateway; "AI Gateway is managed through Konnect. Data plane nodes run in your environment (self-hosted, cloud, or Kubernetes)". ([docs](https://developer.konghq.com/ai-gateway/))
- **Cloudflare AI Gateway**: "Cloudflare's AI Gateway allows you to gain visibility and control over your AI apps." ([docs](https://developers.cloudflare.com/ai-gateway/))
- **OpenRouter**: a hosted service offering a "unified API for hundreds of AI models". ([quickstart](https://openrouter.ai/docs/quickstart))

## Self-check

1. In the burst, why did LiteLLM let all six requests through when `gatey-small` has `rpm: 4`?
2. Why did gatey make 4 attempts in the fallback scenario, but LiteLLM 0 retries?
3. Why aren't the "chat" latencies (3.22 s vs 1.05 s) evidence that LiteLLM is faster?
4. What would you have to run to give LiteLLM per-app keys with budgets, and what does gatey use instead?
5. Name one decision gatey makes that you'd check a product makes the same way before adopting it, and say why.

<details><summary>Answers</summary>

1. That `rpm` is an input to LiteLLM's router for choosing between deployments, not a limit on callers. Per-caller limits come with virtual keys, which need a database.
2. The failures were different. gatey's primary returned 500s, which might be temporary, so it retried until the circuit opened. LiteLLM's primary model doesn't exist, which retrying can't fix, so it went straight to the fallback.
3. One run each, and gatey's was the first request of the session, which most likely included the model loading. A fair comparison needs warm-up and many runs.
4. Postgres (and Redis to share caches and counters across instances). gatey uses one SQLite file.
5. For example: whether the cache is scoped per team or key, because a shared cache can serve one customer's answers to another (ch09, CVE-2026-89032). Others: whether moderation fails closed; whether keys can ever appear in logs.

</details>

## Key terms

- **Same scenarios, both gateways**: compare by running, not by reading feature lists.
- **Request path**: routing, retries, fallbacks, caching are the same ideas under different names.
- **State**: the real difference: a file next to the gateway, or a database you run.
- **Build vs buy**: decided by providers, state, security ownership, and which decisions you need to control.

## Sources

- LiteLLM AI Gateway: <https://docs.litellm.ai/docs/simple_proxy>
- LiteLLM: virtual keys: <https://docs.litellm.ai/docs/proxy/virtual_keys>
- LiteLLM: caching: <https://docs.litellm.ai/docs/proxy/caching>
- LiteLLM: reliability (fallbacks, cooldowns): <https://docs.litellm.ai/docs/proxy/reliability>
- LiteLLM: routing: <https://docs.litellm.ai/docs/routing>
- LiteLLM: load balancing: <https://docs.litellm.ai/docs/proxy/load_balancing>
- LiteLLM: guardrails quick start: <https://docs.litellm.ai/docs/proxy/guardrails/quick_start>
- LiteLLM: Prometheus metrics: <https://docs.litellm.ai/docs/proxy/prometheus>
- LiteLLM: OpenTelemetry: <https://docs.litellm.ai/docs/observability/opentelemetry_integration>
- LiteLLM: health checks: <https://docs.litellm.ai/docs/proxy/health>
- Portkey AI Gateway: <https://portkey.ai/docs/product/ai-gateway>
- Kong AI Gateway: <https://developer.konghq.com/ai-gateway/>
- Cloudflare AI Gateway: <https://developers.cloudflare.com/ai-gateway/>
- OpenRouter quickstart: <https://openrouter.ai/docs/quickstart>
