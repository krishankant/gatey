# 03 · Streaming: passing token streams through, and failing safely

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [02 Provider adapters](02-adapters.md)** · **Next: [04 Routing →](04-routing.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Streaming** | Sending the answer a few words at a time as the model writes it, instead of all at once at the end. | `"stream": true` |
| **Token** | The unit a model reads and writes: a word or a piece of one. | each `delta` is one or more tokens |
| **SSE (server-sent events)** | A simple web standard for a server to push a series of messages over one open HTTP response. Each message is a `data: ...` line followed by a blank line. | `gatey/streaming.py` |
| **Chunk** | One piece of a streamed answer. | `StreamChunk`, `chat.completion.chunk` |
| **`[DONE]`** | The last message of an OpenAI-style stream. It means "the answer is complete". | `data: [DONE]` |
| **Status code** | The number at the start of every HTTP reply (200 OK, 500 error). It's sent **once, before any of the body.** | why mid-stream errors are special |
| **Time to first token** | How long the user waits before the first word appears. It's what makes streaming feel fast. | the timestamps in the tutorial |

## 1. The idea in one sentence

**Streaming makes answers feel fast, but it changes one rule: once the first chunk has left the gateway, the reply has already said "200 OK" and some text is on the user's screen, so the gateway can no longer retry, switch model or return an error code. Every recovery decision has to happen before the first chunk, and a failure after it can only be reported, inside the stream.**

## 2. An analogy: a live radio broadcast

A pre-recorded programme can be edited: if a guest stumbles, you cut and re-record, and listeners never know. A **live** broadcast can't be edited. Once words are on air, they're on air.

- Before going live, the producer can still swap the guest, delay the start, or cancel the show (**retry or fall back before the first chunk**).
- Once on air, if the line to the guest drops, the presenter can only say "we've lost the line" (**an error event inside the stream**). They can't rewind and play a different guest's answer from the start as if nothing happened.
- If listeners switch off, a sensible studio stops paying for the satellite link (**stop reading from the provider when the client disconnects**).

**Where the analogy breaks:** radio listeners can't tell whether a programme is complete. A streaming client can: an OpenAI-style stream that ends without `[DONE]` is, by definition, incomplete.

## 3. The generic architecture

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant P as Provider
    C->>G: POST {"stream": true}
    G->>P: start a stream
    Note over G,P: before the first chunk:<br/>retry, fall back, or return<br/>a normal HTTP error
    P-->>G: chunk 1
    G-->>C: 200 OK + data: chunk 1
    P-->>G: chunk 2
    G-->>C: data: chunk 2
    alt provider finishes
        P-->>G: last chunk
        G-->>C: data: last chunk<br/>data: [DONE]
    else provider fails mid-stream
        P--xG: connection lost
        G-->>C: data: {"error": ...}<br/>(no [DONE])
    else client disconnects
        C--xG: gone
        G->>P: close the upstream stream
    end
```

*In words: the gateway starts a stream at the provider and waits for the first chunk before replying. Until then it still has every option. Once it forwards chunk 1, the client has a 200 and some text. After that there are three endings: a normal one with `[DONE]`; a provider failure, reported as one error event with no `[DONE]`; or the client leaving, in which case the gateway closes its own stream to the provider.*

| Moment | What the gateway can still do |
| --- | --- |
| before the first chunk | anything: retry, fall back to another model (chapter 05), return 4xx/5xx JSON |
| after the first chunk | only report: one error event, then stop |
| client disconnected | stop reading from the provider, so it doesn't keep generating (and billing) tokens nobody will read |

Why not retry mid-stream? The client already has "fake reply". A retry would start the answer again from the beginning, and the client would show "fake reply fake reply to: hi there", or, worse, the start of one model's answer joined to the end of another's. A gateway that hides a mid-stream failure this way produces text that no model wrote.

## 4. A real example: providers send errors inside the stream too

The SSE format is defined in the WHATWG HTML standard. A server sends messages with the `text/event-stream` type, each made of lines such as `data: This is the first message.`, separated by blank lines. It's deliberately simple: plain text over one long HTTP response.

Anthropic's streaming documentation shows the mid-stream problem from the provider's side. It says the API "might occasionally send errors in the event stream. For example, during periods of high usage, you might receive an `overloaded_error`, which would normally correspond to an HTTP 529 in a non-streaming context." The example it gives is an event, not a status code:

```text
event: error
data: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
```

So the provider made the same choice this chapter describes: once the stream has started, an error can only travel inside it. That gives gatey's Anthropic adapter a job. It turns that event back into a `ProviderError` with status 529 (`tests/test_anthropic.py::test_anthropic_stream_error_event_raises`), and gatey's own stream then reports it to the client in OpenAI's shape.

Sources: [WHATWG HTML Standard, Server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html) · [Anthropic, Streaming messages](https://platform.claude.com/docs/en/build-with-claude/streaming) · [OpenAI, streaming chat completions reference](https://platform.openai.com/docs/api-reference/chat-streaming)

## 5. Tutorial: a stream, a cut stream, and a failure before the stream

### Waiting for the first chunk

```python title="gatey/streaming.py"
async def primed(chunks: AsyncIterator[StreamChunk]) -> AsyncIterator[StreamChunk]:
    """Wait for the first chunk now, so an error before it can still become a normal HTTP error.

    Returns an iterator that yields that first chunk and then the rest.
    """
    try:
        first = await chunks.__anext__()
    except StopAsyncIteration:
        first = None
    except BaseException:
        await chunks.aclose()
        raise
```

In plain words: before gatey sends anything back, it asks the provider's stream for its first chunk. If that raises an error, the error goes up like any other, and chapter 05's retry and fallback logic can still act on it, or the client gets an ordinary JSON error. Only after the first chunk arrives does gatey commit to a streaming reply.

### Turning chunks into SSE, and the two endings

```python title="gatey/streaming.py"
        if include_usage and usage is not None:
            yield _event({**base, "choices": [], "usage": usage_dict(usage)})
        yield b"data: [DONE]\n\n"
    except ProviderError as e:
        yield _event({"error": {"message": e.message, "type": "api_error", "code": str(e.status)}})
    finally:
        await chunks.aclose()  # the client left, or we are done: stop reading (and paying for) the upstream
```

In plain words:

| Line | Meaning |
| --- | --- |
| `yield b"data: [DONE]\n\n"` | reached only if every chunk arrived: the stream is complete |
| `except ProviderError` | the provider failed after chunks were already sent: send one error event, and no `[DONE]` |
| `finally: await chunks.aclose()` | runs whatever happens, including when the web server stops this generator because the client disconnected; it closes the provider's stream |

The test `tests/test_streaming.py::test_upstream_closed_when_consumer_stops` pins the last row: it reads one event and stops, then checks that the provider's stream was closed.

### Run it

With gatey running, a normal stream (`-N` tells `curl` not to buffer):

```text
$ curl -sN localhost:4100/v1/chat/completions -H 'content-type: application/json' \
    -d '{"model":"gatey-echo","stream":true,"messages":[{"role":"user","content":"hi there"}]}'
data: {"id": "chatcmpl-a4f8…", "object": "chat.completion.chunk", "model": "gatey-echo", "choices": [{"index": 0, "delta": {"content": "fake", "role": "assistant"}, "finish_reason": null}]}

data: {… "delta": {"content": " reply"}, "finish_reason": null}]}

data: {… "delta": {"content": " to:"}, "finish_reason": null}]}

data: {… "delta": {"content": " hi"}, "finish_reason": null}]}

data: {… "delta": {"content": " there"}, "finish_reason": "stop"}]}

data: [DONE]
```

(Shortened with `…`; every event carries the same `id`, `object`, `created` and `model`.)

The same through a real model, with a timestamp on each line, shows why streaming matters. The first words arrived 0.66 s after the request, and the whole answer by 0.93 s:

```text
 0.66s  data: {"id": "chatcmpl-d493…", "object": "chat.completion.chunk", …
 0.67s  data: {"id": "chatcmpl-d493…", "object": "chat.completion.chunk", …
 0.70s  data: …
   …    (one event roughly every 0.03 s)
 0.93s  data: …
 0.93s  data: [DONE]
```

And through the OpenAI SDK, the text appears word by word:

```text
$ uv run python scripts/ask.py "Count from one to five in words." --model gatey-small --stream
One, two, three, four, five.
```

### Walking through a stream cut in the middle

The `gatey-cut` alias uses the fake provider's `stream_cut` mode: two words, then the connection to the "provider" drops.

```text
$ curl -sN localhost:4100/v1/chat/completions -H 'content-type: application/json' \
    -d '{"model":"gatey-cut","stream":true,"messages":[{"role":"user","content":"hi there"}]}'
data: {… "model": "gatey-cut", "choices": [{"index": 0, "delta": {"content": "fake", "role": "assistant"}, "finish_reason": null}]}

data: {… "delta": {"content": " reply"}, "finish_reason": null}]}

data: {"error": {"message": "stream cut", "type": "api_error", "code": "502"}}

[curl exit: http 200]
```

Step by step:

1. gatey asked the provider for its first chunk ("fake"). It arrived, so gatey committed: **status 200**, first event sent.
2. The second chunk (" reply") was forwarded.
3. The provider raised `ProviderError(502, "stream cut")`. It was too late to change the status, which is still 200, as `curl` reports. So gatey sent one `error` event.
4. No `[DONE]` follows. A client that checks for it knows the answer is incomplete. The OpenAI SDK raises an error when it parses the error event.
5. gatey did **not** retry or fall back. The client has "fake reply" on screen, and a second attempt would have started the answer again.

Compare a provider that fails **before** the first chunk:

```text
$ curl -s localhost:4100/v1/chat/completions -H 'content-type: application/json' \
    -d '{"model":"gatey-broken","stream":true,"messages":[{"role":"user","content":"hi"}]}'
{"error":{"message":"fake provider: internal server error","type":"api_error","code":null}}
[http 500]
```

Nothing had been sent, so gatey could still return a proper HTTP 500 with a JSON body, after trying three times (chapter 05). That's the whole difference between the two cases: whether the first chunk had left.

## Self-check

1. Why can't a gateway change the HTTP status code after the first chunk?
2. A stream ends without `data: [DONE]`. What should the client conclude?
3. Why is retrying after the first chunk worse than reporting the error?
4. What does `finally: await chunks.aclose()` protect against, in money terms?

<details><summary>Answers</summary>

1. The status line is the first thing in an HTTP reply. It was sent along with the first chunk.
2. The answer is incomplete; something failed partway.
3. The client already shows part of an answer. A retry would repeat it, or join two different answers into text no model wrote.
4. A client that disconnects while the provider keeps generating, and billing for, tokens nobody reads.

</details>

## Key terms

- **SSE**: server-sent events, the `data: …` line format used to stream over one HTTP response.
- **Commit point**: the moment the first chunk is sent; before it, a gateway can still retry or fall back; after it, it can only report.
- **`[DONE]`**: the completion marker; its absence means the stream is incomplete.
- **Upstream close**: stopping the provider's stream when the client goes away.

## Sources

- WHATWG, HTML Living Standard, "Server-sent events": <https://html.spec.whatwg.org/multipage/server-sent-events.html>
- Anthropic, "Streaming messages" (error events): <https://platform.claude.com/docs/en/build-with-claude/streaming>
- OpenAI, chat completions streaming reference: <https://platform.openai.com/docs/api-reference/chat-streaming>
