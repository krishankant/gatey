# gatey Plan 1 (foundation + chapters 00–05) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the core of the gatey lab, an OpenAI-compatible gateway with provider adapters, streaming, routing and reliability, and write chapters 00–05 that teach it.

**Architecture:** A FastAPI app (`create_app(config, providers)`) exposes `/v1/chat/completions` and `/v1/models`. Requests are parsed into one internal type (`ChatRequest`), and a `Dispatcher` resolves the model alias to deployments through a `Router`. Each call runs under retry, circuit-breaker and fallback rules, using a `Provider` adapter (fake, ollama, anthropic) that translates to and from the internal type. Streaming is the same path, yielding `StreamChunk`s that `streaming.py` encodes as OpenAI-style SSE.

**Tech Stack:** Python ≥3.12 (uv), FastAPI, uvicorn, httpx, Pydantic v2, PyYAML, openai SDK (client script only), pytest + anyio.

**Spec:** `docs/superpowers/specs/2026-12-14-gatey-course-design.md`

**Later plans:** Plan 2 = ch06–09 (keys, limits, cost, caching), Plan 3 = ch10–14 (observability, guardrails, risk, operations, LiteLLM capstone). Each is written after the previous one ships, against the real code.

## Global Constraints

- Runs offline on a laptop: **no Docker, no Redis, no paid key** needed for any test or tutorial. State (when it arrives in Plan 2) goes in SQLite under `var/`.
- `requires-python = ">=3.12"`; managed with uv; every dependency the code imports is declared in `pyproject.toml` in the same task that first imports it.
- The OpenAI wire format is the public contract: request/response/error/SSE shapes follow the OpenAI Chat Completions API. Errors are always `{"error": {"message": str, "type": str, "code": str | null}}`.
- Default test run (`uv run pytest`) needs no network. Tests that need Ollama are marked `@pytest.mark.live` and deselected by default (`addopts = "-m 'not live'"`), and run with `uv run pytest -m live`. A deselected live test is never counted as a RED.
- Chapter format (spec, "Format"): Words you'll meet → idea in one sentence → analogy (+ where it breaks) → generic Mermaid diagram with an "In words:" caption → real sourced example → tutorial with real output and one walked-through case → self-check, Key terms, Sources. Plain language; code explained with "in plain words" notes.
- Never invent incidents or numbers; every link is checked with `curl -sI -L` (2xx/3xx) before commit; secondary-source details are labelled; unmeasured numbers are marked *illustrative*.
- Light runs: each chapter's shown output comes from running that chapter's new example plus a few basic ones; never re-run whole suites live.
- Each chapter ends with a commit and an annotated tag `chNN` on `main`. Tags are snapshots and are never moved after creation. `tools/check_listings.py concepts/NN-*.md chNN` must print `OK`.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nothing is pushed to a remote until the user asks.

## Review Focus

1. **Unknown or misspelled model alias** → `404` with `code: "model_not_found"` and the list of valid aliases in the message, never a 500. (Task 2)
2. **A stream that fails after the first chunk was sent** → the gateway emits one SSE error event and ends **without** `[DONE]`. It must **not** retry or fall back mid-stream, because that would duplicate text the client already has. Retries and fallbacks apply only before the first chunk. (Tasks 4, 6)
3. **Client disconnects mid-stream** → the upstream stream is closed (`aclose()` is called), so the gateway does not keep consuming and paying for tokens nobody reads. (Task 4)
4. **Ollama not running, or the anthropic key not set** → `503` with a message that names the provider and the fix ("start Ollama", "set ANTHROPIC_API_KEY"), not a traceback. Config loading still succeeds when a key is missing. (Tasks 3, 2)
5. **A broken config** (an alias pointing at an undefined provider, all weights zero, a fallback naming an unknown alias, a fallback cycle) → `load_config` raises `ConfigError` naming the alias at startup, not at the first request. The rule belongs to the data, so `Router` and `Dispatcher` also never assume an unvalidated config: both are built only from a `Config` returned by `load_config`. (Tasks 2, 5, 6)
6. **Upstream `Retry-After` larger than the backoff cap** → the wait is capped at `backoff_cap_s`, and a value above the cap means "don't retry this deployment, go to fallback". (Task 6)

---

### Task 1: Project skeleton, internal types, fake provider

**Files:**
- Create: `pyproject.toml`, `README.md` (stub: one paragraph + "Plan 1 in progress"), `.gitignore` (`var/`, `.venv/`, `__pycache__/`), `gatey/__init__.py`, `gatey/types.py`, `gatey/errors.py`, `gatey/providers/__init__.py`, `gatey/providers/base.py`, `gatey/providers/fake.py`, `tools/check_listings.py` (copy of agentbook's, with its docstring paths changed to `concepts/`)
- Test: `tests/test_fake_provider.py`, `tests/test_types.py`

**Interfaces:**
- Produces (`gatey/types.py`, Pydantic v2):
  - `Message(role: Literal["system","user","assistant"], content: str)`
  - `ChatRequest(model: str, messages: list[Message], stream: bool = False, temperature: float | None = None, max_tokens: int | None = None)`, with `model_config = ConfigDict(extra="ignore")`
  - `Usage(prompt_tokens: int, completion_tokens: int)` with property `total_tokens`
  - `ChatResponse(content: str, finish_reason: str, usage: Usage)`
  - `StreamChunk(delta: str = "", finish_reason: str | None = None, usage: Usage | None = None)`
  - `to_openai(resp: ChatResponse, *, alias: str, response_id: str, created: int) -> dict` (the `chat.completion` object; `model` = the alias the client asked for)
- Produces (`gatey/errors.py`): `ProviderError(Exception)` with fields `status: int, message: str, retryable: bool, retry_after: float | None = None`; subclasses `ProviderTimeout` (status 504, retryable) and `ProviderUnavailable` (status 503, retryable); `ConfigError(Exception)`; `GatewayHTTPError(status: int, message: str, type: str, code: str | None)` with `.body() -> dict`.
- Produces (`gatey/providers/base.py`): `class Provider(Protocol)`: `name: str`; `async def complete(self, req: ChatRequest, model: str) -> ChatResponse`; `def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]`.
- Produces (`gatey/providers/fake.py`): `FakeProvider(name: str = "fake", slow_s: float = 3.0)`. The `model` argument selects the behaviour: `echo` (default) replies `"fake reply to: " + <last user message>`; `slow` does the same after `slow_s`; `error500` raises `ProviderError(500, …, retryable=True)`; `rate429` raises `ProviderError(429, …, retryable=True, retry_after=1.0)`; `timeout` sleeps forever; `garbage` returns 200 with content `"�" * 20`; `stream_cut` streams two chunks and then raises `ProviderError(502, "stream cut", retryable=False)`. Token counts = whitespace word counts. The stream splits the reply on spaces, one word per chunk, and the last chunk carries `finish_reason="stop"` and `usage`.

- [ ] **Step 1:** `pyproject.toml` (shippy's as template, `name = "gatey"`, package `gatey`): dependencies `fastapi>=0.165`, `uvicorn>=0.55`, `httpx>=0.29`, `pydantic>=2.12`, `pyyaml>=6`, `openai>=3.65`; dev group `pytest>=9.2`, `anyio>=4.12`; `[project.scripts] gatey = "gatey.cli:main"`; pytest `testpaths=["tests"]`, `markers=["live: needs a running Ollama"]`, `addopts="-m 'not live'"`. Run `uv sync` → succeeds. (Lower any version floor uv can't resolve to the latest released version and note it in the commit.)
- [ ] **Step 2: Failing tests.** `tests/test_fake_provider.py` (`@pytest.mark.anyio`):
  - `test_echo_replies_and_counts_words`: `complete(req("hi there"), "echo")` → `content == "fake reply to: hi there"`, `usage.prompt_tokens == 2`, `usage.completion_tokens == 5`.
  - `test_error500_is_retryable`: raises `ProviderError` with `status == 500`, `retryable is True`.
  - `test_rate429_has_retry_after`: `status == 429`, `retry_after == 1.0`.
  - `test_stream_echo_ends_with_stop_and_usage`: `"".join(deltas)` equals the echo reply joined as in Step 3; last chunk `finish_reason == "stop"` and `usage` set.
  - `test_stream_cut_raises_after_two_chunks`: exactly 2 chunks are received, then `ProviderError(status=502)`.
  - `test_slow_waits`: `FakeProvider(slow_s=0.05)`; elapsed ≥ 0.05.
  - `tests/test_types.py::test_to_openai_shape`: keys `id, object == "chat.completion", created, model (== alias), choices[0].message.{role: "assistant", content}, choices[0].finish_reason, usage.{prompt_tokens, completion_tokens, total_tokens}`. Also `ChatRequest` ignores unknown fields (`{"model":"x","messages":[],"top_p":1}` parses).
- [ ] **Step 3:** Run `uv run pytest` → FAIL (import errors). Implement the types, errors, the base Protocol and `FakeProvider`. Streamed words are the reply split on `" "`, with the separating space added at the start of each delta after the first, so that joining the deltas reproduces the reply exactly.
- [ ] **Step 4:** `uv run pytest` → all pass.
- [ ] **Step 5:** Commit `feat: internal types, errors and the fake provider`.

### Task 2: Config loader and the pass-through app (non-streaming)

**Files:**
- Create: `gatey/config.py`, `gatey/app.py`, `gatey/cli.py`, `ops/gatey.yaml`, `scripts/ask.py`
- Test: `tests/test_config.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: Task 1 types, errors, `FakeProvider`.
- Produces (`gatey/config.py`):
  - `ProviderConfig(type: Literal["fake","ollama","anthropic"], base_url: str | None = None, api_key_env: str | None = None)`
  - `Deployment(provider: str, model: str, weight: float = 1.0, price_in: float = 0.0, price_out: float = 0.0)` (prices are USD per 1M tokens, unused until Task 5 and Plan 2)
  - `ModelAlias(strategy: Literal["weighted","cheapest","fastest"] = "weighted", deployments: list[Deployment], fallbacks: list[str] = [])`
  - `Reliability(timeout_s: float = 30, max_retries: int = 2, backoff_base_s: float = 0.5, backoff_cap_s: float = 8, breaker_threshold: int = 3, breaker_cooldown_s: float = 30)`
  - `Config(providers: dict[str, ProviderConfig], models: dict[str, ModelAlias], reliability: Reliability = Reliability())`
  - `load_config(path: str | Path) -> Config`: raises `ConfigError` (message names the alias) for an unknown provider in a deployment, an empty `deployments`, all weights ≤ 0, a fallback naming an unknown alias, and a fallback cycle (A→B→A).
  - `build_providers(config: Config, env: Mapping[str, str] = os.environ) -> dict[str, Provider]`: a provider whose `api_key_env` is unset in `env` is **left out**, not an error.
- Produces (`gatey/app.py`): `create_app(config: Config, providers: dict[str, Provider]) -> FastAPI` with routes `GET /healthz` → `{"status":"ok"}`, `GET /v1/models` → `{"object":"list","data":[{"id": alias, "object":"model", "owned_by":"gatey"}]}` (sorted), and `POST /v1/chat/completions`. In this task the handler calls the **first** deployment of the alias directly; Task 6 replaces that one call with `Dispatcher`.
- Error mapping (used here and by Task 6): `ProviderError` → its `status` (429 adds a `Retry-After` header), `ProviderTimeout` → 504, a request body that fails validation → 400 `invalid_request_error` (override FastAPI's 422 handler), an unknown alias → 404 `model_not_found` (message lists the valid aliases), a deployment whose provider was left out → 503 with message `"provider '<name>' is not configured: set <ENV_VAR>"`.
- `gatey serve [--config ops/gatey.yaml] [--port 4100]` runs uvicorn.
- `scripts/ask.py "<question>" [--model gatey-echo] [--stream]` uses `openai.OpenAI(base_url="http://localhost:4100/v1", api_key="unused")`.

- [ ] **Step 1: Failing tests.** `test_config.py`: one test per `ConfigError` case above (assert the alias name appears in `str(err)`); `test_missing_key_provider_left_out` (`build_providers(cfg, env={})` has no `"anthropic"` key); `test_repo_config_loads` (`load_config("ops/gatey.yaml")` succeeds). `test_app.py` (FastAPI `TestClient`, config built in-test with aliases `gatey-echo`→fake/echo, `gatey-broken`→fake/error500, `gatey-claude`→anthropic/claude-haiku-4-5):
  - `test_chat_echo_openai_shape`: 200, `choices[0].message.content == "fake reply to: hi"`, `model == "gatey-echo"`.
  - `test_openai_sdk_works_unchanged`: an `openai.OpenAI` client with `http_client=httpx.Client(transport=<the app via TestClient's transport>)` gets the same content. This is the chapter-01 proof.
  - `test_unknown_alias_404`: `error.code == "model_not_found"` and `"gatey-echo"` appears in the message.
  - `test_bad_body_400`: posting `{"model":"gatey-echo"}` (no messages) → 400, `error.type == "invalid_request_error"`.
  - `test_provider_500_maps_to_500_error_body`; `test_missing_provider_503_names_env_var`.
  - `test_models_lists_aliases`; `test_healthz`.
- [ ] **Step 2:** `uv run pytest` → the new tests fail. Implement. `ops/gatey.yaml` gets providers `fake`, `ollama` (`http://localhost:11434`) and `anthropic` (`api_key_env: ANTHROPIC_API_KEY`); aliases `gatey-echo`, `gatey-slow`, `gatey-broken` (fake/error500), `gatey-small` (ollama `llama3.2:3b`) and `gatey-claude` (anthropic `claude-haiku-4-5`). Verify that model id against the Anthropic models docs page at implementation time and use the current one.
- [ ] **Step 3:** `uv run pytest` → pass. Smoke test: `uv run gatey serve &`, then `uv run python scripts/ask.py hi --model gatey-echo` prints `fake reply to: hi`. Stop the server.
- [ ] **Step 4:** Commit `feat: config loader and OpenAI-compatible pass-through`.

### Task 3: Ollama and Anthropic adapters

**Files:**
- Create: `gatey/providers/ollama.py`, `gatey/providers/anthropic.py`, `tests/fixtures/anthropic/message.json`, `tests/fixtures/anthropic/stream.txt`, `tests/fixtures/ollama/chat.json`, `tests/fixtures/ollama/stream.ndjson`
- Modify: `gatey/config.py` (`build_providers` constructs them)
- Test: `tests/test_ollama.py`, `tests/test_anthropic.py`

**Interfaces:**
- Consumes: Task 1 `Provider`, types and errors.
- Produces: `OllamaProvider(base_url: str, client: httpx.AsyncClient | None = None, name="ollama")` calls the **native** `POST /api/chat` (`stream` true/false); `prompt_eval_count`/`eval_count` → `Usage`; `done_reason` → `finish_reason`; streaming reads NDJSON lines. `AnthropicProvider(api_key: str, base_url: str = "https://api.anthropic.com", client: httpx.AsyncClient | None = None, name="anthropic")` calls `POST /v1/messages` with headers `x-api-key` and `anthropic-version: 2023-06-01`. Translation: `system` messages are joined into the top-level `system` field; `max_tokens` defaults to 1024 when the request omits it; text content blocks are concatenated; `stop_reason` `end_turn`→`stop` and `max_tokens`→`length`; `usage.input_tokens/output_tokens` → `Usage`. Streaming parses SSE events: `content_block_delta` (`text_delta`) → delta, `message_delta` → finish_reason and output usage, `message_start` → input usage.
- Error translation (both providers): `httpx.ConnectError` → `ProviderUnavailable("ollama is not reachable at <url>: start it with `ollama serve`")` (anthropic: same with its URL); `httpx.TimeoutException` → `ProviderTimeout`; HTTP 429/529 → retryable `ProviderError` (Anthropic 529 = overloaded) with `retry_after` taken from the `retry-after` header when present; other 5xx → retryable; 4xx → non-retryable, with the upstream message passed through. Ollama 404 "model not found" → message includes `ollama pull <model>`.

- [ ] **Step 1: Fixtures.** Build the Anthropic fixtures from the example request/response and streaming event sequence on the current Anthropic Messages API docs pages (fetch them; record the URLs in a top-line comment of `stream.txt` and in a `"_source"` key of `message.json`). Build the Ollama fixtures from a real local run: `curl localhost:11434/api/chat -d '{"model":"llama3.2:3b","messages":[{"role":"user","content":"Say hi"}],"stream":false}'`, and the same with `stream:true` for the NDJSON. Check the fixtures replay: Step 3's tests must parse every line of each recording, and any unparsed line is a defect in the fixture or the adapter.
- [ ] **Step 2: Failing tests** (`httpx.MockTransport` serving the fixtures, plus recording the outgoing request):
  - `test_anthropic_request_translation`: a request with system + user → the sent JSON has top-level `system`, `messages` without the system message, `max_tokens == 1024`, and the `anthropic-version` header is set.
  - `test_anthropic_response_translation`: content, `finish_reason == "stop"`, usage from the fixture.
  - `test_anthropic_stream_translation`: the joined deltas equal the fixture's text; the last chunk carries the finish_reason and usage.
  - `test_anthropic_529_retryable_with_retry_after`.
  - `test_ollama_response_and_stream_translation` (from the fixtures), `test_ollama_unreachable_is_503_with_hint` (MockTransport raises `httpx.ConnectError`; message contains `ollama serve`), `test_ollama_model_missing_hint` (404 body → message contains `ollama pull`).
  - `@pytest.mark.live test_ollama_live_roundtrip` (llama3.2:3b, non-empty content).
- [ ] **Step 3:** Run → FAIL. Implement both adapters. Run `uv run pytest` → pass; `uv run pytest -m live` → pass with Ollama running.
- [ ] **Step 4:** Commit `feat: ollama and anthropic provider adapters`.

### Task 4: Streaming through the gateway

**Files:**
- Create: `gatey/streaming.py`
- Modify: `gatey/app.py` (`stream: true` path)
- Test: `tests/test_streaming.py`

**Interfaces:**
- Consumes: `Provider.stream`, `StreamChunk`.
- Produces: `async def sse_events(chunks: AsyncIterator[StreamChunk], *, alias: str, response_id: str, created: int) -> AsyncIterator[bytes]`. Each chunk becomes `data: {chat.completion.chunk JSON}\n\n` (`choices[0].delta.content`; the first event also carries `delta.role = "assistant"`; `finish_reason` on the last). A final usage-only chunk is sent when the client asked for `stream_options.include_usage`. Add `stream_options: dict | None = None` to `ChatRequest`. Normal end: `data: [DONE]\n\n`. If a `ProviderError` is raised **after** the first event: one `data: {"error": {...}}\n\n`, then the stream ends with no `[DONE]`. If it is raised **before** the first event, it propagates, so the app returns a normal HTTP error (Task 6 relies on this to fall back). The iterator always calls `aclose()` on the upstream in a `finally`.
- The app returns `StreamingResponse(media_type="text/event-stream")`. It pulls the first chunk before creating the response, so pre-first-chunk errors become HTTP errors.

- [ ] **Step 1: Failing tests:** `test_stream_echo_sse_and_done` (the joined `delta.content` equals the echo reply; the last line is `data: [DONE]`); `test_openai_sdk_stream` (the SDK with `stream=True` reassembles the same text); `test_stream_cut_emits_error_event_without_done`; `test_error_before_first_chunk_is_http_error` (alias → fake/error500 with `stream: true` → HTTP 500 JSON, not SSE); `test_include_usage_chunk`; `test_upstream_closed_when_consumer_stops` (a test-only provider whose generator records `GeneratorExit`/`aclose`; consume one event from `sse_events` and call its `aclose()` → the upstream was closed).
- [ ] **Step 2:** Run → FAIL. Implement. Run → pass. Live smoke test: `scripts/ask.py "count to five" --model gatey-small --stream` shows text arriving progressively (keep this terminal output for ch03).
- [ ] **Step 3:** Commit `feat: OpenAI-style SSE streaming with safe mid-stream failure`.

### Task 5: Router: aliases, weighted balancing, cheapest and fastest

**Files:**
- Create: `gatey/router.py`
- Test: `tests/test_router.py`

**Interfaces:**
- Consumes: `Config`, `ModelAlias`, `Deployment` (Task 2).
- Produces: `Router(config: Config, rng: random.Random | None = None)` with `ordered(alias: str) -> list[Deployment]`: the alias's deployments in try-order. `weighted` draws the first deployment by weight, then the rest in descending weight. `cheapest` sorts by `price_in + price_out` ascending, ties keep config order. `fastest` sorts by EWMA latency ascending, with never-seen deployments first. Also `record_latency(dep: Deployment, seconds: float) -> None` (EWMA, `alpha = 0.3`) and `latency(dep) -> float | None`. It raises `KeyError` for an unknown alias; the app already maps that to 404.

- [ ] **Step 1: Failing tests:** `test_weighted_ratio` (weights 3:1, `rng=Random(7)`, 4,000 draws → the first-choice share of A within 0.72–0.78); `test_weighted_zero_weight_never_first`; `test_cheapest_order`; `test_fastest_prefers_unseen_then_lowest_ewma`; `test_ewma_math` (record 1.0 then 2.0 → `1.0*0.7 + 2.0*0.3 = 1.3`).
- [ ] **Step 2:** Run → FAIL. Implement. Run → pass. Add alias `gatey-fast` to `ops/gatey.yaml`: weighted over ollama `llama3.2:3b` (weight 3) and `qwen3.5:4b` (weight 1) for the ch04 tutorial.
- [ ] **Step 3:** Commit `feat: router with weighted, cheapest and fastest strategies`.

### Task 6: Reliability: timeouts, retries, circuit breaker, fallbacks (the Dispatcher)

**Files:**
- Create: `gatey/reliability.py`, `gatey/dispatch.py`
- Modify: `gatey/app.py` (both paths call `Dispatcher`; responses carry the headers `x-gatey-deployment: <provider>/<model>` and `x-gatey-attempts: <n>`)
- Test: `tests/test_reliability.py`, `tests/test_dispatch.py`

**Interfaces:**
- Consumes: `Router.ordered`, `Router.record_latency`, `Provider`, `Reliability`, errors.
- Produces (`reliability.py`):
  - `backoff_delay(attempt: int, base: float, cap: float, rng: random.Random) -> float` = `rng.uniform(0, min(cap, base * 2**attempt))` (full jitter, as in the AWS Builders' Library article; cite it in ch05).
  - `CircuitBreaker(threshold: int, cooldown_s: float, clock: Callable[[], float] = time.monotonic)` with `allow() -> bool`, `record_success()`, `record_failure()` and `state -> Literal["closed","open","half_open"]`. It opens after `threshold` consecutive failures, becomes half_open once `cooldown_s` has passed (allowing exactly one trial call), and closes on success or re-opens on failure.
- Produces (`dispatch.py`): `Dispatcher(config, providers, router, rng=None, sleep=asyncio.sleep, clock=time.monotonic)`. It keeps one breaker per `provider/model`.
  - `async complete(req) -> tuple[ChatResponse, Deployment, int]` (the int is total attempts).
  - `async open_stream(req) -> tuple[AsyncIterator[StreamChunk], Deployment, int]`: retries and fallbacks cover only obtaining the **first** chunk; the returned iterator yields that chunk, then the rest, with no further retry.
  - Algorithm: for the alias and then each fallback alias in order, for each deployment in `router.ordered(alias)`: skip it if its breaker doesn't allow. Otherwise try up to `1 + max_retries` times, each call wrapped in `asyncio.wait_for(timeout_s)` (a timeout counts as `ProviderTimeout`). On a retryable error, sleep `max(backoff_delay(...), retry_after or 0)`; if `retry_after > backoff_cap_s`, stop retrying this deployment. On a non-retryable error, move to the next deployment. Record breaker success/failure and latency. If everything fails, raise the **last** error, or `ProviderUnavailable("all deployments for <alias> are unavailable (circuit open)")` if nothing was tried. A provider left out by `build_providers` counts as non-retryable, with the 503 message from Task 2.

- [ ] **Step 1: Failing tests** (`sleep` records its delays instead of sleeping; `clock` is a mutable fake; providers are `FakeProvider` plus a test `ScriptedProvider(outcomes: list[Exception | ChatResponse])`):
  - `test_backoff_full_jitter_bounds` (attempt 3, base 0.5, cap 8 → every value in [0, 4]; attempt 10 → ≤ 8).
  - `test_breaker_opens_half_opens_closes` and `test_breaker_half_open_failure_reopens`.
  - `test_retry_then_success` (scripted 500, 500, ok → content ok, attempts 3, two recorded sleeps).
  - `test_non_retryable_skips_to_next_deployment` (a 400 on dep A → dep B answers, attempts 2, no sleep).
  - `test_fallback_alias_used_when_all_fail` (alias `gatey-broken` with fallbacks `[gatey-echo]` → echo content, deployment `fake/echo`).
  - `test_timeout_counts_as_failure` (fake `timeout` model, `timeout_s=0.05`).
  - `test_retry_after_honoured_and_capped` (scripted 429 with `retry_after=2` → recorded sleep ≥ 2; `retry_after=60` with cap 8 → no sleep, moves to fallback).
  - `test_open_breaker_skips_deployment` and `test_all_open_raises_unavailable`.
  - `test_stream_no_retry_after_first_chunk` (`stream_cut` behind an alias that has a fallback → the client gets the error event and the fallback is **not** called).
  - `test_stream_falls_back_before_first_chunk` (error500 primary, echo fallback → a full echo stream).
  - `test_app_headers` (`x-gatey-deployment` and `x-gatey-attempts` are present).
- [ ] **Step 2:** Run → FAIL. Implement. Run the full `uv run pytest` → pass. Add `fallbacks: [gatey-echo]` to `gatey-small` in `ops/gatey.yaml`, and add `gatey-primary-broken` (fake/error500, fallbacks `[gatey-small]`) for the ch05 tutorial.
- [ ] **Step 3:** Commit `feat: retries with jitter, circuit breaker and fallback chains`.

### Task 7: Chapters 00–02 (why a gateway, pass-through, adapters)

**Files:**
- Create: `concepts/00-why-a-gateway.md`, `concepts/01-pass-through.md`, `concepts/02-adapters.md`, `examples/ch00/app_a.py`, `examples/ch00/app_b.py` (two ~25-line apps, each calling Ollama directly with its own model choice and retry code: the "before" picture), `COURSE_PLAN.md` (shippy's structure: ideas in plain words, the chapter table for 00–14 with 06–14 marked "coming", setup, sources), and a full `README.md`
- Test: none new (prose); verification is by running the tutorials

Steps, per chapter, in order 00 → 01 → 02:
- [ ] **Step 1: Research the real example.** Candidates: ch00, a published provider outage postmortem (e.g. OpenAI's December 2024 API outage write-up on status.openai.com); ch01, Ollama's and vLLM's OpenAI-compatibility docs, showing the API became a de facto standard; ch02, Anthropic's documented differences from the OpenAI format (the system prompt, required `max_tokens`, content blocks). Fetch each source, summarise only what it says, and `curl -sI -L` every link.
- [ ] **Step 2: Run the tutorial** (light run) and paste the real output: ch00 runs `app_a.py`/`app_b.py` and points at the duplication; ch01 starts `gatey serve` and runs `scripts/ask.py`, plus a raw `curl` showing the JSON; ch02 asks the same question through `gatey-echo`, `gatey-small` and, if a key is set, `gatey-claude` (otherwise the fixture-backed test output, labelled as such), and walks through one request's translation field by field.
- [ ] **Step 3: Write the chapter** in the Global Constraints format. Code listings use ```` ```python title="gatey/…" ```` and are excerpts copied from the code.
- [ ] **Step 4:** Commit `docs: chapter NN`, then `git tag -a chNN -m "chapter NN"`. Run `uv run python tools/check_listings.py concepts/NN-*.md chNN` → `OK`. (A mismatch means fix the listing, delete and recreate the tag, which is allowed only before any push, and re-check.)

### Task 8: Chapters 03–05 (streaming, routing, reliability)

**Files:** Create `concepts/03-streaming.md`, `concepts/04-routing.md`, `concepts/05-reliability.md`; modify `COURSE_PLAN.md` (rows 03–05 marked ready)

Same four steps as Task 7, per chapter:
- [ ] **ch03 real example:** the OpenAI streaming docs and the WHATWG SSE spec, and why a mid-stream failure can't change the status code. Tutorial: progressive output from Task 4, a `curl -N` of the raw SSE, and the `stream_cut` case walked through (the error event, no `[DONE]`).
- [ ] **ch04 real example:** documented routing and load-balancing behaviour of a real gateway (LiteLLM router docs) and provider per-deployment rate limits as the motivation. Tutorial: 40 requests to `gatey-fast` and the observed split, reported as measured (expect roughly 3:1; show the real count), plus the EWMA worked step by step with the numbers from `test_ewma_math`.
- [ ] **ch05 real example:** the AWS Builders' Library article "Timeouts, retries, and backoff with jitter", Anthropic's 529 overloaded documentation, and Martin Fowler's CircuitBreaker article. Tutorial: `gatey-primary-broken` shows the `x-gatey-attempts` header and the fallback to `gatey-small`; the breaker opening is shown in the server log after `breaker_threshold` failures; the retry storm worked through with illustrative numbers, marked *illustrative*.
- [ ] **Final step:** run the full `uv run pytest` and `uv run pytest -m live` once, then all six `check_listings` runs (ch00–ch05) → `OK`. Update the README status to "Plan 1 complete: chapters 00–05". Commit `docs: plan 1 complete`.
