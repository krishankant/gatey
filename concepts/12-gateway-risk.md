# 12 · The gateway as a risk

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [11 Guardrails](11-guardrails.md)** · **Next: [13 Running it for real](13-operations.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Single point of failure** | One part whose failure stops everything that depends on it. | gatey itself: every model call goes through it |
| **Blast radius** | How much is affected when one thing goes wrong. | one stolen key vs the admin token |
| **Admin API** | Endpoints for managing the gateway itself (keys, spend, reloads), not for calling models. | `/admin/*` |
| **Least privilege** | Every key can do only what its holder needs, nothing more. | virtual keys can't use `/admin` |
| **Constant-time comparison** | Comparing secrets in a way that takes the same time whether the first or the last character is wrong, so timing reveals nothing. | `hmac.compare_digest` |
| **Threat model** | A list of who might abuse the system, how, and what stops them. | the table in section 5 |
| **CVE** | A public, numbered record of a security vulnerability in a specific product. | section 4 |
| **Fail open / fail closed** | When a dependency breaks: carry on without it / refuse. | the table at the end of section 5 |

## 1. The idea in one sentence

**A gateway concentrates everything worth attacking (every provider key, every prompt, every answer, the power to spend money) in one service that every app depends on, so it must be harder to break into and better at failing than any app behind it.**

## 2. An analogy: the building's master key

Giving every office its own key and keeping the master key at the front desk is safer than handing out copies of the master. Each office key opens one door; losing one is an annoyance.

But now the front desk matters enormously. If someone takes the master key, every door is open. If the front desk is closed, nobody gets in at all. So the desk gets a locked drawer for the master key (the admin token, kept apart from office keys), a rule that anything too big doesn't come through the door (the size cap), a visitors' book that never writes down a key (the log filter), and a decision for every power cut: do the doors lock, or stay open?

**Where the analogy breaks:** a building's front desk is one desk. A gateway can run as several copies at once (chapter 13), so "the desk is closed" can be made rare. That doesn't help with the master key: every copy holds the same one.

## 3. The generic architecture

```mermaid
flowchart LR
    subgraph outside[network]
        APP[apps with<br/>virtual keys]
        OPS[operator with<br/>admin token]
        X[anyone else]
    end
    APP -->|/v1/*| CAP
    OPS -->|/admin/*| CAP
    X --> CAP
    CAP[size cap<br/>413] --> AUTH{which door?}
    AUTH -->|/v1| VK[virtual key check<br/>401 / 403]
    AUTH -->|/admin| AT[admin token check<br/>404 if disabled, 401 if wrong]
    VK --> GW[gateway pipeline]
    AT --> ADM[keys, spend, reload]
    GW --> PK[(provider keys:<br/>only here)]
    GW --> ST[(state: key hashes,<br/>buckets, spend, cache)]
    GW --> LOG[logs: scrubbed]
```

*In words: every request first meets a size cap. Model calls need a virtual key; management calls need a separate admin token, and the admin API doesn't exist at all unless that token is configured. The provider keys exist only inside the gateway. The state file holds key hashes, never keys. Logs pass through a filter that blanks anything that looks like a secret.*

## 4. Real examples: gateways get the same bugs as everything else

LiteLLM is one of the most widely used open-source LLM gateways (chapter 14 compares gatey with it). Its public vulnerability record shows exactly where a gateway's risks concentrate. Five entries from the US National Vulnerability Database, each matching a part of gatey you've already built:

- **The authentication query itself.** CVE-2026-42208 (critical, 9.8): "a database query used during proxy API key checks mixed the caller-supplied key value into the query text instead of passing it as a separate parameter. An unauthenticated attacker could send a specially crafted Authorization header to any LLM API route … An attacker could read data from the proxy's database and may be able to modify it". The code that checks keys is the most exposed code in a gateway: every request, authenticated or not, reaches it. gatey's key check (chapter 06) hashes the presented key and passes the hash as a query *parameter*, so the caller's text never becomes part of the SQL.
- **The cache, across tenants.** CVE-2026-89032 (high, 7.7): "a tenant isolation bypass vulnerability in the semantic cache layer that allows authenticated users to read other tenants' cached responses". This is exactly the failure chapter 09 designed against: gatey's cache key always includes the caller's team.
- **Keys in the logs.** CVE-2026-147682 (low, 3.8): affected versions "stores full virtual keys in LiteLLM_SpendLogs, LiteLLM_ErrorLogs, and failure callbacks when a request fails authorization checks, because key hashing skipped values carrying the "Bearer " prefix." That's the case chapter 10's test covers: a request with a *wrong* key, then a search of every log for it.
- **The admin powers.** CVE-2026-35029 (high, 8.8): "the /config/update endpoint does not enforce admin role authorization. A user who is already authenticated into the platform can then use this endpoint to modify proxy configuration and environment variables", leading to remote code execution. gatey's admin API has a separate token that a virtual key can never satisfy, and it has no endpoint that *writes* configuration at all: `/admin/reload` only re-reads the file on disk.
- **The route the check thinks it's checking.** CVE-2026-49468 (critical, 9.8): "The auth layer derived the effective route from request.url.path …, which Starlette reconstructs from the Host header. A crafted Host could therefore make the auth gate evaluate a different route from the one FastAPI dispatched." gatey attaches its checks to the routes themselves (FastAPI dependencies), so the check always runs for the route that actually handles the request.

None of this is a reason to avoid LiteLLM, which fixed each of these. It's evidence of where attackers look: the key check, the cache, the logs, the admin powers. gatey has all four, so this chapter tests them.

Sources: [NVD CVE-2026-42208](https://nvd.nist.gov/vuln/detail/CVE-2026-42208) · [NVD CVE-2026-89032](https://nvd.nist.gov/vuln/detail/CVE-2026-89032) · [NVD CVE-2026-147682](https://nvd.nist.gov/vuln/detail/CVE-2026-147682) · [NVD CVE-2026-35029](https://nvd.nist.gov/vuln/detail/CVE-2026-35029) · [NVD CVE-2026-49468](https://nvd.nist.gov/vuln/detail/CVE-2026-49468)

## 5. Tutorial: closing the doors, and deciding how each part fails

### The admin API: absent unless asked for, and a different key

```python title="gatey/admin.py"
def admin_router(keys: KeyStore, ledger: Ledger, token: str, reload: Callable[[], Any] | None = None) -> APIRouter:
    expected = token.encode()

    def require_admin(authorization: str | None = Header(default=None)) -> None:
        given = (authorization or "").removeprefix("Bearer ").strip().encode()
        # compare_digest takes the same time wherever the first wrong byte is, so timing leaks nothing
        if not hmac.compare_digest(given, expected):
            raise GatewayHTTPError(401, "invalid admin token", "authentication_error", "invalid_admin_token")

    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
```

Three decisions in nine lines:

1. **Absent by default.** The router is only added to the app when `GATEY_ADMIN_TOKEN` is set. Without it, `/admin/keys` isn't "forbidden", it doesn't exist: 404. There's nothing to attack.
2. **A different secret.** The admin token is compared with the admin token, never looked up in the key table, so no virtual key, however privileged its owner thinks it is, can pass.
3. **Constant time.** A normal `==` stops at the first wrong character, so a wrong guess whose first ten characters are right takes slightly longer to reject than one wrong from the start. Over many tries, an attacker can measure that and recover the token character by character. `hmac.compare_digest` takes the same time either way.

### A size cap, before anything parses the body

A gateway reads every request body into memory and parses it as JSON, so a 2 GB body would need 2 GB of memory before anything could reject it. `limits.max_body_bytes` refuses big bodies before any of that:

```python title="gatey/bodylimit.py"
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None and length.isdigit() and int(length) > self.max_bytes:
            return await self.refuse(send)
        # Read the body up to the cap, then hand the app the buffered copy.
        chunks, total, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return await self.app(scope, _replay([message]), send)
            chunks.append(message.get("body", b""))
            total += len(chunks[-1])
            if total > self.max_bytes:
                return await self.refuse(send)
            more = message.get("more_body", False)
        await self.app(scope, _replay([{"type": "http.request", "body": b"".join(chunks), "more_body": False}], receive), send)
```

Checking the `Content-Length` header isn't enough on its own: a client can leave it out and send the body in chunks. So the middleware also counts the bytes as they arrive, and refuses as soon as the count passes the cap.

### The log filter: for the secret nobody meant to log

gatey's own code never logs a key. But libraries log things, and error messages from providers sometimes include more than you'd like. So at startup, `gatey serve` installs a filter on every log handler:

```python title="gatey/cli.py"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config(args.config)
    admin_token = os.environ.get("GATEY_ADMIN_TOKEN") or None
    provider_secrets = [os.environ.get(p.key_env, "") for p in config.providers.values() if p.key_env]
    logfilter.install([*provider_secrets, admin_token or ""])  # before anything can log a secret
```

```python title="gatey/logfilter.py"
class SecretScrubber(logging.Filter):
    """Replaces virtual keys, bearer tokens and the given literal secrets with [REDACTED]."""

    def __init__(self, literals: list[str] | None = None):
        super().__init__()
        self.literals = sorted({s for s in (literals or []) if s and len(s) >= 8}, key=len, reverse=True)

    def scrub(self, text: str) -> str:
        for s in self.literals:
            text = text.replace(s, "[REDACTED]")
        text = _VIRTUAL_KEY.sub("[REDACTED]", text)
        return _BEARER.sub(r"\1[REDACTED]", text)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()  # the message with its arguments filled in
        record.msg, record.args = self.scrub(message), None
        return True
```

It blanks three things: the exact values of the provider keys and the admin token, anything shaped like a gatey virtual key, and whatever follows `Bearer`. `examples/ch12/scrub_demo.py` logs three careless lines through it:

```text
INFO some.library: calling provider with headers {'x-api-key': '[REDACTED]'}
INFO some.library: auth failed for Authorization: Bearer [REDACTED]
WARNING some.library: upstream said: invalid key [REDACTED] (request 4f2a)
```

This is the last line of defence, not the first. A filter only knows the shapes and values it was told about.

### Run it

Started without `GATEY_ADMIN_TOKEN`, then with it (`max_body_bytes: 1000000` in `ops/gatey.yaml`):

```text
--- started without GATEY_ADMIN_TOKEN
GET /admin/keys with any token  -> 404
--- started with GATEY_ADMIN_TOKEN set
GET /admin/keys, no token       -> {"error":{"message":"invalid admin token","type":"authentication_error","code":"invalid_admin_token"}} 401
GET /admin/keys, a virtual key  -> 401
GET /admin/keys, admin token    -> 200
POST 1.1 MB body (cap 1,000,000) -> {"error":{"message":"request body is larger than the 1000000-byte limit","type":"invalid_request_error","code":"request_too_large"}} 413
```

The admin token appeared nowhere in the server's log for that run.

### A threat table

Who might abuse gatey, how, and what stops them. The last column matters as much as the third.

| Who | What they try | What gatey does | What gatey doesn't do |
| --- | --- | --- | --- |
| An app whose virtual key leaks | call models, spend money | the key's model allow-list, rate limit and daily budget cap the damage; `gatey keys revoke` ends it (ch06–08) | notice the theft; that needs someone watching spend per key (ch10) |
| Anyone who can reach the port | the admin API | absent unless configured; separate token; constant-time check | TLS. gatey speaks plain HTTP on 127.0.0.1 by default; put it behind something that terminates TLS before exposing it |
| Anyone who can reach the port | exhaust memory with huge bodies | 413 above `max_body_bytes` | limit the number of connections; that's the job of whatever sits in front |
| Another team | read your cached answers | cache entries are scoped by team and alias (ch09) | — |
| Someone with the log files | collect keys or prompts | logs hold key ids, not keys; no message text unless `capture_content`; the filter blanks secret shapes (ch10) | — |
| Someone with the state file | collect keys or prompts | keys are stored as SHA-256 hashes only (ch06) | protect cached **answers**: the cache table holds them in plain text. Treat the state file like a database of your users' conversations |
| A user of an app | prompt injection | flags it (ch11) | stop it; see ch11's measurement |
| Someone who can edit `ops/gatey.yaml` | point an alias at their own server | nothing: the config file is trusted | protect it with file permissions; it is as sensitive as the provider keys |

### How each dependency fails

gatey depends on four things it doesn't control. For each, it has to decide in advance: if this breaks, carry on without it (fail open) or refuse (fail closed)?

| Dependency | If it breaks, gatey… | Why |
| --- | --- | --- |
| **State store** (SQLite) | fails **closed**: `503 state_unavailable`, and `/readyz` reports it | without it there are no keys to check, no limits and no budgets. Carrying on would mean serving anyone, without limit |
| **Moderation model** | fails **closed** by default (`503 guardrail_unavailable`); `fail_open: true` is a per-alias choice (ch11) | an unchecked answer is the thing the check exists to prevent; some uses can accept that risk, so it's configurable |
| **Embedding model** (semantic cache) | fails **open**: calls the model, `x-gatey-cache: unavailable`, logs a warning | a cache only saves time and money. Losing it costs money, not safety |
| **A provider** | retries, then falls back (ch05); if every option fails, returns the provider's error | there's no answer to give without a model; the only question is how hard to try first |

The state-store and cache rows are real behaviour, each pinned by a test (`test_state_store_down_fails_closed_with_a_clear_503`, `test_broken_embedding_model_fails_open`). Both were found while writing this chapter: before, a missing embedding model failed every request to a semantic-cache alias with a bare `500 Internal Server Error`, and a broken state store did the same. Deciding how each dependency fails is easy to skip until you list them.

## Self-check

1. Why does gatey answer 404, not 401, for `/admin/keys` when no admin token is configured?
2. Why isn't checking `Content-Length` enough to enforce a body size cap?
3. CVE-2026-42208 was in the key check. Why is the key check the most exposed code in a gateway?
4. Why does a broken embedding model fail open, but a broken moderation model fail closed by default?
5. gatey stores key hashes, not keys. What sensitive data does the state file still hold?

<details><summary>Answers</summary>

1. Because the admin API doesn't exist in that case. A 401 would say "there's something here, you just lack the key". A 404 says there's nothing to attack.
2. The header is optional: a client can send the body in chunks without it, or send a false value. The middleware counts the actual bytes too.
3. Every request reaches it, including requests from people who have no key at all. Code behind authentication is only reachable by people who passed it.
4. The cache only saves time and money, so carrying on without it is safe, just more expensive. Moderation exists to stop unsafe answers; carrying on without it would send exactly what it's there to stop.
5. Cached answers in plain text (and the questions' hashes and embeddings), plus spend records showing which team used which model when.

</details>

## Key terms

- **Concentration**: every provider key, prompt and answer passes through one service; protect it accordingly.
- **Separate admin token**, absent by default, compared in constant time.
- **Size cap** before parsing; **log filter** as the last line of defence.
- **Decide failure modes in advance**: state store and moderation fail closed; the cache fails open.

## Sources

- NVD, CVE-2026-42208 (LiteLLM, SQL injection in the API key check): <https://nvd.nist.gov/vuln/detail/CVE-2026-42208>
- NVD, CVE-2026-89032 (LiteLLM, semantic cache tenant isolation bypass): <https://nvd.nist.gov/vuln/detail/CVE-2026-89032>
- NVD, CVE-2026-147682 (LiteLLM, virtual keys stored in logs): <https://nvd.nist.gov/vuln/detail/CVE-2026-147682>
- NVD, CVE-2026-35029 (LiteLLM, /config/update missing admin authorization): <https://nvd.nist.gov/vuln/detail/CVE-2026-35029>
- NVD, CVE-2026-49468 (LiteLLM, Host-header route confusion in the auth layer): <https://nvd.nist.gov/vuln/detail/CVE-2026-49468>
