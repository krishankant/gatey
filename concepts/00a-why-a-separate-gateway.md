# 00a · Why a separate LLM gateway? (Why not the API gateway you already have)

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [00 Why a gateway](00-why-a-gateway.md)** · **Next: [01 A pass-through proxy →](01-pass-through.md)**

---

Most companies already run an **API gateway**: Nginx, Kong, Envoy, AWS API Gateway or similar, in front of their services. It already does keys, rate limits, routing and logs. So the obvious question, before building anything: *why not just put the model providers behind that?*

This page answers it. Short version: you keep your API gateway, and you still need an LLM layer, because the things an LLM gateway has to decide depend on what's **inside** the request and the answer, and a general-purpose API gateway deliberately doesn't look there.

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **API gateway** | A general-purpose front door for web services: checks who's calling, limits how often, routes by URL path, logs each request. | not part of gatey: it sits in front of it |
| **Reverse proxy** | A server that receives requests and passes them on to another server. Nginx and Envoy are the common ones. | gatey is one, for model calls |
| **Token** | The unit models read and write: a word or a piece of one. Providers limit and bill in tokens. | `usage` in every response (ch08) |
| **Request body** | The data sent with a request; for a model call, the JSON with the model name and the messages. | what gatey reads to route, cache and check |
| **Streaming (SSE)** | Sending the answer piece by piece as it's written, over one long-lived response. | chapter 03 |
| **Buffering** | A proxy collecting the whole response before passing it on. Good for ordinary web pages; it breaks streaming. | chapter 03, chapter 11 |
| **Integration timeout** | How long an API gateway waits for the service behind it before giving up. | `timeout_s` (ch05) |

## 1. The idea in one sentence

**An API gateway treats every call as an opaque request of roughly equal weight; LLM calls are very unequal, priced in tokens that are only known once the answer is finished, streamed over many seconds, routed by a field inside the body, and answerable by interchangeable models, so the rules that matter have to read the request and the answer, which is what an LLM gateway does.**

## 2. An analogy: a toll booth and a weighbridge

A motorway toll booth counts vehicles. A car and a 40-tonne truck each count as one, pay a fixed fee for their class, and the barrier lifts. That's exactly right for what a toll booth is for.

But road damage depends on weight, not on vehicle count. So roads that care about wear add a **weighbridge**: it weighs each truck, charges by weight, and turns away the overloaded ones. Nobody pulls out the toll booth; the weighbridge is added for the thing the toll booth can't see.

| Road | Model traffic |
| --- | --- |
| toll booth: counts vehicles | API gateway: counts requests |
| weighbridge: weighs each truck | LLM gateway: counts tokens per request |
| a car and a truck are each "1 vehicle" | a 30-token question and a 2,000-token document are each "1 request" |
| wear and fees depend on weight | provider limits and bills depend on tokens |

**Where the analogy breaks:** a truck is weighed on the way in. A model call's weight isn't fully known on the way in: the output tokens, usually the expensive part, only exist once the model has finished writing. So an LLM gateway has to estimate before the call and settle the account after it (chapter 07), which no weighbridge needs to do.

## 3. The generic architecture

The usual answer is layers, not a replacement:

```mermaid
flowchart LR
    C[Apps and users] --> A
    subgraph A[API gateway: what it already does well]
        direction TB
        A1[TLS, SSO, IP rules,<br/>web firewall] --> A2[requests per second<br/>against abuse] --> A3[route by URL path]
    end
    A -->|/v1/chat/completions| L
    subgraph L[LLM gateway: reads the body and the answer]
        direction TB
        L1[virtual key → team,<br/>model alias → real model] --> L2[token limits,<br/>cost budgets] --> L3[cache, guardrails] --> L4[retry, fall back<br/>to another provider]
    end
    L --> P1[Provider 1]
    L --> P2[Provider 2]
    L --> P3[Local model]
```

*In words: requests first reach the API gateway you already run, which handles encryption, sign-in, network rules and crude abuse limits, and routes anything under `/v1/` to the LLM gateway. The LLM gateway reads each request's JSON to find the alias and the messages, applies token limits and cost budgets per team, checks the cache and the guardrails, and calls a real model, falling back to another provider if it fails. Each layer does what it can see.*

What an API gateway sees, against what model traffic needs:

| Question | A general-purpose API gateway | What model traffic needs | gatey |
| --- | --- | --- | --- |
| **How much is this call?** | one request (maybe its size in bytes) | input tokens now, output tokens when the answer ends | ch07 |
| **What did it cost?** | nothing: requests have no price | tokens × that model's price, per key and team | ch08 |
| **Where does it go?** | the URL path: every model call is `POST /v1/chat/completions` | the `model` field inside the JSON body, mapped to a real deployment | ch04 |
| **What if it fails?** | retry the same upstream, or another copy of it | retry, then fall back to a *different* model or provider, which answers differently | ch05 |
| **Different provider APIs?** | passes bytes through unchanged | translate one request format into each provider's (OpenAI, Anthropic, Ollama) | ch02 |
| **The answer is a stream** | often buffers responses and has a fixed timeout | pass each piece through at once, cope with a cut stream, count tokens at the end | ch03 |
| **Can I reuse an answer?** | HTTP caches key on the URL of `GET` requests | every call is a `POST`; the key is the messages (or their meaning) | ch09 |
| **Is the content safe?** | the body is opaque bytes | redact card numbers, flag injection, check the answer | ch11 |
| **What happened?** | status, path, latency | model, tokens, cost, which deployment, how many attempts | ch10 |

Every row on the right needs the gateway to parse the request body, the response, or both. That's the whole difference.

## 4. Real examples: what the providers and the proxies say

These are from the products' own documentation; nothing here is an inference.

**Providers limit you in tokens, not just in requests.** OpenAI's rate-limit guide: "Rate limits use metrics such as RPM (requests per minute), RPD (requests per day), TPM (tokens per minute), TPD (tokens per day)…". It gives the case an API gateway can't see: "you might send 20 requests with only 100 tokens to the ChatCompletions endpoint and that would fill your limit (if your RPM was 20), even if you didn't send 150k tokens (if your TPM limit was 150k) within those 20 requests." The reverse happens too: a few long requests use up the token limit while the request count looks low. Anthropic's limits for the Messages API "are measured in requests per minute (RPM), input tokens per minute (ITPM), and output tokens per minute (OTPM) for each model class." A gateway that shares those limits fairly between your teams has to count the same units.

**Default proxy settings are built for ordinary web responses.** In Nginx, response buffering is on by default (`proxy_buffering on`): "nginx receives a response from the proxied server as soon as possible, saving it into the buffers". That's ideal for web pages and wrong for a token stream the user is watching appear, so it has to be switched off for model routes (Nginx also honours an `X-Accel-Buffering: no` response header for that). Nginx's `proxy_read_timeout` defaults to 60 s between two reads, which a streamed answer keeps resetting, but a long *non-streamed* answer has to arrive inside it. AWS API Gateway's REST APIs allow an integration timeout of "50 milliseconds - 29 seconds" by default; it can be raised, "but this might require a reduction in your Region-level throttle quota". HTTP APIs have a "Maximum integration timeout" of "30 seconds" that can't be increased. None of this is a flaw: it's the right default for most web traffic, and model traffic isn't most web traffic.

**API gateway vendors reached the same conclusion.** Kong's own FAQ asks this page's question: "Why should I use AI Gateway instead of adding the LLM's API behind Kong Gateway?" Its answer: "If you just add an LLM's API behind Kong Gateway, you can only interact at the API level with internal traffic. With AI Gateway AI Policies and runtime components, Kong Gateway can understand the prompts that are being sent through the gateway. AI Policies can inspect the body and provide more specific AI capabilities to your traffic." The Envoy project built a separate AI gateway on top of Envoy (now renamed Agent Router), so that "Provider APIs, credentials, failover, tool wiring, and token limits move out of your agent and into configuration". Both kept the general-purpose proxy and added a layer that reads the body.

Sources: [OpenAI: rate limits](https://developers.openai.com/api/docs/guides/rate-limits) · [Anthropic: rate limits](https://platform.claude.com/docs/en/api/rate-limits) · [Nginx proxy module](https://nginx.org/en/docs/http/ngx_http_proxy_module.html) · [AWS API Gateway: REST API quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-execution-service-limits-table.html) · [AWS API Gateway: HTTP API quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-quotas.html) · [Kong AI Gateway](https://developer.konghq.com/ai-gateway/) · [Agent Router (formerly Envoy AI Gateway)](https://theagentrouter.ai/)

## 5. Tutorial: two requests that an API gateway would count the same

`examples/ch00/same_request_count.py` sends two requests through gatey: a one-line question, and the same question after a pasted policy document (the kind of thing a summariser sends all day). Both ask for at most 5 output tokens, so only the input differs. With `gatey serve` running:

```bash
uv run gatey keys create --name why-llm-gateway --team demo   # prints a gk-… key
uv run python examples/ch00/same_request_count.py --key gk-…
```

```text
request  HTTP  requests bytes sent tokens in tokens out  cost (USD)
short    200          1        120        32          3    0.000004
long     200          1       9724      2073          3    0.000209
```

An API gateway sees the first three columns: two successful requests, one each. Here's what it doesn't see, worked through with the prices in `ops/gatey.yaml` (`gatey-small`: $0.10 per million input tokens, $0.40 per million output tokens; example prices, not a real provider's):

1. **Short request.** 32 input tokens × $0.10 / 1,000,000 = $0.0000032. 3 output tokens × $0.40 / 1,000,000 = $0.0000012. Total $0.0000044, shown rounded as 0.000004.
2. **Long request.** 2,073 × $0.10 / 1,000,000 = $0.0002073. 3 × $0.40 / 1,000,000 = $0.0000012. Total $0.0002085, shown as 0.000209.
3. **Compare.** Same request count; 2,073 / 32 ≈ **65 times the input tokens**, and $0.0002085 / $0.0000044 ≈ **47 times the cost**.

Could the API gateway limit by bytes instead? Bytes do track input size here (9,724 / 120 ≈ 81 times), but they still miss two things. Tokens per byte vary by language and content, so bytes are a rough guess at what the provider actually counts. And the output tokens aren't in the request at all: had these asked for 1,000 output tokens instead of 5, the output would cost $0.0004 each at $0.40 per million, nearly twice the long request's whole cost, and none of it is visible until the answer has finished. Only something that reads the response can count it. gatey reserves an estimate before the call and settles the real count after it (chapter 07).

## 6. So do you need to build a separate gateway?

You need a separate *layer*: something that reads model requests and answers. It doesn't have to be a separate product, and it doesn't replace the API gateway you have. Three common ways to get it:

1. **Keep your API gateway at the edge and put an LLM gateway behind it.** The API gateway keeps doing TLS, sign-in, network rules and abuse limits; the LLM gateway (gatey, LiteLLM, or similar) does tokens, cost, models and content. This is the layout in section 3, and the one this course builds.
2. **Turn on your API gateway's AI features**, if it has them: Kong AI Gateway and the Envoy-based gateway above are this. Same layer, inside the product you already operate.
3. **Use a hosted AI gateway** (chapter 14 lists some). The layer runs as someone else's service.

**When a plain API gateway is enough:** one app, one provider, no need to split cost or limits between teams, and no streaming or long answers through a short timeout. Then the provider's own limits, a request-rate limit and the provider's bill may be all you need, and adding a gateway adds a moving part for nothing. As soon as a second app, a second team, a second provider or a budget appears, the questions in section 3's table arrive, and they all need the body.

Building one, as this course does, is also the fastest way to judge the other two options: after chapter 14 you'll know what each row of that table costs to get right.

## Self-check

1. An API gateway limits each team to 60 requests a minute. Why can one team still use up most of the shared provider token limit?
2. Why can't an LLM gateway know a call's full cost before forwarding it, and what does gatey do about it?
3. Nginx is in front of gatey and users say streamed answers appear all at once at the end. What's the likely setting, and how do you fix it for that route?
4. Your company uses one app, one provider and no per-team budgets. Do you need an LLM gateway yet? What would change your answer?
5. Why is "route by URL path" not enough to send `gatey-small` and `gatey-fast` to different models?

<details><summary>Answers</summary>

1. Requests aren't equal: a team sending long documents uses far more tokens per request (65 times more in the tutorial). Providers also limit tokens per minute, so a request-count limit can't share that limit fairly.
2. The output tokens don't exist until the model has finished, and they're usually priced higher than input. gatey reserves an estimate before the call and settles the real count from the response's `usage` afterwards (chapter 07).
3. Response buffering, which is on by default in Nginx (`proxy_buffering on`). Turn it off for the model route (`proxy_buffering off`), or have the backend send `X-Accel-Buffering: no`.
4. Probably not: provider limits and a request-rate limit may be enough. A second app, team or provider, a budget, a need for fallbacks, or content checks would change it.
5. Both are `POST /v1/chat/completions`; the difference is the `model` field inside the JSON body, which a path-based router doesn't read.

</details>

## Key terms

- **API gateway**: a general-purpose front door that sees requests, not their content. Keep it for TLS, sign-in and abuse limits.
- **LLM gateway**: the layer that reads model requests and answers: tokens, cost, aliases, fallbacks, caching, guardrails.
- **Tokens, not requests**: the unit providers limit and bill in, and the one an LLM gateway has to count.
- **Estimate, then settle**: output tokens are only known afterwards, so limits and budgets are reserved before a call and corrected after it.

## Sources

- OpenAI, rate limits guide: <https://developers.openai.com/api/docs/guides/rate-limits>
- Anthropic, rate limits: <https://platform.claude.com/docs/en/api/rate-limits>
- Nginx, `ngx_http_proxy_module` (proxy_buffering, proxy_read_timeout, X-Accel-Buffering): <https://nginx.org/en/docs/http/ngx_http_proxy_module.html>
- Amazon API Gateway, quotas for REST APIs: <https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-execution-service-limits-table.html>
- Amazon API Gateway, quotas for HTTP APIs: <https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-quotas.html>
- Kong, AI Gateway introduction and FAQ: <https://developer.konghq.com/ai-gateway/>
- Agent Router (formerly Envoy AI Gateway): <https://theagentrouter.ai/>
