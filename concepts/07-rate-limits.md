# 07 · Rate limits: how much, how fast?

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [06 Virtual keys](06-virtual-keys.md)** · **Next: [08 Cost and budgets](08-cost.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Rate limit** | A cap on how much one caller may use per unit of time. | `--rpm`, `--tpm` |
| **RPM / TPM** | Requests per minute / tokens per minute. | `x-ratelimit-remaining-requests`, `-tokens` |
| **Token bucket** | A counter that refills at a steady rate up to a maximum; each use takes some out. | `bucket_level` |
| **Burst** | Many requests in a short moment. A bucket allows a burst up to its capacity. | capacity = one minute's allowance |
| **Estimate, then settle** | Reserve a guess of the tokens before the call (the real number isn't known yet), then correct it afterwards. | `acquire` and `settle` |
| **429 and `Retry-After`** | "Too many requests", plus how many seconds to wait. | `rate_limit_exceeded` |
| **Noisy neighbour** | One caller using so much of a shared resource that everyone else suffers. | the reason for per-key limits |

## 1. The idea in one sentence

**Give each key a bucket of requests and a bucket of tokens that refill steadily; a call takes from both, and when either is empty the caller is told exactly how long to wait.**

## 2. An analogy: a water tank with a tap

Each key has a tank. A thin pipe refills it at a steady rate. It can never hold more than full. Every request draws some water out.

- If the tank is full, you can draw a lot at once (a **burst**).
- If it's empty, you wait for the pipe to refill it. How long is simple to work out: what you need, divided by the refill rate.
- Leave it alone for an hour and it's still only full, not overflowing: unused capacity doesn't pile up.

**Where the analogy breaks:** with water, you know how much you'll draw before you open the tap. With a language model, you only know how many tokens a request used *after* it has finished. So gatey draws an estimate first, then pours back what wasn't used.

## 3. The generic architecture

```mermaid
sequenceDiagram
    participant App
    participant GW as gatey
    participant DB as buckets (SQLite)
    participant M as model
    App->>GW: request (key, max_tokens)
    GW->>DB: refill both buckets for the time passed
    alt a bucket is short
        GW-->>App: 429 + Retry-After
    else enough in both
        GW->>DB: take 1 request + estimated tokens
        GW->>M: call
        M-->>GW: answer + real token usage
        GW->>DB: settle: give back estimate − real
        GW-->>App: 200 + x-ratelimit-remaining-*
    end
```

*In words: first, gatey refills the key's two buckets for the time since they were last touched. If either is short, the app gets a 429 telling it how long to wait. Otherwise gatey takes one request and an estimate of the tokens, calls the model, and gives back whatever the estimate overshot once the real usage is known.*

## 4. A real example: how providers limit you

Provider limits work the same way, which is why the gateway needs its own: one busy app can use up the whole organisation's provider limit and cause 429s for every other app, the noisy-neighbour problem.

Anthropic's rate-limit documentation says: "The API uses the token bucket algorithm to do rate limiting. This means that your capacity is continuously replenished up to your maximum limit, rather than being reset at fixed intervals." It also warns that limits may be enforced over shorter periods than a minute: "a rate of 60 requests per minute (RPM) might be enforced as 1 request per second."

OpenAI's guide shows why both requests *and* tokens are limited, and how either can run out first: "you might send 20 requests with only 100 tokens to the ChatCompletions endpoint and that would fill your limit (if your RPM was 20), even if you didn't send 150k tokens (if your TPM limit was 150k) within those 20 requests."

gatey uses the same two-bucket design, per virtual key. Set each key's limits so that the keys' totals stay under your provider limits, and no single app can starve the others.

Sources: [Anthropic, Rate limits](https://platform.claude.com/docs/en/api/rate-limits) · [OpenAI, Rate limits](https://platform.openai.com/docs/guides/rate-limits)

## 5. Tutorial: a burst, and estimate-then-settle

### The bucket

```python title="gatey/limits.py"
def bucket_level(level: float, updated: float, now: float, capacity: float, per_minute: float) -> float:
    """The bucket refills at `per_minute` per 60 s, and never holds more than `capacity`."""
    return min(capacity, level + (now - updated) * per_minute / 60)
```

That's the whole algorithm. gatey stores two numbers per bucket (the level, and when it was last updated) and works out the current level whenever it's needed. No timer runs in the background.

gatey sets `capacity` equal to the per-minute rate, so a key can use a whole minute's allowance in one burst. (As the Anthropic quote shows, a provider might choose a smaller capacity and so allow smaller bursts.)

### Taking from it

```python title="gatey/limits.py"
            if req is not None and req < 1:
                raise RateLimited("requests", (1 - req) * 60 / rpm)
            if tok is not None and tok < estimated_tokens and tok < tpm:
                # a request bigger than the whole bucket only waits for a full bucket
                raise RateLimited("tokens", (min(estimated_tokens, tpm) - tok) * 60 / tpm)
```

Two details:

- The wait is exact: what's missing, divided by the refill rate.
- A request bigger than the whole bucket would otherwise wait forever. Instead it only waits for a *full* bucket, then goes through and leaves the level below zero, and the next requests wait for it to refill.

All of this runs inside one SQLite `BEGIN IMMEDIATE` transaction, so two gatey processes sharing the database can't both take the last request. `tests/test_limits.py::test_two_connections_share_buckets` checks exactly that.

### The estimate

```python title="gatey/limits.py"
def estimate_tokens(req: ChatRequest) -> int:
    """A rough rule of thumb: ~4 characters per token for the input, plus the most it may write."""
    return input_tokens(req) + (req.max_tokens or 256)
```

"About 4 characters per token" is a rough rule of thumb for English text, not a measurement. It doesn't need to be exact, because the estimate gets corrected.

### Settling

```python title="gatey/limits.py"
    def settle(self, res: Reservation | None, actual_tokens: int | None) -> None:
        """Correct the estimate: give back what wasn't used (all of it if the call never happened)."""
        if res is None or res.tpm is None:
            return
        refund = res.estimated_tokens - (actual_tokens or 0)
        with transaction(self.conn):
            now = self.clock()
            level = self._read(res.key_id, "tok", res.tpm, now)
            self._write(res.key_id, "tok", min(res.tpm, level + refund), now)
```

And it must run however the call ends:

```python title="gatey/limits.py"
async def settled(limiter: RateLimiter | None, res: Reservation | None, call: Awaitable[T], on_success: bool = True) -> T:
    """Await `call`; settle the reservation on every exit: success, error and cancellation.

    on_success=False: on success, leave settling to someone else (a stream settles when it ends).
    """
    try:
        out = await call
    except BaseException:
        if limiter is not None:
            limiter.settle(res, None)
        raise
```

`except BaseException` catches cancellation too: when the client disconnects, the call is cancelled, and without this the reserved tokens would never come back. (Chapter 05 met the same kind of bug: a circuit breaker's trial slot that was never released.) A stream settles when it ends, with its real usage, or with an estimate of what was sent if it was cut.

Configuration: `limits: {enabled: true}` in `ops/gatey.yaml`, plus a key's own `--rpm` and `--tpm`. Keys without limits, and with no `default_rpm` / `default_tpm` in the config, are unlimited.

### Run it: a burst

```bash
uv run gatey keys create --name burst --team support --rpm 3
# then 5 requests in a row to gatey-echo with that key
```

```text
HTTP/1.1 200 OK x-ratelimit-remaining-requests: 2
HTTP/1.1 200 OK x-ratelimit-remaining-requests: 1
HTTP/1.1 200 OK x-ratelimit-remaining-requests: 0
HTTP/1.1 429 Too Many Requests retry-after: 20
HTTP/1.1 429 Too Many Requests retry-after: 20
```

Step by step, with `rpm: 3` (capacity 3, refilling 3 per 60 s, so one request every 20 s):

| Request | Level before | Outcome | Level after |
| --- | --- | --- | --- |
| 1 | 3 (a new bucket starts full) | 200 | 2 |
| 2 | 2 | 200 | 1 |
| 3 | 1 | 200 | 0 |
| 4 | 0 | 429: missing 1 − 0 = 1 request; 1 × 60 / 3 = **20 s** | 0 (a refused request takes nothing) |
| 5 | ≈ 0 | 429, 20 s | ≈ 0 |

(The five requests took a few milliseconds, so the refill in between was a tiny fraction of a request, and `Retry-After` rounds up to whole seconds.)

About ten seconds later, the same key got:

```text
{"error":{"message":"rate limit exceeded (requests per minute); retry after 10.5s","type":"rate_limit_error","code":"rate_limit_exceeded"}}
```

Half the wait had passed, so the bucket held about 0.48 of a request, and the remaining wait was (1 − 0.475) × 20 s ≈ 10.5 s.

### Run it: estimate, then settle

A key with `--tpm 1000`, and two requests to the real `gatey-small` model with `max_tokens: 300`:

```text
HTTP/1.1 200 OK
x-ratelimit-remaining-tokens: 696
usage:{"prompt_tokens":29,"completion_tokens":4,"total_tokens":33}}
HTTP/1.1 200 OK
x-ratelimit-remaining-tokens: 668
usage:{"prompt_tokens":29,"completion_tokens":4,"total_tokens":33}}
--- the token bucket after both
tok|941.0
```

Worked through:

1. **Estimate for request 1:** the message "Name one planet." is 16 characters, so ⌈16 / 4⌉ = 4, plus `max_tokens` 300 = **304**. The bucket goes 1000 → 696, and the header reports **696**.
2. **Settle:** the real usage was 33 tokens, so 304 − 33 = 271 tokens come back: 696 + 271 = **967**.
3. **Request 2** takes another 304: 967 − 304 = 663, plus a few tokens refilled in the moment between the two requests (1000 per minute is about 17 per second), which gives the **668** reported.
4. **After settling request 2** and a little more refill time, the bucket stands at **941**: 1000 − 33 − 33 = 934, plus about 7 tokens of refill.

So the headers show the *pessimistic* number while a request is in flight, and the bucket ends up charged only for what was really used. Without settling, these two tiny answers would have cost 608 of the key's 1000 tokens per minute instead of 66.

## Self-check

1. A key has `rpm: 6`. It's just used its last request. How long until the next one is allowed?
2. Why must a request bigger than the whole token bucket be let through when the bucket is full?
3. Why does gatey reserve an *estimate* of the tokens before the call?
4. What would go wrong if `settled` caught `Exception` instead of `BaseException`?
5. Your provider limit is 400,000 tokens per minute and four apps share it. What `--tpm` would you give each?

<details><summary>Answers</summary>

1. One request refills every 60 / 6 = 10 s, so 10 s.
2. Otherwise it could never run at all, however long it waited.
3. The real number is only known after the call; reserving a pessimistic guess stops many concurrent requests from overshooting the limit together.
4. A cancelled call (client disconnected) raises `CancelledError`, which isn't an `Exception`. Its reservation would never be returned, and the key would slowly lose capacity.
5. At most 100,000 each, so that together they can't exceed the provider limit. You could give a busier app more and quieter ones less, as long as the total stays under 400,000.

</details>

## Key terms

- **Token bucket**: refills steadily up to a capacity; each use takes some out.
- **RPM / TPM**: two buckets per key, for requests and for tokens.
- **Estimate, then settle**: reserve a guess, correct it with the real usage.
- **`Retry-After`**: the exact wait, worked out from the shortfall and the refill rate.

## Sources

- Anthropic, "Rate limits": <https://platform.claude.com/docs/en/api/rate-limits>
- OpenAI, "Rate limits": <https://platform.openai.com/docs/guides/rate-limits>
