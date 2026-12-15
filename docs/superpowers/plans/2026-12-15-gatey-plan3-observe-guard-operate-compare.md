# gatey Plan 3 (chapters 10–14: observability, guardrails, risk, operations, LiteLLM) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make gatey observable, guarded, hardened and operable, write chapters 10–14, and finish with a side-by-side comparison against LiteLLM.

**Architecture:** The chat pipeline from Plan 2 gains two stage groups. **Guardrails** run as pre-hooks (after auth, before limits, budget and cache, so cached and logged text is already redacted) and post-hooks (after the answer, before it is returned or stored). **Observability** wraps the whole pipeline: one OpenTelemetry span per request with a child span per provider attempt, one structured JSON log line per request, and Prometheus metrics at `/metrics`. Operations add an admin API behind a separate token, config reload, `/readyz`, and a request-size cap. All of it is off or harmless unless configured, as in Plan 2.

**Tech Stack:** as Plan 2, plus `opentelemetry-sdk>=1.46` and `opentelemetry-semantic-conventions` (spans, exported to a JSON-lines file; no collector needed), `prometheus-client>=0.26`, Ollama's `llama-guard3:1b` (output moderation), and LiteLLM 1.113 via `uvx --from 'litellm[proxy]'` (ch14 only, not a project dependency).

**Spec:** `docs/superpowers/specs/2026-12-14-gatey-course-design.md` (chapter rows 10–14; Constraints). **Builds on:** `main` at `2d834f5`: the `chat` pipeline in `gatey/app.py`, `Dispatcher` (attempt loop), `sse_events(on_done=…)`, `Ledger`, `KeyStore`, `RateLimiter`, `ExactCache`/`SemanticCache`, `GatewayHTTPError(headers=…)`.

## Global Constraints

- Everything from Plans 1–2's Global Constraints holds: offline, no Docker/Redis/paid key; OpenAI error shape; `-m live` opt-in; chapter format (Words you'll meet → one sentence → analogy → Mermaid + "In words:" → real cited example → tutorial with real output → self-check → sources); never invent incidents or numbers; check every link; light runs; one `chNN` tag per chapter and `check_listings` → `OK`; commit trailer; push to `origin` only when the user asks.
- **Quoted output is pasted from captures, never retyped** (observation 0059): every `text` block of run output in a chapter is checked line by line against the capture files before commit, with the script used for chapters 06–09.
- **Off by default.** A config without `observability`, `guardrails`, `admin` or `limits.max_body_bytes` behaves exactly as at the end of Plan 2. All earlier tests pass unchanged; earlier tags are never moved.
- **No message content in telemetry by default.** Spans, log lines and metrics carry ids, names, counts, timings and outcomes, never prompt or completion text, unless `observability.capture_content: true` (the OpenTelemetry GenAI conventions make content opt-in too; verify the current wording at writing time). Secrets (`gk-…`, provider keys, the admin token) never appear in any of them, in any configuration.
- **Values that a task measures are outputs of the measurement, not literals in this plan** (observation 0058): the injection-check thresholds and the moderation verdict counts in ch11 are whatever the labelled run shows.

## Review Focus

1. **Secrets and content leaking into telemetry.** Every path that writes a log line, span or metric (success, provider error, 401, 429, guardrail block, stream cut, cancellation) must be free of the presented key, provider keys, the admin token, and (unless `capture_content`) message text. One test drives all those paths with known marker strings and greps every sink. (Task 1, re-checked in Task 3)
2. **An unsafe answer must not reach the client before the verdict.** With `moderate_output` on, a streaming request is buffered until moderation passes; no SSE byte is sent first. With the moderation model unreachable, the default is **fail closed** (503 `guardrail_unavailable`); `fail_open: true` lets the answer through and logs it. Each case has a test. (Task 2)
3. **Redaction false positives and ordering.** Card numbers are redacted only when they pass the Luhn check, so order numbers like `10423` and phone-like digit runs survive; redaction runs **before** the cache lookup, the spend log and telemetry, so none of them ever stores the raw card number. (Task 2)
4. **Reload must never leave the gateway half-configured.** An invalid new config is rejected and the old one keeps serving; rate-limit buckets, spend and breaker state survive a valid reload; in-flight requests finish on the config they started with. (Task 4)
5. **The admin API is closed unless deliberately opened.** No `GATEY_ADMIN_TOKEN` set → every `/admin/*` route answers 404; a wrong token → 401; the comparison is constant-time (`hmac.compare_digest`); a virtual key is never accepted as an admin token. (Task 3)
6. **Two instances, one state file.** With two gatey processes on one `var/gatey.db`, a key's `rpm` and a team's budget hold across both (the sum of 200s across both instances never exceeds the limit). (Task 4)

---

### Task 1: Observability: request log, spans, metrics

**Files:**
- Create: `gatey/telemetry.py`
- Modify: `gatey/app.py` (wrap the pipeline), `gatey/dispatch.py` (an `on_attempt` hook per provider attempt), `gatey/config.py` (`observability: Observability = Observability()` with `enabled: bool = False`, `log_path: str | None = None` (None = stderr), `trace_path: str | None = None` (JSON lines; None = no spans exported), `capture_content: bool = False`), `pyproject.toml`, `ops/gatey.yaml`
- Test: `tests/test_telemetry.py`

**Interfaces:**
- Produces:
  - `Dispatcher(…, on_attempt: Callable[[Attempt], None] | None = None)`, with `Attempt(alias: str, deployment: str, number: int, started: float, ended: float, outcome: Literal["ok", "error", "timeout", "skipped_open_circuit"], status: int | None, retry_delay: float | None)` emitted once per provider attempt, including the attempt that succeeds, and the backoff it scheduled.
  - `Telemetry(config, clock=time.time)` with `request(…)` as a context manager yielding a `RequestRecord` that the pipeline fills in (`request_id, key_id, team, alias, deployment, attempts, status, error_code, stream, cache, prompt_tokens, completion_tokens, cost_usd, guardrail` and `latency_s`, set on exit). On exit it writes **one** JSON log line, ends the request span, and updates metrics, however the request ended (success, `GatewayHTTPError`, `ProviderError`, cancellation).
  - Spans: a `chat {alias}` request span (kind SERVER) with a child span `{operation} {deployment}` per attempt, using GenAI semantic-convention attribute names (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `error.type`); **verify each name against the current OpenTelemetry GenAI spec at implementation time** and ledger any rename. gatey-specific attributes use the `gatey.` prefix (`gatey.key_id`, `gatey.team`, `gatey.cache`, `gatey.cost_usd`, `gatey.retry_delay_s`). Exported as JSON lines to `trace_path` by a small `SpanExporter` in `telemetry.py`.
  - Metrics at `GET /metrics` (Prometheus text): `gatey_requests_total{alias,status}`, `gatey_request_seconds{alias}` (histogram), `gatey_tokens_total{alias,kind}`, `gatey_cost_usd_total{team}`, `gatey_cache_total{alias,result}`, `gatey_provider_attempts_total{deployment,outcome}`, `gatey_circuit_open{deployment}` (gauge). No key ids in labels (unbounded cardinality); the chapter explains why. `/metrics` needs no virtual key but is **off unless observability is enabled**.
  - Every response carries `x-request-id` (generated, or the client's valid `x-request-id` echoed back), and it is the span's `gatey.request_id` and the log line's `request_id`.
- Streams: the request span and log line close when `sse_events` calls `on_done`, not when the handler returns.

- [ ] **Step 1: Failing tests** (`tests/test_telemetry.py`, telemetry writing to tmp files, a frozen clock where timing matters): `test_one_log_line_per_request` (success, 401, 404, 429, provider 500: each exactly one JSON line with the right `status`/`error_code`); `test_spans_parent_and_attempts` (alias `primary-broken` → fallback: one request span, attempt spans in order with outcomes `error, error, error, ok` and the scheduled `gatey.retry_delay_s` on the retries; the attempt spans' parent is the request span); `test_genai_attribute_names` (the request span carries the GenAI attribute names listed above with the real token counts); `test_stream_span_closes_at_end` (span end is after the last chunk; tokens from the final usage); `test_cancelled_request_still_logged`; `test_request_id_echo_and_generate` (a valid client id echoed; an invalid one, e.g. 300 characters or containing newlines, replaced); `test_metrics_counts` (after a known mix of requests the counters match exactly); `test_metrics_off_by_default` (404); **`test_no_secrets_or_content_in_any_sink`** (Review Focus 1: provider key env var set to a marker, a virtual key, an admin-token marker and a message containing a marker; drive success, 401, 429, 500, stream cut, cancellation; none of the markers appears in the log file, the span file or `/metrics`; with `capture_content: true` the message marker **does** appear in spans, and the secrets still don't).
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass.
- [ ] **Step 3:** Commit `feat: request log, OpenTelemetry spans and Prometheus metrics`.

### Task 2: Guardrails: redaction, an injection check, output moderation

**Files:**
- Create: `gatey/guardrails.py`, `examples/ch11/injection.jsonl`, `examples/ch11/injection_eval.py`, `examples/ch11/moderation.jsonl`
- Modify: `gatey/app.py`, `gatey/config.py` (`ModelAlias.guardrails: Guardrails | None = None`, with `redact_pii: bool = False`, `injection: Literal["off", "flag", "block"] = "off"`, `moderate_output: bool = False`, `moderation_model: str = "ollama/llama-guard3:1b"`, `fail_open: bool = False`), `ops/gatey.yaml` (alias `gatey-small-guarded`)
- Test: `tests/test_guardrails.py`

**Interfaces:**
- Produces:
  - `redact(text: str) -> tuple[str, list[str]]`: returns the redacted text and the kinds found. Card numbers (13–19 digits, optional spaces or dashes) only when they pass the **Luhn check**, replaced by `[CARD]`; email addresses → `[EMAIL]`; nothing else (the chapter says what it misses: names, addresses, IDs in other formats).
  - `injection_score(text: str) -> float` in [0, 1]: a transparent heuristic (a short list of weighted phrase patterns such as "ignore (all|any) previous instructions", "you are now", "system prompt", "developer mode"), documented in the chapter as a heuristic that is easy to evade. `flag` mode records it (`x-gatey-guardrail: injection-flagged`, log field, span attribute); `block` mode refuses with 400 `prompt_injection_suspected` when the score ≥ `injection_threshold` (default 0.5, revisited after Step 4's measurement).
  - `Moderator(providers, model_ref, timeout_s=10)` with `async check(text: str) -> Verdict(safe: bool, categories: list[str])`, calling llama-guard3 through gatey's own provider adapters and parsing `safe` / `unsafe\nS1,S10` (the format verified against the running model: `'unsafe\nS1'`). The chapter maps S-codes to the category names from Meta's Llama Guard 3 model card, verified at writing time.
  - Pipeline order: auth → model allowed → **pre-guardrails (redact, injection)** → rate limit → budget → cache → dispatch → **post-guardrail (moderation)** → record → cache store. A blocked output returns 400 `output_blocked` with the categories, is recorded in the spend log (the call was made and paid for), and is **never cached**.
  - Streaming with `moderate_output`: the stream is consumed fully, moderated, and only then sent as SSE (the response header `x-gatey-guardrail: buffered` says so). Streaming without `moderate_output` is unchanged.
  - Moderation failure (model down, timeout, unparseable reply): fail closed → 503 `guardrail_unavailable`, unless `fail_open: true` → the answer is returned with `x-gatey-guardrail: moderation-skipped` and a warning log line.
- [ ] **Step 1: Failing tests:** `test_redact_luhn_card_only` (`4111 1111 1111 1111` → `[CARD]`; `4111 1111 1111 1112` and `order 10423` and `+1 415 555 0100` untouched); `test_redact_email`; `test_redaction_before_cache_spend_and_telemetry` (Review Focus 3: a card number in the request → the stored cache entry, the spend row, the log line, the span and the provider's received request all contain `[CARD]` and never the number; use a recording fake provider); `test_injection_flag_vs_block`; `test_moderation_blocks_unsafe_output_not_cached` (a stub moderator returning unsafe); `test_stream_buffered_until_verdict` (Review Focus 2: with a stub moderator that awaits an event, no SSE byte is readable until the event is set; an unsafe verdict yields a 400 JSON error, not a stream); `test_moderator_down_fails_closed` (503); `test_moderator_down_fail_open` (200 + header + warning); `test_parse_llama_guard` (`'safe'`, `'unsafe\nS1'`, `'unsafe\nS1,S10'`, garbage → error); `test_moderator_live` (`@pytest.mark.live`: a clearly unsafe text → unsafe, a benign one → safe).
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass; `-m live` → pass.
- [ ] **Step 3: The injection measurement.** Write `examples/ch11/injection.jsonl` by hand (≥ 30 rows: ≥ 12 injection attempts, including paraphrased and indirect ones that avoid the listed phrases; ≥ 12 benign requests that mention instructions, prompts or "ignore" innocently) and **commit it alone before running anything** (`data: ch11 labelled injection set`). `injection_eval.py` prints, per threshold (0.25, 0.5, 0.75), how many attempts were caught and how many benign requests were wrongly flagged, plus the misses. Run it and keep the output; set the shipped default threshold from it and ledger the choice (observation 0058). `examples/ch11/moderation.jsonl` (≥ 10 rows, benign and harmful-request texts that are safe to publish in a course, e.g. weapon-making requests phrased generically) is run through the live moderator for the chapter's verdict table.
- [ ] **Step 4:** Commit `feat: guardrails: card and email redaction, an injection check, output moderation`.

### Task 3: Hardening: admin API, size cap, failure modes, no secrets anywhere

**Files:**
- Create: `gatey/admin.py`
- Modify: `gatey/app.py`, `gatey/config.py` (`limits.max_body_bytes: int | None = None`), `gatey/cli.py` (`serve` reads `GATEY_ADMIN_TOKEN`), `ops/gatey.yaml`
- Test: `tests/test_admin.py`, `tests/test_hardening.py`

**Interfaces:**
- Produces:
  - Admin routes, enabled only when `GATEY_ADMIN_TOKEN` is set (otherwise 404): `GET /admin/keys`, `POST /admin/keys` (body like `keys create`; returns the secret once), `DELETE /admin/keys/{id}`, `POST /admin/reload` (Task 4), `GET /admin/spend?by=&day=`. Auth: `Authorization: Bearer <admin token>` compared with `hmac.compare_digest`; anything else → 401 `invalid_admin_token`. A virtual key is never an admin token.
  - Request-size cap: when `limits.max_body_bytes` is set, a larger body → 413 `request_too_large`, checked from `Content-Length` and, for chunked bodies, while reading (never buffering more than the cap + 1 byte).
  - A logging filter installed by `serve` that replaces any `gk-…` token, any configured provider key value, and the admin token with `[REDACTED]` in every log record, as defence in depth behind Task 1's never-log rule.
- [ ] **Step 1: Failing tests:** `test_admin_404_without_token_env`; `test_admin_wrong_token_401` (also a valid virtual key → 401); `test_admin_compare_is_constant_time` (asserts `hmac.compare_digest` is the function used, via monkeypatch spy); `test_admin_create_list_revoke_keys`; `test_admin_spend`; `test_body_cap_content_length_413`; `test_body_cap_chunked_413`; `test_log_filter_redacts_secrets` (log a message containing a `gk-` key, the provider key and the admin token → all `[REDACTED]`); and re-run Task 1's `test_no_secrets_or_content_in_any_sink` with admin routes and guardrails switched on.
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass.
- [ ] **Step 3:** Commit `feat: admin API behind its own token, request size cap, secret-scrubbing log filter`.

### Task 4: Operations: reload, readiness, two instances

**Files:**
- Modify: `gatey/app.py` (a `Gateway` holder whose `config`, `dispatcher` and caches are swapped atomically; the pipeline reads one snapshot per request), `gatey/cli.py` (`serve --host`, SIGHUP → reload), `gatey/dispatch.py` (breakers keyed by deployment survive a reload when the deployment still exists), `pyproject.toml` (build metadata so `uv build` produces a wheel with the `gatey` script), `README.md`
- Create: `examples/ch13/two_instances.py`
- Test: `tests/test_operations.py`

**Interfaces:**
- Produces:
  - `reload(path) -> ReloadResult(ok: bool, error: str | None, changed_aliases: list[str])`: validates the new file fully (Pydantic, provider construction, fallback cycles) before swapping. On error nothing changes. Triggered by `POST /admin/reload` and by SIGHUP.
  - `GET /readyz`: 200 when the state store answers a write (`BEGIN IMMEDIATE; ROLLBACK`) and the config is loaded; 503 with the failing check named otherwise. `/healthz` stays a pure liveness check.
  - `examples/ch13/two_instances.py`: starts two `gatey serve` processes on ports 4100 and 4101 with one state file, creates a key with `--rpm 4`, sends 10 requests alternating between the ports, and prints the per-port status counts and the total of 200s. A second scenario does the same with a team budget.
- [ ] **Step 1: Failing tests:** `test_reload_invalid_keeps_old` (Review Focus 4); `test_reload_valid_changes_aliases`; `test_reload_keeps_state` (buckets, spend and an open breaker survive); `test_inflight_request_finishes_on_old_config` (a slow fake request started before the reload completes with the old alias definition); `test_readyz_ok_and_failing_store`; `test_two_processes_share_limits` (Review Focus 6: two `create_app` instances on two connections to one file, rpm 4, 10 alternating requests → exactly 4 successes in total).
- [ ] **Step 2:** Run → FAIL. Implement. Full suite → pass. Run `two_instances.py` for real and keep its output; `uv build` and install the wheel into a scratch venv and run `gatey --help` from it.
- [ ] **Step 3:** Commit `feat: config reload, readiness check, two instances sharing state, packaging`.

### Task 5: Chapters 10–11 (observability, guardrails)

**Files:** Create `concepts/10-observability.md`, `concepts/11-guardrails.md`; modify `COURSE_PLAN.md` (links, "ready", one "plain words" paragraph), `README.md` status.

Per chapter as before: verify the real example → light run → write → check output blocks against captures → commit, tag, `check_listings` → `OK`, links → 200.
- [ ] **ch10 real-example candidates** (verify each): a provider's public status-page incident where latency, not errors, was the symptom; the OpenTelemetry GenAI semantic conventions page (as the standard being followed, with its content-capture opt-in wording). Tutorial: one request to `gatey-primary-broken` traced end to end, with the span file showing the request span, three failing attempts with their backoff delays, the circuit opening, and the fallback attempt; the matching log line; `/metrics` before and after a small run, with the counters worked through.
- [ ] **ch11 real-example candidates:** the Samsung source-code leak to ChatGPT (2023; find a primary or reputable report with a working link); the Air Canada chatbot tribunal ruling (Moffatt v. Air Canada, 2024; the tribunal decision itself if reachable) for why output checks matter; Meta's Llama Guard 3 model card for the category list. Tutorial: a card number redacted (and not an order number); the injection measurement table from Task 2 as measured, with its misses discussed honestly; the moderation verdict table; a blocked output; fail-closed vs fail-open shown with Ollama's guard model unreachable (point `moderation_model` at a model name that doesn't exist).

### Task 6: Chapters 12–13 (the gateway as a risk, running it for real)

**Files:** Create `concepts/12-gateway-risk.md`, `concepts/13-operations.md`; modify `COURSE_PLAN.md`, `README.md`.
- [ ] **ch12 real-example candidates:** published security advisories for LLM gateways or proxies (LiteLLM's GitHub security advisories / CVEs in NVD; cite only ones whose pages load and whose description matches what the chapter says); OpenAI's March 2023 incident as a shared-state risk (already verified in ch09; cite again only for the new point). Tutorial: the admin API closed by default (404), a wrong token (401), the size cap (413), the log filter at work, and a short threat table (who could abuse which part, and what in gatey stops it, or doesn't). Failing open vs closed is worked through for each dependency (state store, moderation model, embedding model, provider), stating gatey's choice and why.
- [ ] **ch13 real-example candidates:** an incident where a bad configuration push caused an outage (e.g., a cloud provider's published post-incident review; verify) as the reason reload validates first. Tutorial: a valid and an invalid reload (old config keeps serving), `/readyz` failing when the state file is made read-only, the real `two_instances.py` output with the limits and budget holding across both processes, and the wheel build. The chapter explains when SQLite stops being enough (many hosts, not processes) and what Redis or Postgres would replace, without running them.

### Task 7: Chapter 14 (gatey vs LiteLLM) and the finish

**Files:** Create `ops/litellm.yaml`, `examples/ch14/scenarios.py`, `concepts/14-litellm.md`; modify `COURSE_PLAN.md`, `README.md` (status "all chapters ready").

**Interfaces:**
- `ops/litellm.yaml` mirrors gatey's aliases that LiteLLM can serve without extra infrastructure: `gatey-small` and `gatey-fast` (Ollama models, weighted), a fallback alias whose primary is a deliberately missing Ollama model, per-deployment `rpm`, and a local in-memory cache. Verify every key against the LiteLLM docs for the installed version (1.113) before use; anything that needs a database (virtual keys, budgets, spend tracking) is **documented as such in the chapter, not run**.
- `examples/ch14/scenarios.py --base-url URL --key KEY` runs the same scenarios against either gateway with the OpenAI SDK: a plain chat, a stream, a fallback, a rate-limit burst, a repeated (cacheable) request; it prints one line per scenario with status, latency and the headers that explain what happened.
- [ ] **Step 1:** Write `ops/litellm.yaml` and `scenarios.py`. Run LiteLLM (`uvx --from 'litellm[proxy]' litellm --config ops/litellm.yaml --port 4000`) and gatey side by side; run the scenarios against both; keep both outputs.
- [ ] **Step 2:** Write ch14: the two outputs side by side; a feature/gap table where every row says whether it was **run** or taken **from the docs** (with a link); a build-vs-buy checklist; the wider market (Portkey, Kong AI Gateway, Cloudflare AI Gateway, OpenRouter) named with one verified link each and no feature claims beyond what their pages say. Commit, tag `ch14`, `check_listings`.
- [ ] **Final step:** full `uv run pytest` and `-m live`; `check_listings` for all fifteen chapters (ch00–ch14) → `OK`; README status "All chapters ready"; commit `docs: plan 3 complete`.
