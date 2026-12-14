# 04 · Routing: aliases, load balancing, cheapest and fastest

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [03 Streaming](03-streaming.md)** · **Next: [05 Reliability →](05-reliability.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Deployment** | One real place a model runs: a provider plus a model name (and, in real life, a region or an account). | `{provider: ollama, model: "llama3.2:3b"}` |
| **Alias** | The name a client asks for. One alias can stand for several deployments. | `gatey-fast` |
| **Routing** | Deciding which deployment behind an alias gets this request. | `gatey/router.py` |
| **Load balancing** | Spreading requests over several deployments so no single one is overloaded. | the `weighted` strategy |
| **Weight** | How large a share of the traffic a deployment should get, relative to the others. | `weight: 3` and `weight: 1` |
| **Latency** | How long a call takes. | `record_latency` |
| **Moving average (EWMA)** | An average that gives recent measurements more say than old ones. | `ALPHA = 0.3` |

## 1. The idea in one sentence

**An alias can stand for several deployments, and a router decides, request by request, which one to try first and in what order to try the rest: by a fixed share of the traffic, by price, or by how fast each has been lately.**

## 2. An analogy: checkout lanes in a supermarket

A supermarket has several tills. Customers don't pick a till by its serial number. They just want to "pay", and a staff member points them to a lane.

- **Weighted:** the big lane with two cashiers gets twice as many customers as the small one.
- **Cheapest:** send customers to the self-checkout first, because it costs the shop least, and to a cashier only if it's busy or broken.
- **Fastest:** send customers to whichever lane has been moving quickest in the last few minutes.

And the order matters for what happens next. If a lane closes, the staff member already knows which one is next-best (chapter 05).

**Where the analogy breaks:** a staff member can see the queue. A router usually can't see a provider's queue. It sees only what its own requests experienced: how long they took and whether they failed. A busy provider looks the same as a slow one until a request comes back.

## 3. The generic architecture

```mermaid
flowchart LR
    R[request for<br/>alias gatey-fast] --> RT{router<br/>strategy?}
    RT -->|weighted| W[draw the first one<br/>by weight;<br/>the rest by weight]
    RT -->|cheapest| C[sort by<br/>price in + price out]
    RT -->|fastest| F[never-measured first,<br/>then lowest average latency]
    W --> L[ordered list<br/>of deployments]
    C --> L
    F --> L
    L --> D[dispatcher tries them<br/>in order, chapter 05]
    D -->|time each call| RT
```

*In words: the router turns an alias into an ordered list of deployments using the alias's strategy. The dispatcher tries them in that order. Each successful call's duration flows back to the router, which the `fastest` strategy uses next time.*

| Strategy | Good for | Watch out for |
| --- | --- | --- |
| **weighted** | splitting traffic over equal copies, or sending a small share to a new model to try it | randomness: a short run won't match the weights exactly |
| **cheapest** | the same quality from several prices | "cheapest" says nothing about quality; only put equivalent models in one alias |
| **fastest** | interactive traffic where waiting hurts | it chases the past: a deployment that was fast a minute ago may be overloaded now |

The router returns a whole **ordered list**, not just one pick, because the list is also the order for retrying other deployments when the first fails (chapter 05).

## 4. A real example: how a real gateway routes

LiteLLM is a widely used open-source gateway, and its router documentation lists the same families of strategy: "Weighted Pick, Rate Limit Aware, Least Busy, Latency Based, Cost Based". It recommends the simplest one: "We recommend using `simple-shuffle` (default) for best performance in production." That default picks "based on the provided Requests per minute (rpm) or Tokens per minute (tpm)"; "if `rpm` or `tpm` is not provided, it randomly picks a deployment", and "you can also set a `weight` param, to specify which model should get picked when."

Two lessons:

1. **Simple random choice by weight is the production default** in a real, widely deployed gateway, not a toy. Clever strategies cost something: they need measurements, and the measurements need to be shared between gateway instances. LiteLLM's docs mention Redis "as a way to track cooldown server and usage" for exactly that reason (chapter 13).
2. **Weights are usually derived from capacity.** LiteLLM weights by each deployment's requests-per-minute limit, so a deployment with twice the allowance gets twice the traffic. gatey's `weight` is the same idea, set by hand.

Source: [LiteLLM, Router: load balancing and routing](https://docs.litellm.ai/docs/routing)

## 5. Tutorial: one alias, two models

### The config

```yaml title="ops/gatey.yaml"
  gatey-fast:
    strategy: weighted
    deployments:
      - {provider: ollama, model: "llama3.2:3b", weight: 3}
      - {provider: ollama, model: "qwen3.5:4b", weight: 1}
```

In plain words: when a client asks for `gatey-fast`, three requests in four should go to `llama3.2:3b` first, and one in four to `qwen3.5:4b`.

### The router

```python title="gatey/router.py"
    def ordered(self, alias: str) -> list[Deployment]:
        m = self.config.models[alias]  # KeyError for an unknown alias
        deps = list(m.deployments)
        if m.strategy == "cheapest":
            return sorted(deps, key=lambda d: d.price_in + d.price_out)  # stable: ties keep config order
        if m.strategy == "fastest":
            # never-seen deployments first (-1), so each gets measured; then lowest average latency
            return sorted(deps, key=lambda d: self._latency.get(d.key, -1.0))
        live = [d for d in deps if d.weight > 0]
        first = self.rng.choices(live, weights=[d.weight for d in live])[0]
        rest = sorted((d for d in deps if d is not first), key=lambda d: -d.weight)
        return [first, *rest]
```

In plain words:

| Lines | Meaning |
| --- | --- |
| `cheapest` | sort by total price per million tokens; deployments with the same price keep the order they have in the config |
| `fastest` | a deployment with no measurement yet sorts first (its key is `-1`), so every deployment gets measured at least once; after that, the lowest average wins |
| `live = …` | a deployment with weight 0 is never drawn first: a way to keep a backup in the list without sending it traffic |
| `rng.choices(…)` | draw one deployment at random, with chances proportional to weight |
| `rest = …` | the others, heaviest first, as the order to try if the first one fails |

### Run it: 40 requests

With gatey running, `examples/ch04/split.py` sends 40 short requests to `gatey-fast` and counts the `x-gatey-deployment` header:

```python title="examples/ch04/split.py"
import collections, time, httpx
counts = collections.Counter()
t0 = time.time()
for i in range(40):
    r = httpx.post("http://localhost:4100/v1/chat/completions", timeout=120, json={
        "model": "gatey-fast", "max_tokens": 20,
        "messages": [{"role": "user", "content": f"Say the number {i}."}]})
    counts[r.headers["x-gatey-deployment"]] += 1
for dep, n in counts.most_common():
    print(f"{dep:24} {n:3}  ({n/40:.0%})")
print(f"40 requests in {time.time()-t0:.1f}s")
```

```text
$ uv run python examples/ch04/split.py
ollama/llama3.2:3b        29  (72%)
ollama/qwen3.5:4b         11  (28%)
40 requests in 130.5s
```

### Walking through the result

The configuration asked for 75% / 25%. We got 72% / 28%. Is the router wrong?

Work it out. Each request is a separate random draw with a 0.75 chance of `llama3.2:3b`. Over 40 draws:

- expected count: 40 × 0.75 = **30**
- spread (standard deviation of a binomial count): √(40 × 0.75 × 0.25) = √7.5 ≈ **2.7**
- so a count anywhere from about 30 − 2 × 2.7 ≈ 25 to 30 + 2 × 2.7 ≈ 35 is normal

We got 29, one below the expected 30 and well inside that range. Random routing matches its weights **on average**, and a short run wanders. The unit test checks the same thing over 4,000 draws, where the wander is much smaller: `tests/test_router.py::test_weighted_ratio` requires the share to be between 72% and 78%.

The run also took 130.5 s for 40 short requests: much longer than the under-a-second answer from `llama3.2:3b` in chapter 03. Weighted routing doesn't look at speed at all, so it kept sending a quarter of the traffic to the 4B model whatever its speed. If response time matters more than an even split, that's what the `fastest` strategy is for. (Where exactly the time went is a question for chapter 10's traces.)

### The moving average, step by step

For `fastest`, each deployment's latency is an **exponentially weighted moving average**, with `ALPHA = 0.3`:

```text
new average = 0.7 × old average + 0.3 × newest measurement
```

From `tests/test_router.py::test_ewma_math`:

| Call | Measured | Average after it |
| --- | --- | --- |
| first | 1.0 s | 1.0 (nothing to average with yet) |
| second | 2.0 s | 0.7 × 1.0 + 0.3 × 2.0 = **1.3 s** |

One slow call moves the average only part of the way (from 1.0 to 1.3, not to 2.0), so one unlucky request doesn't send all traffic elsewhere. A run of slow calls moves it steadily.

## Self-check

1. Why does the router return an ordered list rather than one deployment?
2. A team sets `weight: 0` on a deployment. What does that do, and why might they want it?
3. You see 33 of 40 requests go to the weight-3 deployment. Is something wrong?
4. Why do never-measured deployments sort first under `fastest`?

<details><summary>Answers</summary>

1. The rest of the list is the order to try other deployments when the first one fails (chapter 05).
2. It's never chosen first, but stays in the list as a last resort.
3. No. 33 is within about 30 ± 5.4, the normal range for 40 random draws.
4. Otherwise a deployment with no measurement might never be tried, and so never measured.

</details>

## Key terms

- **Deployment**: a provider and model that can serve requests.
- **Router**: turns an alias into an ordered list of deployments.
- **Weighted random routing**: choose at random with chances proportional to weights; correct on average, noisy in short runs.
- **EWMA**: a moving average that weights recent measurements more.

## Sources

- LiteLLM, "Router: load balancing, routing, retries, cooldowns and fallbacks": <https://docs.litellm.ai/docs/routing>
