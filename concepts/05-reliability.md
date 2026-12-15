# 05 · Reliability: timeouts, retries, circuit breakers and fallbacks

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [04 Routing](04-routing.md)** · **Next: [06 Virtual keys](06-virtual-keys.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Transient failure** | A failure that will probably go away if you try again shortly: a dropped connection, an overloaded server. | `retryable=True` on `ProviderError` |
| **Timeout** | The longest the gateway will wait for an answer before treating the call as failed. | `timeout_s: 30` |
| **Retry** | Sending the same request again after a failure. | `max_retries: 2` |
| **Backoff** | Waiting longer before each retry. | `backoff_base_s`, `backoff_cap_s` |
| **Jitter** | Adding randomness to the wait, so many clients don't all retry at the same moment. | `backoff_delay` |
| **`Retry-After`** | A header in which a provider says how many seconds to wait before trying again. | `retry_after` |
| **Circuit breaker** | A switch that stops calling something that keeps failing, then tries it again, once, after a cool-down. | `CircuitBreaker` |
| **Fallback** | Moving on to a different alias, and so a different model, when everything behind the first one has failed. | `fallbacks: [gatey-small]` |
| **Retry storm** | Retries piling up on a struggling service until they are most of its load. | section 4 |

## 1. The idea in one sentence

**A gateway turns one request into several chances (retry the same deployment a few times with growing, randomised waits; skip deployments that are clearly broken; then fall back to a different model), and it has to do this without making a struggling provider's problems worse.**

## 2. An analogy: phoning a busy office

You call a colleague's office and get an engaged tone.

- **Retry with backoff:** you try again in a minute, then in two, then in four. You don't redial every second.
- **Jitter:** if a whole department needs that office, it helps that everyone waits a *slightly different* time; otherwise all fifty callers redial at exactly 10:01 and jam the line again.
- **`Retry-After`:** the receptionist says "try after three o'clock". You do, rather than guessing.
- **Circuit breaker:** after the third engaged tone, you stop calling for half an hour. Then you try once. If it rings, carry on as normal; if not, wait another half hour.
- **Fallback:** meanwhile, you ask a different colleague who can also answer the question, even if their answer is a little different.

**Where the analogy breaks:** you know your colleague. A gateway can't tell a server that is down from one that is just slow, or a failure that will clear in a second from one that will last an hour. Every rule in this chapter is a guess that works well on average and badly in some specific case.

## 3. The generic architecture

```mermaid
flowchart TD
    S[request for alias A] --> NEXT[next deployment<br/>in router order]
    NEXT --> BR{its circuit<br/>breaker allows?}
    BR -->|no: open| NEXT
    BR -->|yes| CALL[call it, with a timeout]
    CALL -->|success| OK[record success,<br/>return the answer]
    CALL -->|failure| KIND{retryable?<br/>429, 5xx, timeout}
    KIND -->|no: 4xx| NEXT
    KIND -->|yes| STRIKE[breaker strike]
    STRIKE --> MORE{retries left,<br/>breaker still closed,<br/>Retry-After within cap?}
    MORE -->|yes| WAIT[wait: backoff with jitter,<br/>at least Retry-After] --> CALL
    MORE -->|no| NEXT
    NEXT -->|none left| FB{fallback<br/>alias?}
    FB -->|yes| NEXT
    FB -->|no| ERR[return the last error]
```

*In words: the gateway goes through the deployments in the router's order. It skips any whose breaker is open. It calls one with a timeout. Success ends the search. A failure that isn't worth retrying (the request itself is wrong) moves straight to the next deployment. A retryable failure counts against the breaker and, if retries remain, waits a random, growing time and tries again. When an alias's deployments are used up, the gateway moves to the alias's fallbacks. If everything fails, the client gets the last error.*

Which failures are worth retrying:

| Failure | Retry? | Why |
| --- | --- | --- |
| `429` rate limited | yes, after `Retry-After` | the provider asked you to slow down, not to stop |
| `500`, `502`, `503`, `529` overloaded | yes, with backoff | usually transient |
| timeout | yes, with backoff | but each one has already cost `timeout_s` of the user's time |
| `400`, `401`, `404` | **no** | the same request will fail the same way; and it says nothing about the deployment's health, so it doesn't count against the breaker |

## 4. A real example: retries that make outages worse

Amazon's Builders' Library article "Timeouts, retries, and backoff with jitter" puts the danger bluntly: "retries are selfish. Retries are a way for clients to assert the importance of their request and demand that the service spend more of its resources to handle it." It gives a worked case: "Consider a system where the customer's call causes a five-deep stack of service calls. It ends with a query to a database, and three retries at each layer. What happens when the database starts failing queries under load? If each layer retries independently, the load on the database will increase 243x, making it unlikely to ever recover."

243 is 3⁵: three tries at each of five layers, multiplied. A gateway is one more layer. If the app retries 3 times, and the gateway retries 3 times, and the provider's own SDK retries 3 times, one user request can become 27 calls to a provider that is already failing.

The fix for **when** to retry comes from an earlier AWS Architecture Blog post by Marc Brooker (2015), "Exponential Backoff and Jitter". It compares strategies and names the one gatey uses "Full Jitter": wait a random time between zero and an exponentially growing ceiling. The randomness matters because clients that failed together otherwise retry together, in synchronised waves.

The fix for **whether** to call at all is the circuit breaker. Martin Fowler describes it: "You wrap a protected function call in a circuit breaker object, which monitors for failures. Once the failures reach a certain threshold, the circuit breaker trips, and all further calls to the circuit breaker return with an error, without the protected call being made at all." After a timeout, a "half open" state allows "a real call as trial to see if the problem is fixed".

Providers document their side of this too. Anthropic's error reference lists `529 overloaded_error`, "The API is temporarily overloaded", and, importantly, a `429` caused by reaching a spend cap "has no `retry-after` header and keeps failing until access resumes." That's a "retryable" status code that retrying will never fix. Without a breaker, a gateway would keep retrying it on every request.

Sources: [AWS Builders' Library, Timeouts, retries, and backoff with jitter](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) · [AWS Architecture Blog, Exponential Backoff and Jitter](https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/) · [Martin Fowler, CircuitBreaker](https://martinfowler.com/bliki/CircuitBreaker.html) · [Anthropic, Errors](https://platform.claude.com/docs/en/api/errors)

## 5. Tutorial: break the primary and watch

### Backoff with full jitter

```python title="gatey/reliability.py"
def backoff_delay(attempt: int, base: float, cap: float, rng: random.Random) -> float:
    """"Full jitter": a random wait between 0 and an exponentially growing ceiling.

    attempt 0 -> up to base, 1 -> up to 2*base, 2 -> up to 4*base ... never above cap.
    The randomness spreads out clients that failed at the same moment, so they
    don't all retry at the same moment too.
    """
    return rng.uniform(0, min(cap, base * 2**attempt))
```

With gatey's settings (`backoff_base_s: 0.5`, `backoff_cap_s: 8`):

| Retry after attempt | Ceiling | Wait is a random value in |
| --- | --- | --- |
| 0 | 0.5 × 2⁰ = 0.5 s | 0 – 0.5 s |
| 1 | 0.5 × 2¹ = 1 s | 0 – 1 s |
| 2 | 0.5 × 2² = 2 s | 0 – 2 s |
| 5 | 0.5 × 2⁵ = 16 s, capped | 0 – 8 s |

On average the wait is half the ceiling. `tests/test_reliability.py::test_backoff_full_jitter_bounds` checks both the range and that average.

### The circuit breaker

```python title="gatey/reliability.py"
    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        if self._trial_in_flight or self.clock() - self.opened_at < self.cooldown_s:
            return False
        self._trial_in_flight = True
        return True
```

In plain words: closed means yes. Open means no, until the cool-down has passed. Then exactly one caller gets a yes (the trial call), and everyone else still gets a no until that trial reports success (close) or failure (open again, and restart the cool-down).

There is a third ending that's easy to forget: the trial call ends with **no verdict**. The request itself was bad (a 400), or the client disconnected and the call was cancelled. If nothing releases the trial slot then, `_trial_in_flight` stays `True` forever and the deployment is locked out for good, even after it recovers. gatey's first version had exactly that bug; the review before this chapter shipped found it. The breaker's `release()` method frees the slot, and `tests/test_dispatch.py` has a test for each case.

### The loop that ties it together

```python title="gatey/dispatch.py"
                    last = err
                    if not err.retryable:
                        breaker.release()
                        break  # the request's fault, not the deployment's: no retry, no breaker strike
                    was_open = breaker.state == "open"
                    breaker.record_failure()
                    if breaker.state == "open" and not was_open:
                        log.warning("circuit open: %s (after %d failures; cool-down %ss)", dep.key, breaker.failures, r.breaker_cooldown_s)
                    if breaker.state == "open":
                        break  # this failure opened the circuit: don't wait to retry something we just declared broken
                    if attempt == r.max_retries or (err.retry_after or 0) > r.backoff_cap_s:
                        break  # out of retries, or told to wait longer than we're willing to
                    delay = max(backoff_delay(attempt, r.backoff_base_s, r.backoff_cap_s, self.rng), err.retry_after or 0)
                    log.info("retry %s in %.2fs after %s: %s", dep.key, delay, err.status, err.message)
                    await self.sleep(delay)
```

In plain words, after a failed call:

| Check | If true |
| --- | --- |
| not retryable (a 4xx) | stop trying this deployment; no strike against it. `release()` frees the half-open trial slot if this was the trial, because a 4xx says nothing either way about whether the deployment has recovered |
| this failure opened the breaker | log it, and stop: retrying something just declared broken is pointless |
| out of retries, or `Retry-After` is longer than our cap | stop; the next deployment or fallback is better than waiting a minute |
| otherwise | wait the longer of the jittered backoff and `Retry-After`, then try again |

(The "breaker just opened" check was added after an earlier run of this tutorial. A failed trial call re-opened the breaker, and the loop still slept and logged "retry" before noticing. `tests/test_dispatch.py::test_no_backoff_sleep_once_breaker_opens` now pins the fix.)

### The setup

```yaml title="ops/gatey.yaml"
  gatey-primary-broken:
    deployments: [{provider: fake, model: error500}]
    fallbacks: [gatey-small]
```

`gatey-primary-broken` always fails with a 500. Its fallback is `gatey-small`, the real `llama3.2:3b` on Ollama. Reliability settings: `max_retries: 2`, `breaker_threshold: 3`, `breaker_cooldown_s: 30`.

### Run it

Start a fresh gatey (`uv run gatey serve`), so every breaker starts closed. Send three requests: two in quick succession, then a third after waiting 31 seconds:

```text
--- request 1
HTTP/1.1 200 OK
x-gatey-deployment: ollama/llama3.2:3b
x-gatey-attempts: 4
{… "model":"gatey-primary-broken", … "content":"Jupiter." …}
[0.598383s]
--- request 2
HTTP/1.1 200 OK
x-gatey-deployment: ollama/llama3.2:3b
x-gatey-attempts: 1
{… "content":"Mars." …}
[0.107730s]
--- (waiting 31 s for the cool-down)
--- request 3
HTTP/1.1 200 OK
x-gatey-deployment: ollama/llama3.2:3b
x-gatey-attempts: 2
{… "content":"Mars." …}
[0.275256s]
```

The command for each request was:

```bash
curl -si localhost:4100/v1/chat/completions -H 'content-type: application/json' \
  -d '{"model":"gatey-primary-broken","max_tokens":20,"messages":[{"role":"user","content":"Name one planet."}]}'
```

And gatey's log over the same time (shortened: the date and the logger name `gatey.dispatch` are removed):

```text
18:11:50,753 INFO    retry fake/error500 in 0.19s after 500: fake provider: internal server error
18:11:50,946 INFO    retry fake/error500 in 0.13s after 500: fake provider: internal server error
18:11:51,075 WARNING circuit open: fake/error500 (after 3 failures; cool-down 30.0s)
18:11:51,075 INFO    fallback: gatey-primary-broken -> gatey-small
18:11:51,390 INFO    fallback: gatey-primary-broken -> gatey-small
18:12:22,637 WARNING circuit open: fake/error500 (after 4 failures; cool-down 30.0s)
18:12:22,639 INFO    fallback: gatey-primary-broken -> gatey-small
```

### Walking through it

**Request 1: four attempts, 0.60 s.**

1. Attempt 1 at `fake/error500`: 500. Retryable, so strike 1. Wait a random time up to 0.5 s; it drew **0.19 s**.
2. Attempt 2: 500. Strike 2. Wait up to 1 s; it drew **0.13 s**. (Smaller than the first wait. That's jitter: the ceiling grew, but the draw is random.)
3. Attempt 3: 500. Strike 3 reaches `breaker_threshold: 3`: **circuit open**. No more retries here.
4. No other deployments behind `gatey-primary-broken`, so **fallback** to `gatey-small`. Attempt 4 at `ollama/llama3.2:3b` answers "Jupiter.".

The client got a normal answer. The only signs of trouble are `x-gatey-attempts: 4` and the 0.6 s wait.

**Request 2: one attempt, 0.11 s.** The breaker for `fake/error500` is open, so gatey doesn't call it at all. It goes straight to the fallback. That's the breaker's payoff: no wasted calls to a broken deployment, and the user waits a fifth as long.

**Request 3, after the 30 s cool-down: two attempts, 0.28 s.** The breaker allows one trial call. It fails (this fake provider never recovers), so the breaker opens again for another 30 s ("after 4 failures"), and gatey falls back. The trial cost this one user one extra call. In return, the gateway would have noticed at once if the provider had recovered.

Two more things to notice:

- **The breaker belongs to the deployment, not the alias.** Any other alias that uses `fake/error500` (for example `gatey-broken`) now skips it too. That's usually what you want: a dead server is dead for everyone.
- **Is the fallback answer as good?** Here, the "primary" was a fake, so yes. In real use, the fallback is often a smaller or different model. The response still says `"model": "gatey-primary-broken"`; only `x-gatey-deployment` tells the truth. Chapter 10 makes sure that truth is recorded, so quality checks can tell fallback answers apart.

### A retry storm, in numbers

These numbers are *illustrative*, not measured. Picture 100 requests per second reaching a provider that has just started failing every call:

| Who retries | Calls per second reaching the provider |
| --- | --- |
| nobody | 100 |
| gateway only, 3 tries | 300 |
| app (3 tries) and gateway (3 tries) | 900 |
| app, gateway and provider SDK, 3 tries each | 2,700 |
| gateway with a breaker (threshold 3) | 300 for a moment, then about 0 until each 30 s trial |

That's why retries belong in **one** layer, and why that layer needs a breaker. When apps adopt gatey, they should turn their own retries off, or down to one.

## Self-check

1. Why doesn't a `400` count as a strike against the circuit breaker?
2. Request 1 waited 0.19 s and then 0.13 s. Why is the second wait shorter, even though the backoff grows?
3. A provider answers `429` with `Retry-After: 60`. What does gatey do, and why?
4. After the breaker opened, why did request 2 take a fifth of the time of request 1?
5. An app has its own 3 retries and sits behind gatey (3 tries). How many calls can one failing user request cause?

<details><summary>Answers</summary>

1. A 400 is the request's fault. It says nothing about the deployment's health, and counting it would let one client's bad requests cut off everyone.
2. The ceiling grew (0.5 s to 1 s), but each wait is a random draw below its ceiling.
3. 60 s is above `backoff_cap_s` (8 s), so it stops retrying that deployment and moves to the next one or to the fallback, instead of making the user wait a minute.
4. Its open breaker meant no calls to the broken deployment and no backoff waits: straight to the fallback.
5. 3 × 3 = 9.

</details>

## Key terms

- **Full jitter**: wait a random time between 0 and an exponentially growing ceiling.
- **Circuit breaker**: closed, open and half-open; stops calls to something failing, and tests it again with one trial call.
- **Fallback chain**: aliases to try, in order, when everything behind the requested alias fails.
- **Retry storm**: retries at several layers multiplying the load on a failing service.

## Sources

- AWS Builders' Library, "Timeouts, retries, and backoff with jitter": <https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/>
- Marc Brooker, "Exponential Backoff and Jitter", AWS Architecture Blog, 4 March 2015: <https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/>
- Martin Fowler, "CircuitBreaker": <https://martinfowler.com/bliki/CircuitBreaker.html>
- Anthropic, "Errors": <https://platform.claude.com/docs/en/api/errors>
