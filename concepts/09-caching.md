# 09 · Caching: skipping the call, and how it goes wrong

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [08 Cost and budgets](08-cost.md)** · **Next: [10 Observability](10-observability.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Cache** | A store of earlier answers, so a repeated question can be answered without asking the model again. | the `cache` table |
| **Hit / miss** | The answer was found in the cache / it wasn't, so the model was called. | `x-gatey-cache: hit` / `miss` |
| **Exact cache** | Hits only when the request is identical: same messages, same settings. | `mode: exact` |
| **Semantic cache** | Hits when the question *means* nearly the same as a stored one, judged by comparing embeddings. | `mode: semantic` |
| **Embedding** | A list of numbers that represents a text's meaning, so that similar texts get similar lists. | `gatey/embed.py` |
| **Cosine similarity** | A score for how alike two embeddings are: 1 = same direction, 0 = unrelated. | `similarity=0.852` |
| **Threshold** | The lowest similarity that counts as a hit. | `threshold: 0.98` |
| **False hit** | The cache answers, but with the answer to a *different* question. | the near-miss walk-through |
| **TTL** | Time to live: how long a cached answer stays valid. | `ttl_s: 3600` |

## 1. The idea in one sentence

**A cache answers a repeated question from storage in milliseconds and for nothing, but every hit is a bet that the stored answer is right for this caller and this question, and the bet can lose in ways a normal call never does.**

## 2. An analogy: the office FAQ sheet

A help desk keeps a sheet of answers to common questions. When a question matches one on the sheet, they read the answer out instead of looking it up again.

- **Exact cache:** read from the sheet only if the question is word for word the same. Safe, but "How long do I have to return shoes ?" with a stray space doesn't match.
- **Semantic cache:** read from the sheet if the question *sounds* close enough. Catches rewordings, but "How long do I have to return jackets?" sounds very close to the shoes question and has a different answer.
- **One sheet per department:** the sales desk's sheet may contain things the support desk mustn't see.

**Where the analogy breaks:** a person reading the sheet would notice "jackets" isn't "shoes". A similarity score doesn't notice anything. It's a number, and the threshold decides alone.

## 3. The generic architecture

```mermaid
flowchart TD
    R[request: key's team, alias, messages] --> E{alias has a cache,<br/>not streaming,<br/>temperature 0 or unset?}
    E -->|no| CALL[call the model<br/>x-gatey-cache: bypass]
    E -->|yes| M{mode}
    M -->|exact| K[hash of messages + settings] --> LX{stored for<br/>this team + alias,<br/>not expired?}
    M -->|semantic| V[embed the last user message] --> LS{most similar entry<br/>for this team + alias<br/>≥ threshold?}
    LX -->|yes| HIT[return the stored answer<br/>cost 0]
    LS -->|yes| HIT
    LX -->|no| MISS[call the model, store the answer]
    LS -->|no| MISS
```

*In words: only aliases with a cache, non-streaming requests and deterministic settings use it. The exact cache looks up a hash of the messages and settings; the semantic cache embeds the last user message and looks for the most similar stored one above the threshold. Both look only among entries stored by the same team for the same alias. A hit returns the stored answer at no cost; a miss calls the model and stores its answer.*

## 4. Real examples: a cache can serve the wrong person, or the wrong answer

**The wrong person.** On 20 March 2023, ChatGPT showed some users other users' data. OpenAI's write-up explains that they "use Redis to cache user information in our server", and that a bug in the Redis client library meant that if a request was cancelled at the wrong moment, "the next response that's dequeued for an unrelated request can receive data left behind in the connection". Usually that caused an error, "but in some cases the corrupted data happens to match the data type the requester was expecting, and so what gets returned from the cache appears valid, even if it belongs to another user." The same bug "may have caused the unintentional visibility of payment-related information of 1.2% of the ChatGPT Plus subscribers who were active during a specific nine-hour window."

That bug was in a client library, not in how OpenAI chose cache keys, and scoping a cache by team wouldn't have prevented it. What it shows is how bad the failure is when a cache answers the wrong person: a valid-looking response with someone else's data in it. gatey can't rule out library bugs, but it can at least make sure its own design never shares an entry: every cache lookup includes the caller's team, so one team's cached answers are never served to another.

**The wrong answer.** GPTCache, an open-source semantic cache, warns in its own documentation: "In a semantic cache, you may encounter false positives during cache hits and false negatives during cache misses." It suggests measuring hit ratio and recall. Section 5 does that measurement for gatey, and the result is sobering.

Sources: [OpenAI, "March 20 ChatGPT outage: Here's what happened"](https://openai.com/index/march-20-chatgpt-outage/) · [GPTCache on GitHub](https://github.com/zilliztech/GPTCache)

## 5. Tutorial: exact, semantic, and a measured threshold

### The exact cache key

```python title="gatey/cache.py"
def cache_key(req: ChatRequest) -> str:
    """The same messages and settings always give the same key, whatever order the JSON fields came in."""
    canonical = json.dumps(
        {
            "messages": [m.model_dump() for m in req.messages],
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()
```

The team and alias aren't in this hash: they're separate columns in the table, and every lookup filters on them.

### When the cache is used at all

```python title="gatey/app.py"
        cacheable = alias.cache is not None and not req.stream and not req.temperature
        cache_headers = {} if alias.cache is None else {"x-gatey-cache": "miss" if cacheable else "bypass"}
```

Three choices are made here:

- **Only aliases that ask for it.** A cache changes behaviour, so it's opt-in per alias.
- **Not for streams.** Replaying a stored answer as a stream is possible, but it adds a second code path for every streaming feature. gatey keeps it simple: streams bypass the cache, and say so in the header.
- **Only for temperature 0 or unset.** A caller asking for `temperature: 0.7` wants variety; serving the same stored answer every time would quietly defeat that.

The cache check runs *after* authentication, rate limits and the budget check: a hit still counts as a request, but costs nothing and gives the token estimate back.

### Cosine similarity, by hand

```python title="gatey/embed.py"
def cosine(a: list[float], b: list[float]) -> float:
    """How alike two vectors point: 1 = same direction, 0 = unrelated."""
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))
```

With two tiny 3-number "embeddings", a = (1, 2, 2) and b = (2, 1, 2):

1. Multiply matching numbers and add: 1×2 + 2×1 + 2×2 = 2 + 2 + 4 = **8**.
2. The length of each: √(1² + 2² + 2²) = √9 = **3**, and √(2² + 1² + 2²) = √9 = **3**.
3. Divide: 8 / (3 × 3) = 8 / 9 = **0.889**.

Real embeddings from `BAAI/bge-small-en-v1.5` (a small local model) have 384 numbers, but the arithmetic is the same.

### The semantic lookup

```python title="gatey/cache.py"
        (query,) = self.embedder.embed([last_user_message(req)])
        rows = self.conn.execute(
            "SELECT embedding, response FROM cache WHERE team = ? AND alias = ? AND key LIKE ? AND created >= ?",
            (team, alias, _settings(req) + ":%", self.clock() - ttl_s),
        ).fetchall()
        best: tuple[float, str] | None = None
        for blob, response in rows:
            sim = cosine(query, array.array("f", blob).tolist())
            if sim >= threshold and (best is None or sim > best[0]):
                best = (sim, response)
```

Only the **last user message** is embedded; the settings and any system message must match exactly (`_settings`), so two apps with different instructions on the same alias never share answers. That's a choice with a cost: the same question asked after a different conversation still hits, even though the earlier conversation might have changed the right answer (`tests/test_semantic_cache.py::test_only_last_user_message_embedded` pins this behaviour down). And the lookup compares against every stored entry for that team and alias. That's fine for a course; production semantic caches use a vector index to find the nearest entries quickly.

### Measuring the threshold before trusting it

Which threshold is safe? Instead of guessing, `examples/ch09/pairs.jsonl` holds 36 pairs of questions about one camping shop, labelled by hand **before** any threshold was measured (they were committed on their own first):

- 18 **paraphrases**: different words, same answer ("How long do I have to return shoes?" / "What's the return window for shoes?").
- 18 **near-misses**: nearly the same words, different answer ("…return shoes?" / "…return jackets?", "order 10423" / "order 10424").

For each threshold, a paraphrase at or above it is a good hit; a near-miss at or above it is a **wrong answer served from the cache**.

```bash
uv run python examples/ch09/threshold_sweep.py
```

```text
18 paraphrase pairs, 18 near-miss pairs

threshold   paraphrases that hit   near-misses that hit (wrong answer)
     0.80   16/18 =  89%                16/18 =  89%
     0.85   10/18 =  56%                 8/18 =  44%
     0.90    4/18 =  22%                 5/18 =  28%
     0.95    0/18 =   0%                 2/18 =  11%
     0.98    0/18 =   0%                 0/18 =   0%

The five most similar near-misses (each one a wrong answer at a threshold below its score):
  0.969  'Can I change the delivery address before it ships?' vs 'Can I change the delivery address after it ships?'
  0.950  'Is the Ridge 2 tent waterproof?' vs 'Is the Ridge 3 tent waterproof?'
  0.934  'Can I return a used tent?' vs 'Can I exchange a used tent?'
  0.924  'Where is order 10423?' vs 'Where is order 10424?'
  0.901  'How long does a refund to a credit card take?' vs 'How long does a refund to a gift card take?'
```

**There is no good threshold for this data.** At every threshold, near-misses hit about as often as paraphrases do. At 0.95 (a value that sounds cautious), the cache would serve **no** rewordings at all, yet still give a wrong answer for "before it ships" vs "after it ships" and for two different tent models. Only at 0.98 do the wrong answers stop, and by then nothing hits but near-identical text.

The reason: an embedding model captures what a question is *about* (returns, shipping, a tent's waterproofing). The detail that decides the answer (shoes or jackets, before or after, 10423 or 10424) is a small part of the text, and moves the embedding only slightly.

So gatey's `gatey-small-semantic` alias uses the measured value:

```yaml title="ops/gatey.yaml"
  gatey-small-semantic:  # chapter 09: a semantic cache. 0.98 is the lowest threshold with no wrong answers in examples/ch09
    deployments: [{provider: ollama, model: "llama3.2:3b", price_in: 0.10, price_out: 0.40}]
    cache: {mode: semantic, threshold: 0.98}
```

This is a result about *this* data and *this* embedding model. A different set of questions (say, many people asking general questions with no product names or numbers) might separate much better. That's exactly why the threshold has to be measured on questions like your own, labelled before you look at the scores.

### Run it: exact and semantic

Start gatey with `GATEY_FASTEMBED_CACHE` pointing at a folder where the embedding model can be downloaded once, then ask with one key:

```text
--- exact cache (gatey-small-cached)
"How long do I have to return shoes?"     miss                  ollama/llama3.2:3b  1.321s  The return policy for shoes can vary depending on the store, …
"How long do I have to return shoes?"     hit                   cache               0.004s  The return policy for shoes can vary depending on the store, …
"How long do I have to return shoes ?"    miss                  ollama/llama3.2:3b  1.149s  The time frame for returning shoes varies depending on …
--- semantic cache, threshold 0.98 (gatey-small-semantic)
"How long do I have to return shoes?"     miss                  ollama/llama3.2:3b  1.747s  The return policy for shoes can vary depending on the retailer, …
"What's the return window for shoes?"     miss                  ollama/llama3.2:3b  1.220s  The return window for shoes can vary depending on the retailer, …
"How long do I have to return shoes?"     hit;similarity=1.000  cache               0.011s  The return policy for shoes can vary depending on the retailer, …
```

- The exact hit took **4 ms** instead of **1.3 s**: over 300 times faster, and free.
- One stray space before the question mark made a different hash, so the exact cache missed.
- At 0.98, the semantic cache missed the paraphrase too, just as the sweep predicted. In practice it behaves like a slightly more forgiving exact cache.
- (The first semantic request also loaded the embedding model, which is part of its 1.7 s.)

### Run it: a low threshold serves the wrong answer

Now the same alias with `threshold: 0.80` (in a separate config file), and a system message giving the shop's real policy: shoes 30 days, jackets 60 days, tents 90 days.

```text
"How long do I have to return shoes?"      miss                  ollama/llama3.2:3b  0.745s  You have 30 days to return shoes.
"What's the return window for shoes?"      hit;similarity=0.852  cache               0.009s  You have 30 days to return shoes.
"How long do I have to return jackets?"    hit;similarity=0.850  cache               0.007s  You have 30 days to return shoes.
"How long do I have to return tents?"      hit;similarity=0.807  cache               0.006s  You have 30 days to return shoes.
```

Walking through it:

1. The first question misses, and the model answers correctly from the policy: 30 days for shoes. That answer is stored.
2. The paraphrase scores 0.852 and gets the stored answer. Correct, and 80 times faster.
3. The jackets question scores **0.850**, practically the same as the paraphrase. It gets "You have 30 days to return shoes." **Wrong**: jackets have 60 days, and the answer doesn't even mention jackets.
4. The tents question scores 0.807, still above 0.80, and gets the same wrong answer (tents have 90 days).

Nothing in the response says anything went wrong. Without the `x-gatey-cache` header, the app couldn't tell a cached answer from a fresh one, and its user certainly couldn't. The model knew the right answer the whole time; the cache never asked it.

## Self-check

1. Why does every cache lookup include the caller's team?
2. Why do streaming requests and requests with `temperature: 0.7` bypass the cache?
3. Work out the cosine similarity of (1, 0, 1) and (1, 1, 0).
4. In the sweep, why is 0.95 a worse choice than either 0.90 or 0.98?
5. Why were the labelled pairs committed before the threshold was measured?

<details><summary>Answers</summary>

1. So that an answer stored for one team can never be served to another. A cache serving someone else's data looks like a valid response, which makes it very hard to notice.
2. Streams: to keep one simple code path (a stored answer would have to be replayed as a stream). Temperature 0.7: the caller asked for varied answers, and a cache would return the same one every time.
3. Dot product 1×1 + 0×1 + 1×0 = 1; lengths √2 and √2; 1 / 2 = **0.5**.
4. At 0.95 no paraphrase hits (so there's no benefit), yet 2 near-misses still get wrong answers (so there's still risk). 0.90 at least gets some hits; 0.98 at least has no wrong answers.
5. So that the pairs couldn't be adjusted, even unconsciously, to make a chosen threshold look good. The measurement is only honest if the data was fixed first.

</details>

## Key terms

- **Exact cache**: hit only on identical requests; safe but brittle.
- **Semantic cache**: hit on similar meaning; catches rewordings, and serves wrong answers on near-misses.
- **Threshold**: must be measured on labelled questions like yours, including near-misses.
- **Scope**: cache entries belong to one team and one alias.

## Sources

- OpenAI, "March 20 ChatGPT outage: Here's what happened": <https://openai.com/index/march-20-chatgpt-outage/>
- GPTCache (Zilliz), README: <https://github.com/zilliztech/GPTCache>
