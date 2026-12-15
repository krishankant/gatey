# 08 · Cost and budgets: who spent what?

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [07 Rate limits](07-rate-limits.md)** · **Next: [09 Caching](09-caching.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Price per million tokens** | How providers price models: one rate for input (prompt) tokens, a higher one for output (completion) tokens. | `price_in`, `price_out` |
| **Spend ledger** | A table with one row per answered request: who, which model, how many tokens, what it cost. | the `spend` table |
| **Chargeback** | Sending each team the bill for what it used. | `gatey spend --by team` |
| **Budget** | A cap on spend per day, per key or per team. | `--budget`, `budgets.teams` |
| **UTC day** | A calendar day in Coordinated Universal Time, the same for everyone wherever they are. | budgets reset at 00:00 UTC |
| **Estimated row** | A ledger row for a stream that ended without a usage report, filled in with an estimate. | `estimated = 1` |
| **Illustrative price** | A made-up price used only so there are numbers to work with. | the Ollama prices in `ops/gatey.yaml` |

## 1. The idea in one sentence

**Price every answered call from the tokens it really used, write one ledger row per request with who made it, and refuse new calls once a key or team has spent its daily budget.**

## 2. An analogy: a company card with a monthly limit

Each employee gets a card. Every purchase lands on a statement with the employee's name and department. Finance can total it by person or by department. Each card has a limit, and once that's reached the next purchase is declined until the month resets.

- The **statement** is the spend ledger.
- **Totals by department** are chargeback.
- **The card limit** is a budget.

**Where the analogy breaks:** a card reader knows the price before you pay. A model call's price is only known afterwards, once you see how many tokens it wrote. So gatey checks the budget *before* the call, using what's been spent so far, and the call that crosses the line still goes through. A budget can be overshot by at most one call's cost.

## 3. The generic architecture

```mermaid
flowchart LR
    R[request<br/>with key] --> B{spent today<br/>under the key's and<br/>team's budgets?}
    B -->|no| X[429 budget_exceeded<br/>Retry-After: until 00:00 UTC]
    B -->|yes| C[call the model]
    C --> U[usage: tokens in, tokens out]
    U --> P[cost = in × price_in + out × price_out<br/>from the deployment that answered]
    P --> L[(spend ledger:<br/>one row per request)]
    L --> REP[reports by key, team,<br/>alias, deployment]
    L -.->|next request| B
```

*In words: before calling, gatey adds up what this key and its team have spent today (UTC) and refuses if either is at its budget. After the call, it prices the real token usage with the answering deployment's prices and writes one row to the ledger. The same ledger feeds the reports and the next request's budget check.*

## 4. A real example: someone else's bill

In May 2024, Sysdig's threat research team described an attack they named "LLMjacking". Attackers who had stolen cloud credentials used them to reach the victim's hosted language models, which in that case was Anthropic's Claude on AWS. The researchers found "evidence of a reverse proxy for LLMs being used to provide access to the compromised accounts, suggesting a financial motivation": the attackers were reselling access and the victim was paying for it.

Sysdig estimated the worst case: "If undiscovered, this type of attack could result in over $46,000 of LLM consumption costs per day for the victim." That figure is Sysdig's own estimate, worked from Claude 2's prices at the time and the maximum quota across several regions. It is not a bill anyone actually received.

The lessons for a gateway:

- **Someone has to be looking.** The attack worked because nobody noticed the spend. A ledger that totals by key and team each day makes a new heavy user visible.
- **A cap limits the damage.** If a gateway key leaks (chapter 06), a daily budget on it turns "unlimited bill" into "at most this much per day".

Source: [Sysdig, "LLMjacking: Stolen Cloud Credentials Used in New AI Attack" (6 May 2024)](https://sysdig.com/blog/llmjacking-stolen-cloud-credentials-used-in-new-ai-attack/)

## 5. Tutorial: two apps, one team, one budget

### Prices

Every deployment can carry a price per million tokens. Local Ollama models don't charge per token (you pay for the electricity and the machine), so the prices in gatey's config are **illustrative**, there only so this chapter has numbers to add up:

```yaml title="ops/gatey.yaml"
  # Prices (USD per 1M tokens) on the local Ollama models are ILLUSTRATIVE: running them costs
  # you electricity, not per-token fees. They're here so chapter 08 has numbers to add up.
  gatey-small:
    deployments: [{provider: ollama, model: "llama3.2:3b", price_in: 0.10, price_out: 0.40}]
```

### Pricing a call

```python title="gatey/spend.py"
def cost_usd(dep: Deployment, usage: Usage) -> float:
    """Prices are USD per 1 million tokens, from the deployment that answered."""
    return usage.prompt_tokens * dep.price_in / 1e6 + usage.completion_tokens * dep.price_out / 1e6
```

"From the deployment that answered" matters. After a fallback (chapter 05), the answer may have come from a different, differently priced model than the one first tried. Attempts that failed get no row: providers don't charge for them.

### The budget check

```python title="gatey/spend.py"
def check_budget(ledger: Ledger, key: VirtualKey, budgets: Budgets) -> None:
    """Runs before the call, so one call can overshoot a budget by at most its own cost."""
    if not budgets.enabled:
        return
    retry = seconds_to_utc_midnight(ledger.clock())
    if key.daily_budget_usd is not None:
        spent = ledger.spent_today(key_id=key.id)
        if spent >= key.daily_budget_usd:
            raise BudgetExceeded("key", spent, key.daily_budget_usd, retry)
    cap = budgets.teams.get(key.team)
    if cap is not None:
        spent = ledger.spent_today(team=key.team)
        if spent >= cap:
            raise BudgetExceeded("team", spent, cap, retry)
```

"Today" is the UTC day of the request: `2026-12-14T23:59:59Z` and `2026-12-15T00:00:00Z` are different days, and `tests/test_spend.py::test_utc_day_boundary` checks exactly that edge.

### Streams must be counted too

A streamed answer only reports its usage in its last chunk. If the stream is cut, or the client disconnects, there's no usage at all, and recording nothing would make streaming a free way around budgets. So when a stream ends, gatey records the real usage if it has it, and otherwise an estimate:

```python title="gatey/app.py"
            def done(usage: Usage | None, text: str) -> None:
                estimated = usage is None
                if estimated:  # cut, or the client left: estimate what was used rather than record nothing
                    usage = Usage(prompt_tokens=input_tokens(req), completion_tokens=estimate_sent(req, text) - input_tokens(req))
                if limiter:
                    limiter.settle(res, usage.total_tokens)
                if ledger is not None:
                    ledger.record(key, req.model, dep.key, usage, cost_usd(dep, usage), estimated=estimated)
```

`done` is called exactly once, however the stream ends (`tests/test_spend.py::test_on_done_called_exactly_once` and `test_client_disconnect_records_estimate`).

### Run it: ten requests, two apps

Two keys in the `support` team, `web-app` and `email-bot`, send ten short questions to `gatey-small`:

```text
web-app  x-gatey-cost-usd: 0.000005  {'prompt_tokens': 29, 'completion_tokens': 4, 'total_tokens': 33}
web-app  x-gatey-cost-usd: 0.000005  {'prompt_tokens': 34, 'completion_tokens': 3, 'total_tokens': 37}
web-app  x-gatey-cost-usd: 0.000008  {'prompt_tokens': 32, 'completion_tokens': 12, 'total_tokens': 44}
web-app  x-gatey-cost-usd: 0.000007  {'prompt_tokens': 33, 'completion_tokens': 8, 'total_tokens': 41}
web-app  x-gatey-cost-usd: 0.000004  {'prompt_tokens': 30, 'completion_tokens': 3, 'total_tokens': 33}
web-app  x-gatey-cost-usd: 0.000006  {'prompt_tokens': 35, 'completion_tokens': 7, 'total_tokens': 42}
email-bot  x-gatey-cost-usd: 0.000006  {'prompt_tokens': 32, 'completion_tokens': 8, 'total_tokens': 40}
email-bot  x-gatey-cost-usd: 0.000008  {'prompt_tokens': 33, 'completion_tokens': 11, 'total_tokens': 44}
email-bot  x-gatey-cost-usd: 0.000019  {'prompt_tokens': 34, 'completion_tokens': 40, 'total_tokens': 74}
email-bot  x-gatey-cost-usd: 0.000004  {'prompt_tokens': 30, 'completion_tokens': 3, 'total_tokens': 33}
$ uv run gatey spend --by key
spend on 2026-12-15 (UTC), by key
key                       prompt tok  compl. tok     cost USD
key_a7bb641e                     129          62     0.000038
key_bac02af9                     193          37     0.000034
total                            322          99     0.000072
$ uv run gatey spend --by team
spend on 2026-12-15 (UTC), by team
team                      prompt tok  compl. tok     cost USD
support                          322          99     0.000072
total                            322          99     0.000072
```

The first request, worked out:

| | Tokens | Price per 1M | Cost |
| --- | --- | --- | --- |
| input | 29 | $0.10 | 29 × 0.10 / 1,000,000 = $0.0000029 |
| output | 4 | $0.40 | 4 × 0.40 / 1,000,000 = $0.0000016 |
| **total** | | | **$0.0000045**, shown to 6 places as `0.000005` |

Notice the ninth request: 40 output tokens (it hit `max_tokens`) made it cost four times as much as the others. Output tokens cost 4× input tokens here, and in real price lists output is usually several times dearer too. A long answer is usually what makes a call expensive.

`key_a7bb641e` is `email-bot`: four requests, but the dearest one, so it spent more than `web-app`'s six. (`gatey keys list` maps ids to names.)

### Run it: a team budget

Now restart gatey with a team budget just above what `support` has spent ($0.000072):

```yaml
budgets:
  enabled: true
  teams: {support: 0.00008}
```

Four more requests, alternating `web-app` and `email-bot`, at 12:39:58 UTC:

```text
HTTP/1.1 200 OK
x-gatey-cost-usd: 0.000005
{'prompt_tokens': 29, 'completion_tokens': 4, 'total_tokens': 33}
HTTP/1.1 200 OK
x-gatey-cost-usd: 0.000005
{'prompt_tokens': 29, 'completion_tokens': 4, 'total_tokens': 33}
HTTP/1.1 429 Too Many Requests
retry-after: 40802
{'message': 'daily budget exceeded for this team: spent $0.000081 of $0.000080 today (UTC); resets at 00:00 UTC', 'type': 'insufficient_quota', 'code': 'budget_exceeded'}
HTTP/1.1 429 Too Many Requests
retry-after: 40802
{'message': 'daily budget exceeded for this team: spent $0.000081 of $0.000080 today (UTC); resets at 00:00 UTC', 'type': 'insufficient_quota', 'code': 'budget_exceeded'}
```

Step by step:

| Request | Spent before | Under $0.000080? | Cost | Spent after |
| --- | --- | --- | --- | --- |
| 1 (web-app) | $0.0000720 | yes | $0.0000045 | $0.0000765 |
| 2 (email-bot) | $0.0000765 | yes, **still under** | $0.0000045 | **$0.0000810** |
| 3 (web-app) | $0.0000810 | no: refused | — | $0.0000810 |
| 4 (email-bot) | $0.0000810 | no: refused | — | $0.0000810 |

Request 2 started under the budget and finished over it: the one-call overshoot from section 2. And it's the **team** budget, so `email-bot` and `web-app` are stopped together.

`Retry-After: 40802` is the time until the budget resets: from 12:39:58 UTC to midnight is 11 h 20 min 2 s = 11 × 3600 + 20 × 60 + 2 = **40,802 seconds**.

The error type is `insufficient_quota`, the type OpenAI's error reference uses for its billing and quota errors, and that reference says what applies here too: "Retrying billing, spend, or quota errors won't restore API access." An app that already handles that case handles this one.

### Run it: a cut stream still counts

A key from another team (`lab`, which has no budget) asks the fake `gatey-cut` alias for a stream that breaks after two words:

```text
data: {… "delta": {"content": "fake", "role": "assistant"} …}

data: {… "delta": {"content": " reply"} …}

data: {"error": {"message": "stream cut", "type": "api_error", "code": "502"}}

$ sqlite3 var/gatey.db 'select deployment, prompt_tokens, completion_tokens, cost_usd, estimated from spend order by ts desc limit 1'
fake/stream_cut|4|3|0.0|1
```

No usage ever arrived, so gatey estimated it at about 4 characters per token: the prompt "tell me a story" is 15 characters, ⌈15 / 4⌉ = **4**; the text actually sent, "fake reply", is 10 characters, ⌈10 / 4⌉ = **3**. The row says `estimated = 1`, so reports can tell guesses from real counts. (The cost is 0 because the fake provider has no price.)

## Self-check

1. Why is the budget checked before the call rather than after?
2. After a fallback, which deployment's prices does gatey charge, and why?
3. A team budget is $10.00 and the team has spent $9.99. A request that will cost $0.50 arrives. What happens, and what has the team spent afterwards?
4. Why would recording nothing for a cut stream be a problem?
5. Request 9 cost $0.000019, four times its neighbours. Where did the difference come from?

<details><summary>Answers</summary>

1. The cost is only known afterwards, but by then the money is spent. Checking before means a team over its budget makes no more calls; the price is a possible one-call overshoot.
2. The deployment that answered: that's the one whose provider bills for it. Failed attempts aren't billed.
3. It goes through ($9.99 is under $10.00), and the team ends at $10.49. The next request is refused.
4. Streams would become a way to use models without the spend counting against any budget.
5. Output tokens: 40 instead of 3–12, at 4× the input price.

</details>

## Key terms

- **Spend ledger**: one row per answered request: key, team, alias, deployment, tokens, cost.
- **Budget**: a daily USD cap per key or team, checked before each call.
- **UTC day**: when budgets reset, the same moment for everyone.
- **Estimated row**: an honest guess for a stream that never reported its usage.

## Sources

- OpenAI, "Error codes": <https://platform.openai.com/docs/guides/error-codes>
- Sysdig (Alessandro Brucato), "LLMjacking: Stolen Cloud Credentials Used in New AI Attack", 6 May 2024: <https://sysdig.com/blog/llmjacking-stolen-cloud-credentials-used-in-new-ai-attack/>
