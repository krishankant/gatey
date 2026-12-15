# 01 · A pass-through proxy that speaks the OpenAI API

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [00a Why a separate LLM gateway?](00a-why-a-separate-gateway.md)** · **Next: [02 Provider adapters →](02-adapters.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **API** | The agreed shape of requests and replies between two programs. | `POST /v1/chat/completions` |
| **Endpoint** | One address in an API that does one job. | `/v1/chat/completions`, `/v1/models`, `/healthz` |
| **Proxy** | A program that sits in the middle: it receives a request, passes it on, and passes the answer back. | gatey itself |
| **OpenAI-compatible** | Accepts requests and returns replies in the same shape as OpenAI's API, so OpenAI's tools work with it. | the whole public surface of gatey |
| **SDK** | A library that wraps an API so you call functions instead of building HTTP requests. | `openai` in `scripts/ask.py` |
| **Base URL** | The address an SDK sends its requests to. Changing it points the SDK at a different server. | `base_url="http://localhost:4100/v1"` |
| **Schema validation** | Checking that a request has the right fields, of the right types, before doing anything with it. | `ChatRequest` in `gatey/types.py` |

## 1. The idea in one sentence

**A gateway's first job is to be a drop-in replacement for the provider: it accepts exactly the requests the app was already sending, and returns exactly the replies the app already understands, so switching an app to the gateway means changing one setting (the base URL) and nothing else.**

## 2. An analogy: the universal travel adaptor

Your laptop charger has one kind of plug. Every country has a different socket. You could carry a different charger for each country, or carry one charger and a **travel adaptor**. The adaptor accepts your plug unchanged on one side and fits the local socket on the other.

The OpenAI request format is the plug most apps already have. gatey is the adaptor: the app's side never changes, and chapter 02 adds the different "sockets", meaning each provider's own API.

**Where the analogy breaks:** a travel adaptor passes electricity through untouched. A gateway reads every request and can change it: pick a different model, refuse it, retry it, log it. That is the whole point of the rest of the course, and also why a gateway can break things a plain adaptor can't.

## 3. The generic architecture

```mermaid
sequenceDiagram
    participant App as App (OpenAI SDK)
    participant GW as Gateway
    participant P as Provider
    App->>GW: POST /v1/chat/completions<br/>{"model": "gatey-echo", "messages": [...]}
    GW->>GW: validate the request<br/>look up the alias
    GW->>P: the provider's own request
    P-->>GW: the provider's own reply
    GW-->>App: 200 {"object": "chat.completion", "choices": [...], "usage": {...}}
```

*In words: the app sends an OpenAI-shaped request to the gateway instead of to OpenAI. The gateway checks it, looks up which real model the alias means, calls the provider, and returns an OpenAI-shaped reply. The app can't tell that anything other than "an OpenAI-compatible server" answered.*

Three endpoints make up the minimum surface:

| Endpoint | What it's for |
| --- | --- |
| `POST /v1/chat/completions` | ask a question, get an answer (the main one) |
| `GET /v1/models` | list the names a client may ask for; many tools call this on start-up |
| `GET /healthz` | "are you alive?" for load balancers and monitoring (chapter 13) |

And two error rules matter from day one:

| Situation | Reply | Why it matters |
| --- | --- | --- |
| malformed request (missing `messages`) | `400`, `invalid_request_error` | the client's fault: retrying won't help |
| unknown model name | `404`, `model_not_found`, with the valid names | a typo should explain itself, not look like an outage |

Errors also use OpenAI's shape, `{"error": {"message", "type", "code"}}`, because the SDKs parse that shape into their own exception types.

## 4. A real example: the OpenAI format became the common plug

The OpenAI Chat Completions API wasn't designed as a standard, but it became one in practice. Two examples from official documentation:

- **Ollama**, a popular tool for running models locally, has a documentation page titled "OpenAI compatibility". It opens: "Connect OpenAI clients to Ollama. Ollama supports a subset of the OpenAI API." Its first example is a call to `http://localhost:11434/v1/chat/completions`.
- **Anthropic** offers an OpenAI SDK compatibility layer, so you can call Claude with the OpenAI SDK by changing the base URL. Its documentation is clear about the limits: it is "primarily intended to test and compare model capabilities, and is not considered a long-term or production-ready solution for most use cases."

Two lessons for a gateway:

1. **Choosing the OpenAI format for gatey's front door means almost every client already works.** That includes the OpenAI SDKs in many languages, most agent frameworks, and `curl`.
2. **"Compatible" means "a subset".** Both pages list which fields they support. gatey is the same: it understands `model`, `messages`, `stream`, `temperature`, `max_tokens` and `stream_options`, and silently ignores the rest. A client that sends `tools` today gets an answer without tools, not an error. That's a real trade-off, and we come back to it in chapter 14 when we compare with LiteLLM.

Sources: [Ollama, OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility) · [Anthropic, OpenAI SDK compatibility](https://platform.claude.com/docs/en/api/openai-sdk) · [OpenAI, Chat Completions API reference](https://platform.openai.com/docs/api-reference/chat)

## 5. Tutorial: the front door

### The request type

Everything starts with one Pydantic model. FastAPI uses it to validate every incoming request before our code runs:

```python title="gatey/types.py"
class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[Message]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    stream_options: dict | None = None
```

In plain words:

| Line | Meaning |
| --- | --- |
| `extra="ignore"` | fields we don't know (`top_p`, `tools`, …) are dropped, not rejected: the "subset" decision from section 4 |
| `model: str` | required: the alias the client wants |
| `messages: list[Message]` | required: each has a `role` (`system`, `user`, `assistant`) and `content` |
| everything else | optional, with a default |

### The endpoints

```python title="gatey/app.py"
    @app.get("/v1/models")
    async def models() -> dict:
        data = [{"id": a, "object": "model", "owned_by": "gatey"} for a in sorted(config.models)]
        return {"object": "list", "data": data}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest):
        alias = config.models.get(req.model)
        if alias is None:
            known = ", ".join(sorted(config.models))
            raise GatewayHTTPError(404, f"unknown model '{req.model}'. Available: {known}", "invalid_request_error", "model_not_found")
```

In plain words: `/v1/models` lists the aliases from the config file. The chat endpoint first checks that the alias exists, and if not, says which names do. The rest of the handler (the `dispatcher` lines you'll see if you open the file) is what chapters 02–05 build: choosing a deployment, calling it through an adapter, retrying and falling back. For this chapter, all you need to know is that it ends by calling a provider and turning its answer into an OpenAI reply.

### Run it

Start gatey in one terminal:

```bash
uv run gatey serve
```

In another, list the models:

```text
$ curl -s localhost:4100/v1/models
{"object": "list", "data": [{"id": "gatey-broken", ...}, {"id": "gatey-claude", ...},
 {"id": "gatey-echo", ...}, {"id": "gatey-fast", ...}, {"id": "gatey-primary-broken", ...},
 {"id": "gatey-slow", ...}, {"id": "gatey-small", ...}]}
```

(Shortened: each entry also has `"object": "model"` and `"owned_by": "gatey"`.)

Ask a question with plain `curl` and look at the whole reply, headers included:

```text
$ curl -si localhost:4100/v1/chat/completions -H 'content-type: application/json' \
    -d '{"model":"gatey-echo","messages":[{"role":"user","content":"What is a gateway?"}]}'
HTTP/1.1 200 OK
x-gatey-deployment: fake/echo
x-gatey-attempts: 1
content-type: application/json

{"id":"chatcmpl-14898428e48a406fafde1967","object":"chat.completion","created":1797289288,
 "model":"gatey-echo","choices":[{"index":0,"message":{"role":"assistant",
 "content":"fake reply to: What is a gateway?"},"finish_reason":"stop"}],
 "usage":{"prompt_tokens":4,"completion_tokens":7,"total_tokens":11}}
```

Now ask the same question with the **official OpenAI SDK**. The only change from talking to OpenAI is the base URL:

```python title="scripts/ask.py"
client = OpenAI(base_url=args.url, api_key="unused")
messages = [{"role": "user", "content": args.question}]
```

```text
$ uv run python scripts/ask.py "What is a gateway?"
fake reply to: What is a gateway?
```

The test suite pins this too: `tests/test_app.py::test_openai_sdk_works_unchanged` runs the real SDK against the app.

Finally, the two error rules:

```text
$ curl -s localhost:4100/v1/chat/completions -H 'content-type: application/json' \
    -d '{"model":"gatey-ecco","messages":[{"role":"user","content":"hi"}]}'
{"error":{"message":"unknown model 'gatey-ecco'. Available: gatey-broken, gatey-claude, gatey-echo,
 gatey-fast, gatey-primary-broken, gatey-slow, gatey-small","type":"invalid_request_error","code":"model_not_found"}}

$ curl -s localhost:4100/v1/chat/completions -H 'content-type: application/json' -d '{"model":"gatey-echo"}'
{"error":{"message":"invalid request: messages: Field required","type":"invalid_request_error","code":null}}
```

### Walking through one request

Take the `curl` request above, field by field:

| Step | What happens | Where |
| --- | --- | --- |
| 1 | FastAPI parses the JSON body into `ChatRequest`. `model="gatey-echo"`, one user message. | `gatey/types.py` |
| 2 | The handler finds `gatey-echo` in the config: one deployment, provider `fake`, model `echo`. | `ops/gatey.yaml` |
| 3 | The fake provider replies `fake reply to: What is a gateway?` and counts words as tokens: 4 in the question, 7 in the reply. | `gatey/providers/fake.py` |
| 4 | `to_openai` wraps it as a `chat.completion` with a fresh `id`, the time, and `"model": "gatey-echo"`. The client sees the alias it asked for, not the real model behind it. | `gatey/types.py` |
| 5 | Two headers say what really happened: which deployment answered (`fake/echo`) and how many tries it took (`1`). | `gatey/app.py` |

Step 4 is a design choice worth noticing. The reply says `gatey-echo`, not `echo`, so the app never learns which model it was given. That's what lets the gateway swap models without the app noticing. The headers carry the truth for anyone debugging.

## Self-check

1. What is the only thing that changes in an app that moves from calling OpenAI to calling gatey?
2. A client sends `"top_p": 0.9`. What does gatey do with it, and where is that decided?
3. Why does a typo in the model name return `404` with a list of names, rather than `500`?
4. The reply says `"model": "gatey-echo"`. How do you find out which real model answered?

<details><summary>Answers</summary>

1. The base URL (and the API key, which gatey doesn't check until chapter 06).
2. It's ignored, because of `extra="ignore"` in `ChatRequest`.
3. A 404 tells the client it's their mistake and how to fix it; a 500 would look like a gateway failure and might be retried.
4. The `x-gatey-deployment` response header.

</details>

## Key terms

- **OpenAI-compatible**: accepts and returns the OpenAI Chat Completions shapes, usually a subset of them.
- **Base URL**: the address an SDK talks to; pointing it at a gateway is how apps adopt one.
- **Alias**: the model name a client sends; the gateway maps it to a real deployment.
- **Validation**: rejecting a malformed request with a clear `400` before doing any work.

## Sources

- Ollama, "OpenAI compatibility": <https://docs.ollama.com/api/openai-compatibility>
- Anthropic, "OpenAI SDK compatibility": <https://platform.claude.com/docs/en/api/openai-sdk>
- OpenAI, Chat Completions API reference: <https://platform.openai.com/docs/api-reference/chat>
