# 14a · Tool calling and MCP: what gatey leaves out

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [14 Capstone: gatey vs LiteLLM](14-litellm.md)**

---

Agents don't just ask a model for text. They give it **tools** (look up an order, search the docs, check the weather) and let it decide when to use them. Many agents now get those tools from **MCP servers**. So a fair question about any gateway is: *does tool calling work through it, and does it do anything for MCP?*

For gatey the honest answer is **no, on purpose**. It keeps the course small. This page explains what tool calling and MCP are, shows exactly what happens when an agent sends tools through gatey today, lists what a gateway has to do to support them, and compares what other gateways offer. It is information only: gatey's code doesn't change.

## Words you'll meet

| Term | Plain meaning | Where it shows up |
| --- | --- | --- |
| **Tool** (or **function**) | Something your app can do, described to the model by a name, a sentence of description and a JSON Schema for its arguments. | the `tools` field of a request |
| **Tool call** | The model's reply saying "run this tool with these arguments", instead of (or as well as) text. | `tool_calls` (OpenAI format), a `tool_use` block (Anthropic) |
| **Tool result** | What your app sends back after running the tool, so the model can finish its answer. | a `role: "tool"` message (OpenAI), a `tool_result` block (Anthropic) |
| **Agent loop** | Ask the model, run any tools it calls, send the results back, repeat until it answers in text. | section 3 |
| **MCP** (Model Context Protocol) | An open standard for connecting AI apps to tool servers, so each tool is written once and works in any app that speaks MCP. | section 7 |
| **MCP server** | A program that offers tools (and data) over MCP: one for GitHub, one for a database, and so on. | section 7 |
| **MCP gateway** | A proxy between apps and MCP servers that adds sign-in, per-team access, rate limits and logs: an LLM gateway's ideas applied to tools. | sections 7 and 8 |

## 1. The idea in one sentence

**The model never runs a tool: it asks your app to, so a gateway's job in tool calling is to carry every step of that conversation intact, translating it between provider formats, and an MCP gateway does for tool servers what an LLM gateway does for models.**

## 2. An analogy: a waiter, a kitchen and an interpreter

A waiter (the model) takes your order but can't cook. They write a ticket ("one soup, no onions") and pass it to the kitchen (your app). The kitchen cooks and sends the plate back, and the waiter brings it to you with a word about it (the final answer).

Now put an interpreter between a waiter and a kitchen who speak different languages. That's a gateway in front of several providers. A good interpreter translates the whole ticket. A bad one translates the words they know and drops the rest. The waiter thinks the order went in, the kitchen never sees it, and you get a polite answer with no soup. That is gatey today.

MCP standardises the kitchen side: every kitchen takes the same ticket format, so a new kitchen plugs straight in. The MCP documentation uses its own analogy: "Think of MCP like a USB-C port for AI applications."

**Where the analogy breaks:** a real kitchen knows what it is allowed to cook. With tools, *your* app decides which tool calls to obey, and a model can be tricked into asking for the wrong one (chapter 11, prompt injection). The tickets need checking, not just carrying.

## 3. The generic architecture

```mermaid
sequenceDiagram
    participant App as Your app (agent)
    participant GW as LLM gateway
    participant M as Model provider
    participant T as Tool (your code or an MCP server)
    App->>GW: messages + tools (name, description, JSON Schema)
    GW->>M: the same, in this provider's format
    M-->>GW: tool call: get_weather({"city": "Paris"})
    GW-->>App: tool_calls, finish_reason "tool_calls"
    App->>T: run get_weather("Paris")
    T-->>App: {"temp_c": 14, "sky": "cloudy"}
    App->>GW: messages + the call + the result (role "tool")
    GW->>M: translated again
    M-->>GW: "It's 14 °C and cloudy in Paris."
    GW-->>App: final answer
```

*In words: the app sends its question together with a description of each tool. The model replies with a tool call: which tool, with which arguments. The gateway passes that back, and the app runs the tool itself, either its own code or a call to an MCP server. The app then sends a second request containing the whole conversation so far, including the call and its result, and the model writes the final answer. One question becomes two model requests (more if the model calls tools again), and the gateway must translate every one of them correctly in both directions.*

## 4. Real examples: what the providers say

**It's a conversation, not a single call.** OpenAI's function-calling guide: "Tool calling is a multi-step conversation between your application and a model via the OpenAI API." Anthropic's tool-use docs describe the same loop in their own format: "Claude responds with stop_reason: "tool_use" and one or more tool_use blocks", and "a second request sends the result back in a tool_result block so Claude can reply with the answer." Same idea, different field names. That difference is the gateway's problem (section 6).

**Tools cost tokens on every request.** OpenAI: "callable function definitions count against the model's context limit and are billed as input tokens." Anthropic lists where the extra tokens come from, starting with "The tools parameter in API requests (tool names, descriptions, and schemas)". The tool descriptions are sent again with every request in the loop.

**Local models do it too.** Ollama's docs: "Ollama supports tool calling (also known as function calling) which allows a model to invoke tools and incorporate their results into its replies." That's why the tutorial below can show a real tool call from `llama3.2:3b` on a laptop.

**MCP is a standard for the tool side.** From the MCP introduction: "MCP (Model Context Protocol) is an open-source standard for connecting AI applications to external systems."

## 5. Tutorial: what gatey does with tools today

`examples/ch14a/tools_through_gatey.py` asks "What's the weather in Paris right now?" with one tool, `get_weather`, offered. It sends the question twice straight to Ollama's OpenAI-compatible endpoint (without the tool, then with it), then makes the same two requests through gatey, whose `gatey-small` alias points at the same model. Finally it sends gatey the second step of the loop: the tool's result. With Ollama and `gatey serve` running:

```bash
uv run gatey keys create --name tools-demo --team demo   # prints a gk-… key
uv run python examples/ch14a/tools_through_gatey.py --key gk-…
```

Captured output:

```text
1. Straight to Ollama (llama3.2:3b)
  tools sent: no   HTTP 200  tokens in:  34  finish: length      tool call: -
  tools sent: yes  HTTP 200  tokens in: 159  finish: tool_calls  tool call: get_weather({"city":"Paris"})
2. Through gatey (gatey-small -> the same model)
  tools sent: no   HTTP 200  tokens in:  34  finish: length      tool call: -
  tools sent: yes  HTTP 200  tokens in:  34  finish: length      tool call: -
3. Through gatey: send back the tool's result (the second step of the loop)
  HTTP 400: {"error":{"message":"invalid request: messages.1.content: Input should be a valid string","type":"invalid_request_error","code":null}}
```

Reading it line by line:

1. **Straight to Ollama, the tool works.** With the tool offered, the model doesn't answer in text. It stops with `finish_reason: "tool_calls"` and asks for `get_weather({"city":"Paris"})`. (`length` on the other lines only means the 60-token cap cut the text answer short.)
2. **Through gatey, the tool silently disappears.** The second gatey request *did* include `tools`, yet it used 34 input tokens, the same as the request without tools, and got a plain text reply. gatey's `ChatRequest` is declared with `extra="ignore"` (chapter 01), so the `tools` field is dropped before the request reaches the model. The model never knew there was a tool. There's no error, so an agent won't notice unless it checks.
3. **The second step is rejected.** In the OpenAI format, the assistant message that made the call usually has `content: null`, and the result comes back as `role: "tool"`. gatey's `Message` allows only `system`, `user` or `assistant` roles and string content, so it answers 400. The output shows the first problem it hit, the null content. Sent with `content: ""` instead, the same request fails on the next problem: `messages.2.role: Input should be 'system', 'user' or 'assistant'`.

There's a reply side too: the Anthropic adapter keeps only the `text` blocks of a response (chapter 02), so a `tool_use` block from Claude would be thrown away even if the request had carried the tools.

**The worked numbers: what the tool descriptions cost.** From the Ollama lines above:

- One small tool added 159 − 34 = **125 input tokens** to the request. That includes the description, the schema and the text Ollama's template wraps around them.
- The loop sends them twice: the first request, and the request carrying the result. So one question with one tool costs 2 × 125 = **250 tokens** in tool descriptions alone.
- As a rough illustration, an agent offering 20 tools of the same size would send about 20 × 125 = **2,500 tokens** of descriptions per request. At gatey-small's price of $0.10 per million input tokens, that's 2,500 × $0.10 ÷ 1,000,000 = **$0.00025** per request, or **$250 per million requests**, before the user has typed a word. (Real tools vary in size. Count your own.)

This is why a gateway that supports tools needs to know about them: they change token counts, limits and costs (chapters 07 and 08), and the cache (section 6).

## 6. What adding tool calling to a gateway takes

A gateway that supports tools has to translate each part of the loop between formats. gatey's public API is the OpenAI chat format, and its providers include Anthropic and Ollama:

| Part of the loop | OpenAI chat format (gatey's public API) | Anthropic Messages format |
| --- | --- | --- |
| Describing a tool | `tools[].function` with `name`, `description`, `parameters` (JSON Schema) | `tools[]` with `name`, `description`, `input_schema` |
| The model asks for a call | `message.tool_calls[]`; `function.arguments` is a JSON **string** | a `tool_use` content block; `input` is a JSON **object** |
| Why the model stopped | `finish_reason: "tool_calls"` | `stop_reason: "tool_use"` |
| Sending the result back | a separate message, `role: "tool"`, with `tool_call_id` | a `tool_result` block inside a **user** message, with `tool_use_id` |
| Streaming the call | the arguments arrive as pieces of a string | `input_json_delta` events |

Ollama's own `/v1` endpoint already speaks the OpenAI format (the tutorial used it), so for Ollama the work is mostly *not dropping* the fields.

Then every feature in this course needs a tool-aware version:

| Chapter | What changes with tools |
| --- | --- |
| 01 Pass-through | `tools`, `tool_choice`, the `tool` role and `content: null` become part of the accepted request, not silently ignored or rejected. |
| 02 Adapters | each adapter translates the rows of the table above, both ways. |
| 03 Streaming | partial tool-call arguments are streamed and reassembled, not just text deltas. |
| 07–08 Limits and cost | the token estimate before the call has to count the tool descriptions (section 5's 125 tokens per tool). |
| 09 Caching | the cache key must include `tools`. The same question with a different tool list is a different request. |
| 10 Observability | tool names and call counts are useful span attributes; arguments and results are content, behind the same opt-in as prompts. |
| 11 Guardrails | tool arguments and tool results are new places for PII to leak and for injected instructions to arrive. |

None of this is exotic. It's the same work gatey already does for text, applied to more fields. That's why it was left out: it would roughly double chapters 01–03 without teaching a new idea.

## 7. MCP: a different layer, two ways a gateway can be involved

Tool calling is how the **model** asks for a tool. MCP is how the **app** finds and calls tools. The two meet in the app:

```mermaid
flowchart LR
    App[Your app<br/>MCP client] -->|1. list tools| MS[(MCP servers<br/>GitHub, DB, docs…)]
    App -->|2. chat request with those tools| LG[LLM gateway]
    LG --> P[Model providers]
    App -->|3. call the chosen tool| MG[MCP gateway<br/>optional]
    MG --> MS
```

*In words: the app asks its MCP servers which tools they offer and passes those tools to the model in an ordinary chat request through the LLM gateway. When the model asks for a tool, the app calls the MCP server, either directly or through an MCP gateway that sits in front of all the servers. The LLM gateway only ever sees tool definitions and tool calls in chat requests. Whether they came from MCP is invisible to it.*

So there are two separate things a gateway can offer:

1. **Pass tool calls through (LLM gateway side).** The app is the MCP client and does the MCP work itself. The gateway only needs section 6's tool calling. This is what gatey would need first, and it's enough for MCP-based agents to work through it.
2. **Be an MCP gateway (tool side).** The gateway connects to the MCP servers itself and gives apps one endpoint for all of them. It adds sign-in, which teams may use which tools, rate limits and audit logs for tool calls: virtual keys (chapter 06), limits (chapter 07) and observability (chapter 10), applied to tools instead of models. The product descriptions in section 8 list exactly these features.

The second is a separate product surface. Kong's documentation says so directly: its AI MCP Proxy plugin "is not invoked as part of an LLM request flow. Instead, it's part of an MCP request flow."

## 8. What other gateways offer

From each product's documentation (linked in Sources), read December 2026. Products change quickly, so check the current docs before choosing.

| Gateway | Tool calling through the gateway | MCP gateway |
| --- | --- | --- |
| **gatey** | No: `tools` dropped, the tool-result step rejected (section 5) | No |
| **LiteLLM** | Yes. It even has a fallback for models without native support: "For Models/providers without function calling support, LiteLLM allows you to add the function to the prompt". | Yes: "LiteLLM Proxy provides an MCP Gateway that allows you to use a fixed endpoint for all MCP tools and control MCP access by Key, Team." |
| **Agent Router** (formerly Envoy AI Gateway) | Yes: its supported-endpoints page lists "Function calling" for chat completions | Yes: it can "Aggregate multiple MCP servers into a single unified endpoint", apply "OAuth authentication, fine-grained access control over the tool access, and upstream API key injection", and "Filter tools to control which capabilities are exposed to clients". |
| **Kong AI Gateway** | Yes: its AI Proxy plugin lists "Function calling" as supported. | Yes, in the Enterprise offering: the AI MCP Proxy plugin "acts as a protocol bridge, translating between MCP and HTTP so that MCP-compatible clients can either call existing APIs or interact with upstream MCP servers through Kong." |
| **Portkey** | Yes: "Portkey’s AI Gateway supports function calling across major foundational models." | Yes: "The MCP Gateway is Portkey’s solution for managing access to MCP servers. It acts as a proxy between MCP Clients and MCP servers, handling authentication, access control, and logging." |
| **OpenRouter** | Yes: "OpenRouter standardizes the tool calling interface across models and providers" | Not covered in the docs linked here |
| **Cloudflare AI Gateway** | Passes requests on to the provider, so tools work in that provider's own format. It also has a unified OpenAI-compatible endpoint. | Not covered in the docs linked here |

The pattern: tool calling is now a basic requirement for a production LLM gateway, and the larger products are adding a second, tool-side gateway for MCP. The ideas are the ones this course built: keys, limits, logs and an allow-list, applied to a new kind of traffic.

## Self-check

1. In the tutorial, the gatey request with tools used 34 input tokens. What does that number prove?
2. Why does a one-question, one-tool conversation cost the tool descriptions twice?
3. gatey answered the tool-result step with 400. Name the two separate reasons.
4. Why must a cache key include the `tools` field?
5. An agent gets its tools from three MCP servers and sends chat requests through an LLM gateway. Does the LLM gateway need to speak MCP?

<details><summary>Answers</summary>

1. That `tools` never reached the model: the request without tools also used 34, while Ollama with the tool used 159. The field was dropped silently (`extra="ignore"`).
2. The loop is two model requests (the question, then the question plus the call and its result), and each request carries the full tool list.
3. The assistant message that made the call has `content: null` (gatey requires a string), and the result uses `role: "tool"` (gatey allows only system, user and assistant).
4. The same messages with a different tool list can get a different reply (a tool call instead of text), so a cache that ignores `tools` could serve the wrong one.
5. No. The app is the MCP client; the gateway sees ordinary tool definitions and tool calls. It only needs tool calling. An MCP gateway is a separate, optional layer in front of the MCP servers.

</details>

## Key terms

- **The model asks, your app runs**: tool calling is a loop of at least two model requests.
- **Silent drop**: gatey accepts `tools` and ignores them, so the failure shows up as missing behaviour, not an error.
- **Translation**: OpenAI `tool_calls` / `role: "tool"` vs Anthropic `tool_use` / `tool_result`, plus streaming of partial arguments.
- **Tools cost tokens**: the descriptions are input tokens on every request in the loop.
- **Two layers**: tool calling passes through the LLM gateway; an MCP gateway is a separate proxy in front of tool servers.

## Sources

- OpenAI: function calling: <https://platform.openai.com/docs/guides/function-calling>
- Anthropic: tool use overview: <https://docs.claude.com/en/docs/agents-and-tools/tool-use/overview>
- Anthropic: streaming (`input_json_delta`): <https://docs.claude.com/en/docs/build-with-claude/streaming>
- Ollama: tool calling: <https://docs.ollama.com/capabilities/tool-calling>
- Model Context Protocol: what is MCP?: <https://modelcontextprotocol.io/docs/getting-started/intro>
- LiteLLM: function calling: <https://docs.litellm.ai/docs/completion/function_call>
- LiteLLM: MCP gateway: <https://docs.litellm.ai/docs/mcp>
- Agent Router (Envoy AI Gateway): supported endpoints: <https://aigateway.envoyproxy.io/docs/capabilities/llm-integrations/supported-endpoints>
- Agent Router (Envoy AI Gateway): MCP gateway: <https://aigateway.envoyproxy.io/docs/capabilities/mcp/>
- Kong: AI Proxy plugin: <https://developer.konghq.com/plugins/ai-proxy/>
- Kong: AI MCP Proxy plugin: <https://developer.konghq.com/plugins/ai-mcp-proxy/>
- Portkey: function calling: <https://portkey.ai/docs/product/ai-gateway/multimodal-capabilities/function-calling>
- Portkey: MCP gateway: <https://portkey.ai/docs/product/mcp-gateway>
- OpenRouter: tool calling: <https://openrouter.ai/docs/guides/features/tool-calling>
- Cloudflare AI Gateway: providers: <https://developers.cloudflare.com/ai-gateway/usage/providers/>
