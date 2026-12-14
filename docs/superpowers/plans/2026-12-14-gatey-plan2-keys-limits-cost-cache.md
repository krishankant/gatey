# gatey Plan 2 (chapters 06–09: keys, limits, cost, caching) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the "who may call, how often, for how much, and can we skip the call" layer to gatey (virtual keys, rate limits, cost and budgets, exact and semantic caching), and write chapters 06–09.

**Architecture:** One SQLite file (`var/gatey.db`, path from config) holds keys, rate-limit buckets, the spend ledger and the cache, through `gatey/store.py`. The chat handler becomes a fixed pipeline: **authenticate → model allowed? → rate limit → budget → cache lookup → Dispatcher (Plan 1) → record usage (tokens, spend, cache store)**. Each stage is its own module with a small interface, wired in `gatey/app.py`. All of it is off unless configured, so Plan 1's tests and chapters keep working unchanged.

**Tech Stack:** as Plan 1, plus `sqlite3` (stdlib) and `fastembed>=0.9` (ch09 only, local ONNX embeddings).

**Spec:** `docs/superpowers/specs/2026-12-14-gatey-course-design.md` (chapters 06–09 rows; Constraints: SQLite, no Redis/Docker). **Builds on:** Plan 1 as merged at `main` `459c2a9`: `Config`, `Dispatcher.complete/open_stream`, `sse_events`, `Usage`, `ProviderError`, `GatewayHTTPError`, `trace_headers`.

## Global Constraints

- Everything from Plan 1's Global Constraints still holds: offline, no Docker/Redis/paid key; OpenAI error shape; `-m live` opt-in; the chapter format; never invent incidents or numbers; check links; light runs; one `chNN` tag per chapter with `check_listings` → `OK`; commit trailer; no push.
- **Off by default.** A `Config` with no `auth`, `limits`, `budgets` or `cache` section behaves exactly as at the end of Plan 1. Every Plan 1 test must still pass unchanged, and so must `check_listings` at `ch00`–`ch05` (tags are snapshots; never moved).
- **One state file.** All persistent state is in the SQLite database at `Config.state_path` (default `var/gatey.db`). Each operation that reads and then writes shared state (bucket refill and debit, budget check, cache store) runs in one `BEGIN IMMEDIATE` transaction, so two gatey processes on the same file stay correct (chapter 13 relies on this).
- **Secrets.** A virtual key's secret is shown once, at creation, and never stored, logged or returned again: only its SHA-256 hash is stored. Secrets start with `gk-` and carry ≥ 32 bytes from `secrets.token_urlsafe`.
- **Money** is computed in USD as `prompt_tokens * price_in / 1e6 + completion_tokens * price_out / 1e6` from the deployment that **answered**. Failed attempts are recorded at cost 0. Prices for local Ollama models in `ops/gatey.yaml` are *illustrative*, and the config file and chapter 08 say so.
- **Time.** Every component that reads the time takes a `clock: Callable[[], float]` (epoch seconds) for tests; "today" for budgets is the UTC calendar day.

## Review Focus

1. **A cache shared across tenants leaks data.** A cached answer must only ever be served to a key of the **same team** that stored it; the cache key includes the team. The OpenAI March 2023 incident (another user's data shown through a shared cache layer) is the chapter-09 example of what happens otherwise. (Task 5, Task 6)
2. **Every exit of a guarded section releases what it took** (observation 0057). The rate limiter debits a request token before the call; if the call is never made (budget refuses, all deployments down, client cancels), the request token stays spent. That is intended: rejected calls still count. But **token-per-minute** budget reserved by estimate must be settled against the real usage on success, failure **and** cancellation. Each exit has a test. (Task 3)
3. **Streams have no usage until they end, or never.** When a stream completes, record the real usage from the final chunk. When it's cut mid-way or the client disconnects, record an estimate (characters / 4 of what was sent) flagged `estimated = 1`, not nothing. Unrecorded streams would make streaming a way around budgets. (Task 4)
4. **Revoked or unknown keys, and an absent or malformed `Authorization` header** → `401` with `code: "invalid_api_key"`; the message never echoes the presented secret. A key asking for a model outside its allow-list → `403` with `code: "model_not_allowed"`, and `/v1/models` lists only that key's models. (Task 2)
5. **Clock edges.** A budget resets at 00:00 UTC; a request at 23:59:59 and one at 00:00:00 fall on different days. A token bucket must never exceed its capacity after a long idle period, and must never refill to a negative amount after a big over-debit. (Tasks 3, 4)
6. **The semantic cache is judged on labelled data that can tell thresholds apart** (observations 0031/0033): the evaluation set must contain both paraphrases (same answer) and near-misses (similar wording, different answer), and the chapter reports precision and hit-rate at each threshold from a real run. (Task 6)

---

### Task 1: SQLite store and virtual keys

**Files:**
- Create: `gatey/store.py`, `gatey/keys.py`
- Modify: `gatey/config.py` (add `state_path: str = "var/gatey.db"` and `auth: Auth = Auth()` with `Auth(required: bool = False)`), `gatey/cli.py` (add `keys` subcommands)
- Test: `tests/test_store.py`, `tests/test_keys.py`

**Interfaces:**
- Produces (`store.py`): `open_store(path: str | Path) -> sqlite3.Connection`. It creates parent directories, sets `journal_mode=WAL` and `busy_timeout=5000`, runs `CREATE TABLE IF NOT EXISTS` for all Plan 2 tables (one `SCHEMA` string), and sets `isolation_level=None` so callers control transactions. Also a `transaction(conn)` context manager that runs `BEGIN IMMEDIATE` … `COMMIT`/`ROLLBACK`. Tables (exact columns, used by later tasks):
  - `keys(id TEXT PRIMARY KEY, name TEXT, team TEXT, hash TEXT UNIQUE, models TEXT /* JSON list or NULL = all */, rpm INTEGER, tpm INTEGER, daily_budget_usd REAL, created REAL, revoked REAL)`
  - `buckets(key_id TEXT, kind TEXT /* 'req' | 'tok' */, level REAL, updated REAL, PRIMARY KEY (key_id, kind))`
  - `spend(ts REAL, day TEXT, key_id TEXT, team TEXT, alias TEXT, deployment TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd REAL, cached INTEGER, estimated INTEGER)`
  - `cache(team TEXT, alias TEXT, key TEXT, embedding BLOB, response TEXT, created REAL, PRIMARY KEY (team, alias, key))`
- Produces (`keys.py`):
  - `VirtualKey(id: str, name: str, team: str, models: list[str] | None, rpm: int | None, tpm: int | None, daily_budget_usd: float | None)` (frozen dataclass) with `allows(alias: str) -> bool`.
  - `KeyStore(conn, clock=time.time)` with `create(name, team, models=None, rpm=None, tpm=None, daily_budget_usd=None) -> tuple[VirtualKey, str]` (the secret, returned once), `verify(secret: str) -> VirtualKey | None` (None for unknown or revoked), `revoke(key_id: str) -> bool`, and `list() -> list[tuple[VirtualKey, bool]]` (bool = revoked).
  - Key ids are `key_` + 8 hex chars. The hash is `hashlib.sha256(secret.encode()).hexdigest()`; the chapter explains why a fast hash is right for random 32-byte tokens and wrong for passwords.
- CLI: `gatey keys create --name N --team T [--models a,b] [--rpm N] [--tpm N] [--budget USD] [--config …]` prints the id and the secret, with "shown once" on its own line; `gatey keys list` prints a table without secrets; `gatey keys revoke KEY_ID`.

- [ ] **Step 1: Failing tests.** `test_store.py`: `test_open_creates_tables_and_dir` (tmp path `a/b/g.db`; all four tables exist); `test_transaction_rolls_back_on_error`. `test_keys.py`: `test_create_returns_secret_once_and_stores_hash_only` (no column of any row in the db file contains the secret; the `hash` equals its sha256); `test_verify_ok_unknown_revoked`; `test_secret_format` (`startswith("gk-")`, length ≥ 43); `test_allows` (`models=None` allows anything; `["gatey-echo"]` refuses `gatey-small`); `test_cli_create_list_revoke` (via `main([...])` with `capsys`; `list` output never contains `gk-`).
- [ ] **Step 2:** Run → FAIL. Implement. Run `uv run pytest` → all pass (Plan 1's included).
- [ ] **Step 3:** Commit `feat: sqlite store and virtual keys`.

### Task 2: Authentication in the gateway

**Files:**
- Create: `gatey/auth.py`
- Modify: `gatey/app.py`, `scripts/ask.py` (`--key`, default `os.environ.get("GATEY_KEY", "unused")`), `ops/gatey.yaml` (`auth: {required: true}`)
- Test: `tests/test_auth.py`

**Interfaces:**
- Consumes: `KeyStore.verify`, `VirtualKey.allows`.
- Produces: `create_app(config, providers, dispatcher=None, store: sqlite3.Connection | None = None)`. When `config.auth.required`, a store is required (`create_app` raises `ConfigError` without one), and `gatey serve` opens it from `config.state_path`. `auth.authenticate(header: str | None, keys: KeyStore) -> VirtualKey` raises `GatewayHTTPError(401, …, "invalid_request_error", "invalid_api_key")`; it accepts only `Bearer <secret>`. The FastAPI dependency stores the key on `request.state.key`. When auth is off, `request.state.key` is an anonymous `VirtualKey(id="anon", name="anonymous", team="default", models=None, …)`, so later stages always have a key and a team.
- `/v1/models` filters by `key.allows`; `/healthz` never needs a key.

- [ ] **Step 1: Failing tests** (`tests/test_auth.py`, config with `auth.required: true`, tmp store): `test_no_header_401`; `test_wrong_scheme_401` (`Basic abc`); `test_unknown_key_401_does_not_echo_secret` (send `Bearer gk-nope-123` → the response text doesn't contain `gk-nope-123`); `test_revoked_key_401`; `test_valid_key_200`; `test_model_not_allowed_403`; `test_models_list_filtered`; `test_healthz_no_key`; `test_auth_off_keeps_plan1_behaviour` (no header, auth off → 200); `test_openai_sdk_with_key` (`openai.OpenAI(api_key=secret, …)` works).
- [ ] **Step 2:** Run → FAIL. Implement. Run the full `uv run pytest` → pass (Plan 1's tests use auth-off configs).
- [ ] **Step 3:** Commit `feat: virtual-key authentication and per-key model allow-lists`.

### Task 3: Rate limits: requests and tokens per minute

**Files:**
- Create: `gatey/limits.py`
- Modify: `gatey/app.py` (stage after auth), `gatey/config.py` (`limits: Limits = Limits()` with `Limits(enabled: bool = False, default_rpm: int | None = None, default_tpm: int | None = None)`)
- Test: `tests/test_limits.py`

**Interfaces:**
- Consumes: `VirtualKey.rpm/tpm` (a key's own value overrides the config default; `None` everywhere = unlimited), `store.transaction`.
- Produces:
  - `bucket_level(level: float, updated: float, now: float, capacity: float, per_minute: float) -> float` = `min(capacity, level + (now - updated) * per_minute / 60)`. A pure function. `capacity == per_minute`: a full minute's allowance can be used in a burst.
  - `RateLimiter(conn, config, clock=time.time)`:
    - `acquire(key: VirtualKey, estimated_tokens: int) -> Reservation`. In one transaction: refill both buckets; if `req < 1`, raise `RateLimited(kind="requests", retry_after=(1 - req) * 60 / rpm)`; if `tok < estimated_tokens` and `tok < capacity` (a request bigger than the whole bucket waits only for a full bucket), raise `RateLimited(kind="tokens", retry_after=…)`; otherwise debit 1 request and `estimated_tokens` tokens.
    - `settle(res: Reservation, actual_tokens: int | None) -> None`. Adds `estimated - actual` back to the token bucket; `None` (cancelled or failed before any usage) refunds the whole estimate. The level may go negative after an under-estimate; a negative level refills like any other but never above capacity.
    - `Reservation(key_id, estimated_tokens, remaining_requests: int, remaining_tokens: int)`.
  - `estimate_tokens(req: ChatRequest) -> int` = `ceil(sum(len(m.content) for m in req.messages) / 4) + (req.max_tokens or 256)`. The chapter labels this a rough rule of thumb.
  - `GatewayHTTPError` gains an optional `headers: dict[str, str] | None = None` argument, which the app's exception handler sends with the response (the only change to a Plan 1 type here; existing calls are unaffected).
  - `RateLimited(GatewayHTTPError)`: 429, type `rate_limit_error`, code `rate_limit_exceeded`, with `headers={"Retry-After": <whole seconds, rounded up>}`. Every successful response carries `x-ratelimit-remaining-requests` and `x-ratelimit-remaining-tokens`, when limits apply.
- App wiring: `acquire` before the budget and cache stages; `settle` in a `try/finally` around everything after it, on success (actual usage), provider error (`None`) and `CancelledError` (`None`). For streams, `settle` runs when `sse_events` finishes; Task 4 adds the usage hook used here too.

- [ ] **Step 1: Failing tests:** `test_bucket_level_refills_and_caps` (level 0, 30 s at 60/min → 30; 10 min idle → capped at 60); `test_negative_level_refills_but_caps`; `test_rpm_burst_then_429_with_retry_after` (rpm 3: three pass, the fourth → `retry_after == 20.0` exactly with a frozen clock); `test_refill_after_time` (advance the clock 20 s → one more passes); `test_tpm_estimate_blocks`; `test_oversized_request_waits_for_full_bucket_only`; `test_settle_refunds_overestimate`; `test_settle_none_refunds_all`; `test_two_connections_share_buckets` (two `sqlite3` connections to one file; rpm 2 → the third acquire on either one fails). App-level: `test_app_429_headers` (`Retry-After` present, `x-ratelimit-remaining-requests` decreasing); `test_settle_on_provider_error` (alias → fake/error500, `max_retries=0`; the token bucket is back at its pre-request level minus 0); `test_settle_on_cancel` (call `settle` through the cancellation path with a hanging fake and a cancelled task, as in Plan 1's `test_cancelled_half_open_trial_releases_the_trial`).
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass.
- [ ] **Step 3:** Commit `feat: per-key token-bucket rate limits for requests and tokens`.

### Task 4: Cost, the spend ledger and budgets

**Files:**
- Create: `gatey/spend.py`
- Modify: `gatey/app.py`, `gatey/streaming.py` (`sse_events(..., on_done: Callable[[Usage | None, str], None] | None = None)`, called exactly once, with the real usage, or `None` plus the text actually sent), `gatey/config.py` (`budgets: Budgets = Budgets()` with `Budgets(enabled: bool = False, teams: dict[str, float] = {})`, USD per UTC day), `gatey/cli.py` (`gatey spend [--by key|team|alias|deployment] [--day YYYY-MM-DD]`), `ops/gatey.yaml` (illustrative prices on the Ollama deployments: `llama3.2:3b` 0.10/0.40, `qwen3.5:4b` 0.20/0.80, with a comment saying *illustrative*)
- Test: `tests/test_spend.py`

**Interfaces:**
- Consumes: `Deployment.price_in/price_out`, the `Dispatcher` return value `(resp, dep, attempts)`, `VirtualKey.daily_budget_usd`, `Budgets.teams`.
- Produces:
  - `cost_usd(dep: Deployment, usage: Usage) -> float`
  - `utc_day(ts: float) -> str` (`YYYY-MM-DD`)
  - `Ledger(conn, clock=time.time)` with `record(key, alias, dep_key, usage, cost, cached=False, estimated=False)`, `spent_today(key_id=None, team=None) -> float`, and `report(by: str, day: str) -> list[tuple[str, int, int, float]]` (group, prompt tokens, completion tokens, cost), sorted by cost descending.
  - `check_budget(ledger, key, budgets) -> None`, which raises `BudgetExceeded(GatewayHTTPError)`: 429, type `insufficient_quota`, code `budget_exceeded`, message naming whether the key or the team cap was hit, with `Retry-After` = seconds until 00:00 UTC. It checks the key cap first, then the team cap; it runs **before** the call, so one call can overshoot by at most its own cost (the chapter explains why, as agentbook ch26 did).
  - Streams: when `sse_events` ends normally, `on_done(usage, text)` records the real usage. When it ends by error or disconnect, `on_done(None, text)` records `prompt_tokens = estimate_tokens` input part, `completion_tokens = ceil(len(text)/4)`, `estimated=True`.
  - The response header `x-gatey-cost-usd` (6 decimal places) on non-stream responses.

- [ ] **Step 1: Failing tests:** `test_cost_math` (1,000 in and 500 out at 0.10/0.40 → `0.0003`); `test_utc_day_boundary` (`23:59:59Z` and `00:00:00Z` the next day → different days); `test_record_and_report_by_team_and_key`; `test_key_budget_blocks_with_retry_after_to_midnight`; `test_team_budget_blocks_other_keys_of_team`; `test_check_happens_before_call` (scripted provider not called when over budget); `test_failed_attempts_cost_zero_answer_costs_full` (fallback run: one ledger row for the answering deployment only); `test_stream_complete_records_real_usage`; `test_stream_cut_records_estimate` (`gatey-cut` → one row with `estimated=1` and `completion_tokens == ceil(len("fake reply")/4)`); `test_client_disconnect_records_estimate` (call `sse_events(...).aclose()` after one event → `on_done` called once with `None`); `test_on_done_called_exactly_once`; `test_cli_spend_report`.
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass.
- [ ] **Step 3:** Commit `feat: cost per call, spend ledger and daily budgets per key and team`.

### Task 5: Exact-match cache

**Files:**
- Create: `gatey/cache.py`
- Modify: `gatey/app.py`, `gatey/config.py` (`ModelAlias.cache: CacheConfig | None = None` with `CacheConfig(mode: Literal["exact","semantic"] = "exact", ttl_s: float = 3600, threshold: float = 0.95)`)
- Test: `tests/test_cache.py`

**Interfaces:**
- Produces:
  - `cache_key(req: ChatRequest) -> str` = sha256 of canonical JSON (`sort_keys=True`, no whitespace) of `{"messages": [...], "temperature": …, "max_tokens": …}`. The alias and team are separate columns, not part of this key.
  - `ExactCache(conn, clock=time.time)` with `get(team, alias, req) -> ChatResponse | None` (expired → None) and `put(team, alias, req, resp) -> None`.
  - Policy, in the app: the cache applies only to aliases with `cache` set, only to **non-streaming** requests (streaming requests bypass it, the response header says `bypass`, and the chapter explains the choice), and only when `temperature` is unset or 0. A hit returns the stored response with the same OpenAI shape, the headers `x-gatey-cache: hit` and `x-gatey-deployment: cache`, and a ledger row with `cached=1, cost 0`. A miss stores after a successful dispatch and sends `x-gatey-cache: miss`.
  - The cache lookup runs **after** auth, limits and budget (a hit still counts against the request rate, but costs nothing).
- [ ] **Step 1: Failing tests:** `test_same_request_hits`; `test_different_messages_miss`; `test_key_order_irrelevant` (dicts built in different orders → same key); `test_ttl_expiry` (clock +3601 → miss); `test_other_team_never_hits` (team A stores; a team B key with the same request → miss); `test_stream_bypasses_cache`; `test_temperature_nonzero_bypasses`; `test_hit_records_zero_cost_row`; `test_errors_not_cached` (error500 → nothing stored).
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass. Add `cache: {mode: exact, ttl_s: 3600}` to a new alias `gatey-small-cached` in `ops/gatey.yaml` (same deployment as `gatey-small`).
- [ ] **Step 3:** Commit `feat: exact-match response cache scoped per team`.

### Task 6: Semantic cache and the threshold measurement

**Files:**
- Create: `gatey/embed.py`, `examples/ch09/pairs.jsonl`, `examples/ch09/threshold_sweep.py`
- Modify: `gatey/cache.py` (`SemanticCache`), `gatey/app.py`, `pyproject.toml` (`fastembed>=0.9`), `ops/gatey.yaml` (alias `gatey-small-semantic`, `cache: {mode: semantic, threshold: 0.95}`)
- Test: `tests/test_semantic_cache.py`

**Interfaces:**
- Produces:
  - `Embedder` Protocol: `embed(texts: list[str]) -> list[list[float]]` (unit-normalised).
  - `FastEmbedder(model="BAAI/bge-small-en-v1.5", cache_dir=os.environ.get("GATEY_FASTEMBED_CACHE"))` imports `fastembed` lazily on first use.
  - `cosine(a, b) -> float`.
  - `SemanticCache(conn, embedder, clock=time.time)` with `get(team, alias, req, threshold) -> tuple[ChatResponse, float] | None` (the best match at or above the threshold, among the same team, alias, `temperature` and `max_tokens`) and `put(...)`. What gets embedded: the **last user message only**. The chapter states this choice and shows the failure it causes (the same question in a different conversation context hits). Embeddings are stored as float32 bytes. The lookup is a linear scan over that team and alias (fine for a course; the chapter names vector indexes as the production answer).
  - The response header `x-gatey-cache: hit;similarity=0.973` on a semantic hit.
- `examples/ch09/pairs.jsonl`: **at least 30 labelled pairs** about one shop's policies (`{"a": …, "b": …, "same_answer": true|false}`). At least 12 are **near-misses**: similar wording, different correct answer (shoes vs jackets refund window, "can I return" vs "can I exchange", different order numbers). At least 12 are paraphrases. Written by hand before any threshold is measured, and committed in that state first, so the data isn't tuned to the result.
- `examples/ch09/threshold_sweep.py`: for thresholds 0.80, 0.85, 0.90, 0.95 and 0.98, print the **hit rate on paraphrases** and the **wrong-answer rate on near-misses** (a near-miss at or above the threshold = a cache hit that would serve a wrong answer).
- [ ] **Step 1:** Write and commit `pairs.jsonl` alone (`data: ch09 labelled pairs`). Check the measurement can discriminate before using it: run a one-off cosine over all pairs and confirm the two classes' similarity ranges overlap. If every near-miss scores below every paraphrase, the set can't show the trade-off; add harder near-misses and note that in the commit.
- [ ] **Step 2: Failing tests** (a `StubEmbedder` mapping fixed strings to fixed vectors, no model download): `test_semantic_hit_above_threshold_returns_similarity`; `test_below_threshold_miss`; `test_other_team_never_hits`; `test_only_last_user_message_embedded`; `test_temperature_and_max_tokens_must_match`; `test_fastembed_live` (`@pytest.mark.live`; two paraphrases score > 0.8).
- [ ] **Step 3:** Run → FAIL. Implement. Full suite → pass; `-m live` → pass. Run `threshold_sweep.py` and keep its output for ch09.
- [ ] **Step 4:** Commit `feat: semantic cache with a measured similarity threshold`.

### Task 7: Chapters 06–07 (virtual keys, rate limits)

**Files:** Create `concepts/06-virtual-keys.md`, `concepts/07-rate-limits.md`; modify `COURSE_PLAN.md` (links and "ready" for 06–07; the "ideas in plain words" section gains a paragraph for keys and limits), `README.md` (the quick start creates a key first)

Per chapter, as in Plan 1 Task 7: research and verify the real example → run the tutorial (light run) → write in the chapter format → commit, tag, `check_listings` → `OK`.
- [ ] **ch06 real-example candidates** (verify each before use): Truffle Security's 2025 analysis of live secrets found in Common Crawl data; GitHub's secret-scanning documentation (why provider keys must never reach apps or repos). Tutorial: create two keys (`app-a` limited to `gatey-small`; `app-b` to everything), show the secret printed once, the `keys` table holding only a hash (`sqlite3 var/gatey.db 'select id,name,hash from keys'`), a 403 for a disallowed model, a revoke followed by a 401, and the walk-through of one request's `Authorization` header to `VirtualKey`.
- [ ] **ch07 real-example candidates:** Anthropic's and OpenAI's rate-limit documentation (both describe requests- and tokens-per-minute limits; Anthropic's names the token-bucket algorithm, so verify the wording). Tutorial: a key with `rpm: 3` → a burst of 5 → 3× 200 and 2× 429 with `Retry-After`; the bucket arithmetic worked step by step from the test values (`retry_after == 20.0`); the estimate-then-settle sequence shown with the real headers.

### Task 8: Chapters 08–09 (cost and budgets, caching)

**Files:** Create `concepts/08-cost.md`, `concepts/09-caching.md`; modify `COURSE_PLAN.md`, `README.md` (status "chapters 00–09 ready")

- [ ] **ch08 real-example candidates:** Sysdig's 2024 "LLMjacking" research (stolen cloud credentials used to run LLMs at the victim's cost; quote its own cost estimate and label it as Sysdig's estimate), plus a provider's spend-limit docs. Tutorial: 10 requests through two keys of one team with illustrative prices; `gatey spend --by key` and `--by team`; set a team budget just above the current spend → the next request is refused with `budget_exceeded` and `Retry-After` to midnight UTC; a cut stream shown with its `estimated` row. Prices labelled *illustrative* throughout.
- [ ] **ch09 real-example candidates:** OpenAI's write-up of the March 20, 2023 ChatGPT outage (a bug in a caching layer's client library exposed other users' data), as the reason the cache is scoped per team; GPTCache's or another semantic-cache project's documentation for the idea of similarity thresholds. Tutorial: exact hit vs miss with real timings and `x-gatey-cache`; the semantic cache answering a paraphrase; **the near-miss walk-through**: a shoes-refund question served the jackets-refund answer at a low threshold; the `threshold_sweep.py` table from Task 6 as measured; cosine similarity worked step by step on two 3-number vectors.
- [ ] **Final step:** the full `uv run pytest` and `-m live` once; `check_listings` for all ten chapters (ch00–ch09) → `OK`; README status updated. Commit `docs: plan 2 complete`.
