# 10 · Observability: one log line, one trace, a set of numbers

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [09 Caching](09-caching.md)** · **Next: [11 Guardrails](11-guardrails.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Observability** | Being able to answer "what happened, and why?" about a running system from what it records, without adding code first. | this chapter |
| **Log line** | One record per event. gatey writes exactly one per request, as JSON. | `var/requests.jsonl` |
| **Request id** | A label that follows one request through every record, so they can be matched up. | `x-request-id` header |
| **Trace** | The timeline of one request: what happened, in what order, how long each step took. | `var/spans.jsonl` |
| **Span** | One step in a trace, with a start, an end and some attributes. Spans nest: a parent span contains child spans. | `chat gatey-primary-broken` |
| **Attribute** | A named value attached to a span, such as `gen_ai.usage.input_tokens = 35`. | span attributes |
| **Metric** | A number kept over time across all requests: a count, a total, a distribution. | `GET /metrics` |
| **Counter / gauge / histogram** | A number that only goes up / one that goes up and down / counts of values in ranges (for latencies). | `gatey_requests_total`, `gatey_circuit_open`, `gatey_request_seconds` |
| **Label** | A name=value pair that splits one metric into several series, such as `status="200"`. | `{alias="gatey-small"}` |
| **Cardinality** | How many different label values a metric has. Too many (one per user, say) makes metrics slow and expensive. | why there are no key ids in labels |
| **OpenTelemetry (OTel)** | An open standard, and a set of libraries, for traces, metrics and logs. | the `opentelemetry-sdk` package |
| **Semantic conventions** | OTel's agreed names for attributes, so every tool means the same thing by `gen_ai.request.model`. | `gen_ai.*` attributes |

## 1. The idea in one sentence

**A gateway sees every model call, so it is the natural place to record what happened to each one: one log line to find a request, one trace to see its steps, and a few metrics to see all requests at once, without ever recording the secrets or the text that pass through.**

## 2. An analogy: a parcel depot

A parcel depot handles thousands of parcels a day.

- **The log line** is the delivery record: one row per parcel, with its tracking number, sender, destination, outcome and time taken.
- **The trace** is the parcel's scan history: arrived at depot 09:02, tried van 1 (broken down), tried van 1 again, tried van 2, delivered 11:40.
- **The metrics** are the board on the depot wall: parcels today, parcels late, vans broken down. Nobody reads every delivery record to see that van 1 is broken; the board shows it.
- **What's not recorded:** the depot never opens the parcels. It records that a parcel was delivered, not what was in it.

**Where the analogy breaks:** a depot can always open a parcel later if it needs to. A gateway that didn't record a prompt can't get it back, and one that did record it now holds a copy of everything every user ever typed. That trade-off is real, and gatey defaults to not recording.

## 3. The generic architecture

```mermaid
flowchart LR
    C[client] -->|x-request-id| MW[telemetry middleware<br/>starts the record]
    MW --> P[pipeline: auth, limits,<br/>cache, dispatch ...]
    P -->|fills in| R[(request record)]
    D[dispatcher] -->|each attempt| R
    MW -->|response finished| OUT{write out once}
    OUT --> L[log line<br/>requests.jsonl]
    OUT --> T[trace: 1 request span<br/>+ 1 span per attempt<br/>spans.jsonl]
    OUT --> M[metrics<br/>GET /metrics]
```

*In words: a middleware wraps every `/v1` request. It reads or creates the request id and starts an empty record. As the request moves through the pipeline, each stage fills in what it knows (the key's team, the alias, the deployment that answered, tokens, cost), and the dispatcher adds one entry per provider attempt. When the last byte of the response has been sent, the record is written out exactly once, three ways: as a log line, as a trace, and as updates to the metrics.*

## 4. Real examples: when the signal exists but nobody can see it

**A routing bug that affected 16% of requests.** In September 2025 Anthropic published a postmortem of three bugs that had degraded Claude's answers. One was a routing error: from 5 August, "some Sonnet 4 requests were misrouted to servers configured for the upcoming 1M token context window. This bug initially affected 0.8% of requests." Then "a routine load balancing change unintentionally increased the number of short-context requests routed to the 1M context servers. At the worst impacted hour on August 31, 16% of Sonnet 4 requests were affected."

The section on why it was hard to detect is the part that matters here. "Although we were aware of an increase in reports online, we lacked a clear way to connect these to each of our recent changes. When negative reports spiked on August 29, we didn't immediately make the connection to an otherwise standard load balancing change." And privacy got in the way of investigating: "Our internal privacy and security controls limit how and when engineers can access user interactions with Claude, in particular when those interactions are not reported to us as feedback."

Both halves of that apply to a gateway. You want to be able to connect a symptom to a change, which means recording, for every request, *which deployment answered*. And you have to decide up front what you will *not* record. gatey's record holds the deployment and the number of attempts for every request, and leaves out the message text unless you switch it on.

**The standard for naming things.** OpenTelemetry's GenAI semantic conventions define the attribute names for model calls, so that a trace from one tool can be read by another. The client inference span "SHOULD cover the logical operation as observed by the caller, including automatic retries", its kind "SHOULD be `CLIENT`", and its name should be `{gen_ai.operation.name} {gen_ai.request.model}`, such as `chat llama3.2:3b`. Message content is different. The conventions' overview says: "Capturing model instructions, prompts, completions, tool definitions, retrieval queries, prompt template variables, and memory records is gated by an explicit user opt-in." And the attribute for the input messages carries a warning: "This attribute is likely to contain sensitive information including user/PII data." gatey follows those names, and that opt-in, in section 5.

Sources: [Anthropic, "A postmortem of three recent issues"](https://www.anthropic.com/engineering/a-postmortem-of-three-recent-issues) · [OpenTelemetry GenAI semantic conventions: client inference spans](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-inference.md) · [OpenTelemetry GenAI semantic conventions: overview](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/README.md)

## 5. Tutorial: recording every request, three ways

Observability is off by default. Chapter 10's part of `ops/gatey.yaml` switches it on:

```yaml
observability:
  enabled: true
  log_path: var/requests.jsonl
  trace_path: var/spans.jsonl
  capture_content: false
```

### The record

Every request gets one `RequestRecord`. Stages of the pipeline fill in what they know; the record is written out once at the end.

```python title="gatey/telemetry.py"
@dataclass
class RequestRecord:
    """Filled in by the pipeline as the request goes along; written out once when it ends."""

    request_id: str
    key_id: str | None = None
    team: str | None = None
    alias: str | None = None
    deployment: str | None = None
    attempts: int = 0
    status: int | None = None
    error_code: str | None = None
    stream: bool = False
    cache: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    guardrail: str | None = None
    latency_s: float | None = None
    # not written to the log line:
    attempt_list: list[Attempt] = field(default_factory=list, repr=False)
    input_messages: list[dict] | None = field(default=None, repr=False)
    output_text: str | None = field(default=None, repr=False)
```

Notice what is *not* there: no API key (only its id), no admin token, no provider key, and no message text. The three fields at the bottom never reach the log line; the message text is used only if `capture_content` is on, and then only in spans.

How does the deep code reach the record without passing it through every function? A *context variable*: Python's way of keeping a value per request, even when many requests are running at once on one event loop. The middleware sets it when the request starts; anything during that request can call `current()` to get its record.

### The middleware: written once, when the response is really finished

```python title="gatey/telemetry.py"
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        rec, token, started = self.telemetry.start(headers.get(b"x-request-id", b"").decode("latin-1") or None)
        finished = False

        def finish() -> None:
            nonlocal finished
            if not finished:
                finished = True
                self.telemetry.finish(rec, started)

        async def wrapped_send(message):
            if message["type"] == "http.response.start":
                rec.status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), (b"x-request-id", rec.request_id.encode())]}
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finish()

        try:
            await self.app(scope, receive, wrapped_send)
        except BaseException:
            if rec.status is None:
                rec.error_code = rec.error_code or "client_disconnected"
            raise
        finally:
            if not finished and rec.status is not None and rec.error_code is None:
                rec.error_code = "client_disconnected"
            finish()
            _current.reset(token)
```

Three details make this correct:

1. **It wraps the whole app**, so a request refused by authentication (401) or with a malformed body (400) is logged too. A logger inside the chat handler would never see those: they're refused before the handler runs.
2. **It finishes when the last body message has been sent**, not when the handler returns. For a stream, the handler returns at once and the stream runs for seconds afterwards; this way the line records the stream's real end and real token counts.
3. **The `finally`** means a request is logged even if the client disconnects halfway. Its record gets `error_code: "client_disconnected"`.

### Attempts come from the dispatcher

Chapter 05's dispatcher retries, opens circuits and falls back, all inside one call. To record each attempt, it reports one `Attempt` per try through a callback:

```python title="gatey/dispatch.py"
@dataclass(frozen=True)
class Attempt:
    """One provider attempt, reported to observability: what was tried, how it went, what comes next."""

    alias: str
    deployment: str
    number: int  # 1, 2, 3 ... across the whole request
    started: float  # wall clock, seconds
    ended: float
    outcome: Literal["ok", "error", "timeout", "skipped_open_circuit"]
    status: int | None  # the provider's error status, if any
    retry_delay: float | None  # the backoff this failure scheduled before the next try, if any
```

It reports from four places: after a success, after a failure that will be retried (with the backoff delay it chose), after a failure that ends the tries for that deployment, and when it skips a deployment whose circuit is open.

### Spans, with the standard's names

At the end of a request, gatey turns the record into one *request span* (kind `SERVER`: gatey is the server for the client's request) and one child span per attempt (kind `CLIENT`: gatey is the client of the provider), using the GenAI names from section 4:

```python title="gatey/telemetry.py"
        for a in rec.attempt_list:
            model = a.deployment.split("/", 1)[1]
            a_attrs: dict[str, Any] = {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": _provider_name(self.config, a.deployment),
                "gen_ai.request.model": model,
                "gatey.alias": a.alias,
                "gatey.attempt": a.number,
                "gatey.outcome": a.outcome,
            }
            if a.status is not None:
                a_attrs["error.type"] = str(a.status)
            elif a.outcome == "timeout":
                a_attrs["error.type"] = "timeout"
            if a.retry_delay is not None:
                a_attrs["gatey.retry_delay_s"] = round(a.retry_delay, 4)
            if a.outcome == "ok":
                a_attrs["gen_ai.response.model"] = model
                if rec.prompt_tokens is not None:
                    a_attrs["gen_ai.usage.input_tokens"] = rec.prompt_tokens
                if rec.completion_tokens is not None:
                    a_attrs["gen_ai.usage.output_tokens"] = rec.completion_tokens
            child = self.tracer.start_span(
                f"chat {model}", context=parent, kind=SpanKind.CLIENT, start_time=int(a.started * _NS), attributes=a_attrs
            )
            if a.outcome not in ("ok",):
                child.set_status(Status(StatusCode.ERROR))
            child.end(end_time=int(a.ended * _NS))
```

Only attributes defined by the standard use the `gen_ai.` prefix. Everything gatey-specific (the alias, the attempt number, the backoff) uses `gatey.`, so it can't clash with a future version of the standard. The fake provider has no well-known name, so it reports `gatey.fake`; the conventions allow a custom value when none of theirs applies.

### Run it: one request, traced end to end

Ask the alias whose primary deployment always fails (chapter 05), with a request id you choose:

```bash
curl -s localhost:4100/v1/chat/completions -H "Authorization: Bearer $GATEY_KEY" \
  -H 'content-type: application/json' -H 'x-request-id: ch10-demo-1' \
  -d '{"model":"gatey-primary-broken","messages":[{"role":"user","content":"In one sentence: what is a tent footprint?"}],"max_tokens":60}'
```

The response headers carry `x-request-id: ch10-demo-1`, `x-gatey-attempts: 4` and `x-gatey-deployment: ollama/llama3.2:3b`. The log line for it:

```text
{"ts":1797342966.463,"request_id":"ch10-demo-1","key_id":"key_97d70c31","team":"support","alias":"gatey-primary-broken","deployment":"ollama/llama3.2:3b","attempts":4,"status":200,"error_code":null,"stream":false,"cache":null,"prompt_tokens":35,"completion_tokens":43,"cost_usd":2.07e-05,"guardrail":null,"latency_s":1.94485}
```

It says what happened in one line: four attempts, answered by the fallback, 2 seconds, $0.0000207. It doesn't say *why* it took four attempts. That's what the trace is for. `examples/ch10/trace_view.py` prints one request's spans as a timeline:

```text
chat gatey-primary-broken  [SERVER]  0 → 1945 ms  status 200, attempts 4, answered by ollama/llama3.2:3b
  #1 chat error500      [CLIENT]      12 →     12 ms  gatey.fake error error.type=500, then wait 176 ms
  #2 chat error500      [CLIENT]     190 →    190 ms  gatey.fake error error.type=500, then wait 413 ms
  #3 chat error500      [CLIENT]     605 →    605 ms  gatey.fake error error.type=500
  #4 chat llama3.2:3b   [CLIENT]     606 →   1938 ms  ollama     ok    tokens 35 in / 43 out
```

Reading it line by line:

1. Attempt 1 fails at 12 ms. The dispatcher picks a backoff: with `backoff_base_s: 0.5`, the first wait is a random value between 0 and 0.5 s. It drew **176 ms**.
2. Attempt 2 starts at 190 ms: 12 + 176 = 188, plus 2 ms of overhead. It fails too. The second wait is random between 0 and 1.0 s; it drew **413 ms**.
3. Attempt 3 starts at 605 ms (190 + 413 = 603). It fails, and this is the third failure in a row, which is `breaker_threshold: 3`. The circuit opens, so there's no "then wait": retrying something just declared broken would be pointless.
4. Attempt 4 goes to the fallback alias at 606 ms and takes 1.3 s on the local model. All the failing took 0.6 s; most of the request's time was the real answer.

The server's own log says the same thing in prose, which is a useful cross-check:

```text
2026-12-15 08:56:04,530 INFO gatey.dispatch: retry fake/error500 in 0.18s after 500: fake provider: internal server error
2026-12-15 08:56:04,708 INFO gatey.dispatch: retry fake/error500 in 0.41s after 500: fake provider: internal server error
2026-12-15 08:56:05,123 WARNING gatey.dispatch: circuit open: fake/error500 (after 3 failures; cool-down 30.0s)
2026-12-15 08:56:05,123 INFO gatey.dispatch: fallback: gatey-primary-broken -> gatey-small
```

### Metrics: the wall board

The log answers "what happened to *this* request?". Metrics answer "what is happening to *all* of them?", cheaply, because they're just a few running numbers. gatey keeps seven, in the format Prometheus (a widely used metrics system) reads:

```python title="gatey/telemetry.py"
        self.requests = Counter("gatey_requests", "Requests by alias and HTTP status", ["alias", "status"], registry=r)
        self.seconds = Histogram("gatey_request_seconds", "Request latency", ["alias"], registry=r)
        self.tokens = Counter("gatey_tokens", "Tokens by alias and kind (input, output)", ["alias", "kind"], registry=r)
        self.cost = Counter("gatey_cost_usd", "Spend in USD by team", ["team"], registry=r)
        self.cache = Counter("gatey_cache", "Cache results by alias", ["alias", "result"], registry=r)
        self.attempts = Counter("gatey_provider_attempts", "Provider attempts", ["deployment", "outcome"], registry=r)
        self.circuit = Gauge("gatey_circuit_open", "1 while a deployment's circuit is open", ["deployment"], registry=r)
```

Every label here has a small, fixed set of values: aliases, statuses, deployments, teams. There's deliberately no `key_id` label. With one series per key, a gateway with 10,000 keys would multiply every metric by 10,000. Per-key detail belongs in the log, where one more line costs almost nothing.

Before any request, `GET /metrics` shows none of these series at all: a labelled counter appears only once something has been counted under its labels. After the traced request above, two plain questions to `gatey-small`, and one request with a wrong key:

```text
gatey_requests_total{alias="gatey-primary-broken",status="200"} 1.0
gatey_requests_total{alias="gatey-small",status="200"} 2.0
gatey_requests_total{alias="-",status="401"} 1.0
gatey_tokens_total{alias="gatey-primary-broken",kind="input"} 35.0
gatey_tokens_total{alias="gatey-primary-broken",kind="output"} 43.0
gatey_tokens_total{alias="gatey-small",kind="input"} 74.0
gatey_tokens_total{alias="gatey-small",kind="output"} 78.0
gatey_cost_usd_total{team="support"} 5.93e-05
gatey_provider_attempts_total{deployment="fake/error500",outcome="error"} 3.0
gatey_provider_attempts_total{deployment="ollama/llama3.2:3b",outcome="ok"} 3.0
gatey_circuit_open{deployment="fake/error500"} 1.0
gatey_circuit_open{deployment="ollama/llama3.2:3b"} 0.0
```

Working through it:

- **Requests:** 1 + 2 + 1 = 4, one per log line. The 401 has alias `-`: authentication failed before gatey looked at the body, so it never learned which alias was asked for.
- **Tokens:** the two `gatey-small` questions used 37 input tokens each, 74 in total, and 39 output tokens each, 78 in total.
- **Cost:** `llama3.2:3b` has illustrative prices of $0.10 per million input tokens and $0.40 per million output tokens (chapter 08). The traced request: 35 × 0.10 / 1,000,000 + 43 × 0.40 / 1,000,000 = 0.0000035 + 0.0000172 = **0.0000207**. Each small question: 37 × 0.10 / 1,000,000 + 39 × 0.40 / 1,000,000 = 0.0000037 + 0.0000156 = **0.0000193**. Total: 0.0000207 + 2 × 0.0000193 = **0.0000593**, the `5.93e-05` shown.
- **Attempts:** three errors on `fake/error500`; three successes on `llama3.2:3b` (one fallback and two direct).
- **Circuit:** `fake/error500` is open (1), and will stay open for its 30 s cool-down.

Notice that the metrics can't tell you *which* request was slow or *which* team's key was wrong. They tell you that something is happening, and the log and traces tell you what.

### What is never recorded

Recording everything that passes through a gateway would make the log the most valuable thing to steal. gatey's test suite (`test_no_secrets_or_content_in_any_sink`) sends requests that succeed, fail authentication with a made-up key, fail at the provider, are cut mid-stream and are rate-limited, all with a marker word in the message. Then it searches the log file, the span file and `/metrics` for the virtual key, the made-up key, the provider's API key and the marker word, and expects to find none of them.

Content capture exists for debugging, as the standard allows: with `capture_content: true`, the request span gets `gen_ai.input.messages` and `gen_ai.output.messages`. It's off by default and only affects spans, never the log line. Chapter 11 shows that even then, text that guardrails removed is never captured.

## Self-check

1. Why does gatey write the log line from a middleware rather than at the end of the chat handler?
2. In the trace, why is there no "then wait" after attempt 3?
3. Why isn't `key_id` a label on any metric, when it is in every log line?
4. Using the chapter's prices, what would a request with 100 input tokens and 50 output tokens on `llama3.2:3b` cost?
5. Why does gatey use `gatey.retry_delay_s` instead of a `gen_ai.` name for the backoff?

<details><summary>Answers</summary>

1. Two reasons. Requests refused before the handler runs (401, 400) would never be logged. And for a stream, the handler returns before the stream has finished, so the token counts and the real duration aren't known yet.
2. Attempt 3 was the third failure in a row, which opened the circuit. The dispatcher doesn't wait to retry a deployment it has just declared broken; it moves straight to the fallback.
3. Each label value creates a separate series. One series per key would multiply the size of every metric by the number of keys. The log can hold one line per request cheaply, so per-key detail goes there.
4. 100 × 0.10 / 1,000,000 + 50 × 0.40 / 1,000,000 = 0.00001 + 0.00002 = **$0.00003**.
5. The `gen_ai.` names belong to the OpenTelemetry standard. A name gatey invented could clash with one the standard adds later, so gatey's own attributes have their own prefix.

</details>

## Key terms

- **One record per request**, filled in by every stage, written out once, three ways.
- **Log line**: find a request. **Trace**: see its steps. **Metrics**: see all requests.
- **Low-cardinality labels** only; per-key detail lives in the log.
- **Secrets never, content only on request**: the default is to record ids, counts and timings, not text.

## Sources

- Anthropic, "A postmortem of three recent issues" (17 September 2025): <https://www.anthropic.com/engineering/a-postmortem-of-three-recent-issues>
- OpenTelemetry, GenAI semantic conventions, client inference spans: <https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-inference.md>
- OpenTelemetry, GenAI semantic conventions, overview ("Recording content on attributes"): <https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/README.md>
