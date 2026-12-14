# 02 · Provider adapters: one request format, many backends

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [01 A pass-through proxy](01-pass-through.md)** · **Next: [03 Streaming →](03-streaming.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Adapter** | A small piece of code that translates between the gateway's own format and one provider's API. | `gatey/providers/ollama.py`, `anthropic.py`, `fake.py` |
| **Internal type** | The gateway's own request and reply shapes, which every adapter translates to and from. | `ChatRequest`, `ChatResponse` in `gatey/types.py` |
| **Native API** | A provider's own API, as opposed to a compatibility layer it also offers. | Ollama's `/api/chat`, Anthropic's `/v1/messages` |
| **Content block** | Anthropic replies are a list of typed pieces (text, thinking, tool calls) instead of one string. | `data["content"]` in the Anthropic adapter |
| **Stop reason** | Why the model stopped: it finished, it hit the length limit, it refused… Each provider names these differently. | `STOP_REASONS` |
| **Usage** | How many tokens went in and came out, which is what you're billed for. | `Usage(prompt_tokens, completion_tokens)` |
| **Fixture** | A saved example reply used in tests instead of calling the real service. | `tests/fixtures/` |

## 1. The idea in one sentence

**Every provider's API says the same things in a different way, so the gateway defines its own internal shape for a request and a reply, and gives each provider an adapter that translates in both directions. Everything else in the gateway (routing, retries, limits, logging) only ever deals with the internal shape.**

## 2. An analogy: interpreters at a conference

A conference has speakers in five languages. You could ask every listener to learn five languages. Instead, there's one working language, and each speaker has an interpreter who translates into it and back.

- The **working language** is gatey's internal type.
- Each **interpreter** is an adapter.
- The **organisers** (routing, retries, budgets) work only in the working language and never need to know what any speaker actually said in their own words.

Adding a sixth speaker means hiring one more interpreter. Nothing else changes.

**Where the analogy breaks:** human interpreters can explain an idea that has no word in the other language. Adapters can't. If a provider has a feature the internal type has no field for (Anthropic's thinking blocks, a provider's own safety settings), the adapter has to drop it, map it roughly, or the internal type has to grow. Every gateway makes that choice, and every gateway loses something on the way.

## 3. The generic architecture

```mermaid
flowchart LR
    C[client request<br/>OpenAI shape] --> I[internal ChatRequest]
    I --> R[routing, retries,<br/>limits, logging]
    R --> A1[fake adapter]
    R --> A2[Ollama adapter]
    R --> A3[Anthropic adapter]
    A2 -->|POST /api/chat| O[(Ollama)]
    A3 -->|POST /v1/messages| AN[(Anthropic)]
    O -->|native reply| A2
    AN -->|native reply| A3
    A1 & A2 & A3 --> RESP[internal ChatResponse] --> OUT[OpenAI-shaped reply]
```

*In words: the client's OpenAI-shaped request becomes one internal type. The middle of the gateway works on that type only. At the edge, an adapter per provider turns it into that provider's own request, and turns the provider's own reply back into the internal response, which leaves the gateway in OpenAI shape again.*

The adapter contract is small. In gatey it's a Python `Protocol` (an interface):

```python title="gatey/providers/base.py"
class Provider(Protocol):
    """One backend. `model` is the provider's own model name, not the gateway alias."""

    name: str

    async def complete(self, req: ChatRequest, model: str) -> ChatResponse: ...

    def stream(self, req: ChatRequest, model: str) -> AsyncIterator[StreamChunk]: ...
```

In plain words: an adapter can answer a request in one go (`complete`) or piece by piece (`stream`, chapter 03). It's told which of *its own* models to use, because by the time it's called, the gateway has already mapped the alias to a real model.

### What actually differs between providers

The same question, "Be brief. What is a proxy?", looks like this in the three formats gatey deals with:

| | OpenAI (gatey's front door) | Ollama native `/api/chat` | Anthropic `/v1/messages` |
| --- | --- | --- | --- |
| system prompt | a message with `role: "system"` | a message with `role: "system"` | a separate top-level `system` field |
| length limit | `max_tokens`, optional | `options.num_predict`, optional | `max_tokens`, **required** |
| temperature | top-level `temperature` | `options.temperature` | rejected by current Claude models |
| reply text | `choices[0].message.content` | `message.content` | a list of `content` blocks; the text is in the `text` ones |
| "finished normally" | `finish_reason: "stop"` | `done_reason: "stop"` | `stop_reason: "end_turn"` |
| tokens in / out | `usage.prompt_tokens` / `completion_tokens` | `prompt_eval_count` / `eval_count` | `usage.input_tokens` / `output_tokens` |
| auth | `Authorization: Bearer …` | none (local) | `x-api-key` plus an `anthropic-version` header |

None of these differences is hard on its own. Together, they're why every app that talks to several providers directly ends up writing these adapters itself, usually more than once.

## 4. A real example: compatibility layers that admit their limits

Some providers offer their own translation in the other direction. Anthropic's OpenAI SDK compatibility layer lets you call Claude with the OpenAI SDK. Its documentation describes one of the translations above exactly: "The compatibility layer takes all system/developer messages and concatenates them together with a single newline (`\n`) in between them. This full string is then supplied as the top-level `system` field, ahead of every message." It also says system messages are "hoisted", meaning moved to the top "wherever they appear in the conversation".

The same page says plainly that the layer is "primarily intended to test and compare model capabilities, and is not considered a long-term or production-ready solution for most use cases."

What this tells a gateway builder:

1. **Translation is lossy, and good documentation says where.** Hoisting changes meaning: an instruction given halfway through a conversation now appears at the start. gatey's adapter does the same (it joins system messages with a blank line), and this chapter says so.
2. **Calling the native API gives you control over the translation.** gatey's Anthropic adapter calls `/v1/messages` directly instead of going through Anthropic's compatibility layer. The Ollama adapter calls `/api/chat` instead of Ollama's `/v1` endpoint. So the gateway, not the provider, decides what gets mapped, dropped or reported.

Sources: [Anthropic, OpenAI SDK compatibility](https://platform.claude.com/docs/en/api/openai-sdk) · [Anthropic, Messages API reference](https://platform.claude.com/docs/en/api/messages) · [Ollama, OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility)

## 5. Tutorial: three providers, one request

### The Anthropic adapter's request

```python title="gatey/providers/anthropic.py"
    def _body(self, req: ChatRequest, model: str, stream: bool) -> dict:
        system = "\n\n".join(m.content for m in req.messages if m.role == "system")
        body: dict = {
            "model": model,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
            "messages": [m.model_dump() for m in req.messages if m.role != "system"],
        }
        if system:
            body["system"] = system
        if stream:
            body["stream"] = True
        # temperature is not forwarded: current Claude models reject sampling parameters.
        return body
```

In plain words, line by line:

| Line | Translation |
| --- | --- |
| `system = "\n\n".join(...)` | collect every system message and join them, as Anthropic's own layer does (it uses one newline; we use a blank line) |
| `"max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS` | Anthropic requires it, OpenAI doesn't, so the adapter supplies a default (16,000) when the client sent none |
| `"messages": [... if m.role != "system"]` | the conversation, minus the system messages that moved to the top |
| `temperature` comment | a field the client may send that this provider would reject, so the adapter drops it |

### The Anthropic adapter's reply

```python title="gatey/providers/anthropic.py"
        data = resp.json()
        text = "".join(b["text"] for b in data["content"] if b["type"] == "text")
        return ChatResponse(
            content=text,
            finish_reason=STOP_REASONS.get(data.get("stop_reason"), "stop"),
            usage=Usage(prompt_tokens=data["usage"]["input_tokens"], completion_tokens=data["usage"]["output_tokens"]),
        )
```

Only `text` blocks are kept. A reply from a current Claude model can start with a `thinking` block, and the OpenAI shape has no place for it. Here's a translation that loses something, made on purpose and in plain sight.

### The Ollama adapter's usage

```python title="gatey/providers/ollama.py"
    @staticmethod
    def _usage(data: dict) -> Usage:
        return Usage(prompt_tokens=data.get("prompt_eval_count", 0), completion_tokens=data.get("eval_count", 0))
```

Same idea, different names. Chapter 08 bills from `Usage`, so if this one line maps the wrong field, every cost report is wrong.

### Run it

With gatey running (`uv run gatey serve`), ask the same question through three aliases:

```text
$ uv run python scripts/ask.py "In one sentence, what is a proxy?" --model gatey-echo
fake reply to: In one sentence, what is a proxy?
$ uv run python scripts/ask.py "In one sentence, what is a proxy?" --model gatey-small
A proxy is an intermediary or representative who acts on behalf of another person or entity, often to influence or control decisions, access resources, or protect their interests.
$ uv run python scripts/ask.py "In one sentence, what is a proxy?" --model gatey-claude
openai.InternalServerError: Error code: 503 - provider 'anthropic' is not configured: set ANTHROPIC_API_KEY
```

The client code didn't change between the three calls. Only the alias did. The last one failed because no Anthropic key was set. With `ANTHROPIC_API_KEY` exported before `gatey serve`, the same command gets an answer from `claude-opus-5-5`. Without a key, the Anthropic adapter is still tested: `tests/test_anthropic.py` runs it against fixtures built from the documented example replies in Anthropic's API docs:

```text
$ uv run pytest tests/test_anthropic.py -v
tests/test_anthropic.py::test_anthropic_request_translation PASSED
tests/test_anthropic.py::test_anthropic_response_translation PASSED
tests/test_anthropic.py::test_anthropic_stream_translation PASSED
tests/test_anthropic.py::test_anthropic_stream_error_event_raises PASSED
tests/test_anthropic.py::test_anthropic_529_retryable_with_retry_after PASSED
tests/test_anthropic.py::test_anthropic_400_not_retryable_message_passed_through PASSED
tests/test_anthropic.py::test_anthropic_unreachable_is_503 PASSED
============================== 7 passed in 0.09s ===============================
```

### Walking through one translation

Send a request with a system prompt through `gatey-small`:

```text
$ curl -si localhost:4100/v1/chat/completions -H 'content-type: application/json' -d '{"model":"gatey-small",
    "messages":[{"role":"system","content":"Answer in five words or fewer."},{"role":"user","content":"What is a proxy?"}]}'
HTTP/1.1 200 OK
x-gatey-deployment: ollama/llama3.2:3b
x-gatey-attempts: 1

{"id":"chatcmpl-058eabd476574e67843afd75","object":"chat.completion","created":1797289365,"model":"gatey-small",
 "choices":[{"index":0,"message":{"role":"assistant","content":"Intermediary that represents someone."},"finish_reason":"stop"}],
 "usage":{"prompt_tokens":37,"completion_tokens":8,"total_tokens":45}}
```

And the same question sent straight to Ollama's native API, to see what the adapter received:

```text
$ curl -s localhost:11434/api/chat -d '{"model":"llama3.2:3b","stream":false,"messages":[...same two messages...]}'
{"model":"llama3.2:3b","created_at":"2026-12-14T23:02:45.738365Z","message":{"role":"assistant",
 "content":"Representing someone in a transaction."},"done":true,"done_reason":"stop","total_duration":222960292,
 "load_duration":5014417,"prompt_eval_count":37,"prompt_eval_cached_count":36,"prompt_eval_duration":27085000,
 "eval_count":8,"eval_duration":189086000}
```

Field by field:

| Native Ollama | → | gatey's reply | Note |
| --- | --- | --- | --- |
| `message.content` | → | `choices[0].message.content` | the words differ between the two runs: the model isn't deterministic |
| `done_reason: "stop"` | → | `finish_reason: "stop"` | same word here; for Anthropic, `end_turn` becomes `stop` |
| `prompt_eval_count: 37` | → | `usage.prompt_tokens: 37` | the system prompt plus the question, as the model's tokenizer counts them |
| `eval_count: 8` | → | `usage.completion_tokens: 8` | |
| `total_duration`, `load_duration`, … | → | dropped | timing detail with no OpenAI field (chapter 10 records latency itself) |
| `prompt_eval_cached_count: 36` | → | dropped | Ollama reused 36 of 37 prompt tokens from a cache. A gateway that bills cached tokens differently (chapter 08) would need this field |

That last row is the lesson of this chapter in one line: whatever the internal type has no room for, the gateway can't use later.

## Self-check

1. Name three things the Anthropic adapter must translate that the Ollama adapter doesn't.
2. Why does gatey call Ollama's `/api/chat` rather than Ollama's own OpenAI-compatible endpoint?
3. A Claude reply starts with a `thinking` block and then a `text` block. What does the client receive?
4. Ollama reports `prompt_eval_cached_count`. Why might a later chapter want it, and what would have to change?

<details><summary>Answers</summary>

1. Any three of: the system prompt to a top-level field; a required `max_tokens`; dropping `temperature`; content blocks to one string; `end_turn` to `stop`; `input_tokens` / `output_tokens` to the usage names; the `x-api-key` and `anthropic-version` headers.
2. So the gateway controls the translation itself (and, for this course, so that the adapter really translates something).
3. Only the text from the `text` block. The thinking block is dropped, because the OpenAI shape has no place for it.
4. To bill cached tokens at a lower price (chapter 08). `Usage` would need a cached-tokens field, and every adapter would need to fill it.

</details>

## Key terms

- **Adapter**: provider-specific translation code at the edge of the gateway.
- **Internal type**: the gateway's own request and reply shapes; the middle of the gateway uses nothing else.
- **Lossy translation**: a mapping that drops or approximates information the other side can't represent.
- **Fixture**: a saved example used in tests in place of a live service.

## Sources

- Anthropic, "OpenAI SDK compatibility": <https://platform.claude.com/docs/en/api/openai-sdk>
- Anthropic, Messages API reference: <https://platform.claude.com/docs/en/api/messages>
- Ollama, "OpenAI compatibility": <https://docs.ollama.com/api/openai-compatibility>
