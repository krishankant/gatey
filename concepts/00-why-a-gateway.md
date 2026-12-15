# 00 · Why a gateway

**[← Course plan](../COURSE_PLAN.md)** · **Next: [00a Why a separate LLM gateway? →](00a-why-a-separate-gateway.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Provider** | A company or program that runs a model and answers requests: OpenAI, Anthropic, a local Ollama. | `providers:` in `ops/gatey.yaml` |
| **API key** | A secret string that proves who is calling a provider and who pays. | `ANTHROPIC_API_KEY` |
| **Gateway** | One service that every model call goes through on its way to a provider. | the whole `gatey` package |
| **Model alias** | A name your app asks for ("gatey-small") that the gateway maps to a real model. | `models:` in `ops/gatey.yaml` |
| **Retry** | Trying a failed call again, usually after a short wait. | chapter 05 |
| **Fallback** | Using a different model when the first choice keeps failing. | chapter 05 |
| **Outage** | A period when a service doesn't answer, or answers only with errors. | this chapter's real example |

## 1. The idea in one sentence

**When every app talks to models directly, every app has to solve the same problems on its own (keys, retries, limits, cost, switching models, surviving an outage), and each one solves them a little differently. A gateway solves them once, in one place, for everyone.**

## 2. An analogy: the office post room

Picture a company where every employee posts their own parcels. Each one keeps their own stamps, picks a courier, decides what to do when the courier loses a parcel, and keeps (or doesn't keep) a receipt. When the courier goes on strike, every employee finds out separately, and each one has to choose a new courier and learn how it works.

Now give the company a **post room**. Employees drop parcels off and say "next-day, please". The post room holds the stamps, knows which courier is reliable this week, switches couriers when one is down, keeps every receipt, and stops the marketing team from spending the whole postage budget on Monday.

That post room is a gateway:

| Post room | Gateway |
| --- | --- |
| "Next-day, please" (not "use courier X") | the app asks for an alias, not a specific model |
| holds the stamps | holds the provider API keys |
| switches courier when one is on strike | falls back to another provider in an outage |
| keeps every receipt | logs every call: tokens, cost, latency |
| a postage budget per team | spending caps and rate limits per team |

**Where the analogy breaks:** an employee can walk to the post office if the post room is closed. An app behind a gateway can't: if the gateway is down, *every* app is down. A gateway removes many small risks and adds one big one. Chapter 12 is about that trade.

## 3. The generic architecture

Before, without a gateway:

```mermaid
flowchart LR
    A[App A<br/>support bot] -->|key 1, retry x3| P1[Provider 1]
    B[App B<br/>summariser] -->|key 2, no retry| P1
    C[App C<br/>batch job] -->|key 3, retry x10| P2[Provider 2]
    B -.->|copy of key 2<br/>in a config file| X((leaked?))
```

*In words: three apps each hold their own key and their own retry rule, and talk straight to a provider. Nobody sees the total traffic, and each app copes with failures in its own way.*

After, with a gateway:

```mermaid
flowchart LR
    A[App A] -->|"model: gatey-small"| G
    B[App B] -->|"model: gatey-small"| G
    C[App C] -->|"model: gatey-batch"| G
    subgraph G[Gateway]
        direction TB
        K[keys live here] --> R[route the alias<br/>to a real model]
        R --> RE[retry, fall back]
        RE --> L[log tokens and cost,<br/>enforce limits]
    end
    G --> P1[Provider 1]
    G --> P2[Provider 2]
    G --> P3[Local model]
```

*In words: the apps all speak one API to one gateway and ask for aliases. The gateway owns the keys, picks the real model, retries and falls back, and keeps the books. Changing a model, or surviving an outage, becomes a config change in one place.*

What changes for each problem:

| Problem | Without a gateway | With a gateway |
| --- | --- | --- |
| Keys | copied into every app, rotated in every app | live only in the gateway (ch06) |
| Different provider APIs | every app learns every API | apps speak one API; the gateway translates (ch01–03) |
| Switching models | change and redeploy every app | change one line of config (ch04) |
| Failures and outages | every app invents its own retry rule | one retry and fallback policy (ch05) |
| Limits | providers' limits are shared, but nobody sees the total | limits per app or team (ch07) |
| Cost | the bill arrives as one number | cost per key, per team, per model (ch08) |
| What happened? | logs scattered over every app | one log and one trace per call (ch10) |

## 4. A real example: one change takes down a whole provider

On **11 December 2024**, OpenAI's services were unavailable or badly degraded for over four hours. OpenAI's public write-up says that "between 3:16 PM PST and 7:38 PM PST on December 11, 2024, all OpenAI services experienced significant degradation or complete unavailability", covering ChatGPT, the API and Sora.

The cause, in their words, was "a new telemetry service configuration that unexpectedly generated massive Kubernetes API load across large clusters". Fixing it was slow because removing the faulty service needed access to the Kubernetes control plane, and the same overload blocked that access. The write-up calls this the "locked out effect".

Two lessons for us:

1. **An outage at a provider is an outage for every app that calls only that provider.** For more than four hours, an app that depended only on the OpenAI API couldn't answer. An app behind a gateway with a fallback to a second provider could have kept answering, with a different model.
2. **Every app had to discover and handle it on its own.** Some retried in a tight loop and added load. Some showed raw error messages to users. Some waited for a timeout on every request. With a gateway, the failure policy lives in one place and is decided before the outage, not during it.

The irony is worth noticing too: the outage was caused by a *central* piece of infrastructure (the Kubernetes control plane) that everything depended on. A gateway is also a central piece that everything depends on. Chapter 12 deals with that.

Source: [OpenAI status page write-up](https://status.openai.com/incidents/ctrsv3lwd797/write-up).

## 5. Tutorial: two apps, two sets of rules

The repository has two tiny apps in `examples/ch00/`, written as if by two different teams. Both call a local Ollama server directly, without a gateway.

```python title="examples/ch00/app_a.py"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")  # where the model lives
MODEL = "llama3.2:3b"  # which model, hard-coded


def ask(question: str) -> str:
    for attempt in range(3):  # app A's own retry rule: 3 tries, 1 s apart
```

```python title="examples/ch00/app_b.py"
BASE = os.environ.get("OLLAMA_URL", "http://localhost:11434")  # same setting, different name in code
MODEL_NAME = "qwen3.5:4b"  # a different model, chosen by this team


def summarise(text: str) -> str:
    # app B's own rule: no retry at all, 10 s timeout
```

In plain words: each app carries its own copy of three decisions: where the model lives, which model to use, and what to do when a call fails. The two teams made different choices, and nothing outside the apps knows what those choices are.

Run them (you need Ollama running, with `llama3.2:3b` and `qwen3.5:4b` pulled):

```text
$ uv run python examples/ch00/app_a.py "Name one colour."
app A: Blue.
$ uv run python examples/ch00/app_b.py
app B: Every Gateway vehicle comes equipped with a single front door.
```

(App B's summary of "Gateways put one front door before every model" is wrong. That's a small model at work, and a reminder that no gateway feature fixes a bad answer.)

Now simulate an outage by pointing both apps at an address where nothing is listening:

```text
$ OLLAMA_URL=http://localhost:9 uv run python examples/ch00/app_a.py
app A: attempt 1 failed: ConnectError
app A: attempt 2 failed: ConnectError
app A: attempt 3 failed: ConnectError
app A: gave up
$ OLLAMA_URL=http://localhost:9 uv run python examples/ch00/app_b.py
httpx.ConnectError: [Errno 61] Connection refused
```

### Walking through the outage

- **App A** retried three times, a second apart, and then gave up. Its users waited about three seconds for an error.
- **App B** crashed at once with a raw Python exception. Its users saw a stack trace, or whatever the code around it did with one.
- **Neither app had anywhere else to go.** Both knew about exactly one model server.
- **To fix this**, both teams must change their code: add a second provider, learn its API, agree on a retry rule, and redeploy. With ten apps, that's ten changes, made in a hurry, during an outage.

The rest of the course builds the alternative. By chapter 05, both apps will ask gatey for `gatey-small`. gatey retries with backoff, opens a circuit breaker on a dead server, and falls back to another model, and neither app changes.

## Self-check

1. Name three decisions that both apps in `examples/ch00/` had to make for themselves.
2. In OpenAI's December 2024 outage, why would an app behind a gateway with a fallback have kept answering?
3. What new risk does a gateway add that the apps didn't have before?
4. An app's users see a stack trace when the model server is down. Which row of the "what changes" table fixes that, and in which chapter?

<details><summary>Answers</summary>

1. Where the model server lives, which model to use, and what to do when a call fails (retry count, wait, timeout).
2. Because the gateway could send the request to a different provider when the first one failed. The app itself would have needed no change.
3. A single point of failure: if the gateway is down, every app behind it is down (chapter 12).
4. "Failures and outages", chapter 05 (retries, fallbacks, a clear error when everything fails).

</details>

## Key terms

- **Gateway**: one service between apps and model providers that owns keys, routing, failure handling, limits and logging.
- **Alias**: the name an app asks for; the gateway decides which real model serves it.
- **Fallback**: a backup model or provider used when the first choice fails.
- **Single point of failure**: a part that, when it fails, takes everything that depends on it down too.

## Sources

- OpenAI, "API, ChatGPT & Sora Facing Issues", incident write-up, 11 December 2024: <https://status.openai.com/incidents/ctrsv3lwd797/write-up>
