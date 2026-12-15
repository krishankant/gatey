# 06 · Virtual keys: who is calling?

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [05 Reliability](05-reliability.md)** · **Next: [07 Rate limits](07-rate-limits.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Provider key** | The secret that lets you call Anthropic, OpenAI and so on, and that they bill. | `api_key_env: ANTHROPIC_API_KEY` |
| **Virtual key** | A key the gateway gives to one app. It works only against the gateway, never against a provider directly. | `gk-…`, the `keys` table |
| **Bearer token** | A secret sent in the `Authorization: Bearer <secret>` header. Whoever holds ("bears") it gets in. | `gatey/auth.py` |
| **Hash** | A one-way fingerprint of a value: easy to compute, practically impossible to reverse. | the `hash` column |
| **Allow-list** | The models (aliases) a key may use. Anything not on it is refused. | `--models gatey-small,gatey-echo` |
| **Revoke** | Switch a key off, at once, without touching any other key. | `gatey keys revoke` |
| **401 / 403** | "I don't know who you are" vs "I know who you are, and you may not do this". | `invalid_api_key`, `model_not_allowed` |

## 1. The idea in one sentence

**Give every app its own gateway key, keep the real provider keys inside the gateway, and you can tell callers apart, limit each one, and switch one off without touching the others.**

Everything in the next three chapters (rate limits, budgets, caching scoped per team) needs this one fact: *who is calling?*

## 2. An analogy: a hotel key card

A hotel doesn't hand every guest the master key. Each guest gets a card that opens their own room and the gym, but not the kitchen. If a guest loses their card, the front desk cancels that one card; nobody else has to change anything. The master key never leaves the building.

- The **master key** is the provider key.
- The **key card** is the virtual key.
- **Which doors it opens** is the allow-list.
- **Cancelling a lost card** is revoking.

**Where the analogy breaks:** a key card is a physical object; a virtual key is a string. A string can be copied without anyone noticing, pasted into a chat, or committed to a repository. That's why the gateway must be able to revoke a key immediately, and why it stores only a fingerprint of each key, never the key itself.

## 3. The generic architecture

```mermaid
flowchart LR
    A[app A<br/>key gk-…a] -->|Bearer gk-…a| GW
    B[app B<br/>key gk-…b] -->|Bearer gk-…b| GW
    subgraph GW[gateway]
        H[hash the presented key] --> L{in the keys table,<br/>not revoked?}
        L -->|no| R401[401 invalid_api_key]
        L -->|yes| M{model on the<br/>key's allow-list?}
        M -->|no| R403[403 model_not_allowed]
        M -->|yes| NEXT[rate limits, budgets,<br/>cache, dispatch]
    end
    NEXT -->|provider key,<br/>only ever here| P[(providers)]
```

*In words: each app sends its own gateway key. The gateway hashes it and looks the hash up. An unknown or revoked key gets a 401. A known key asking for a model it isn't allowed gets a 403. Only then does the request go on, and only the gateway ever holds the provider's key.*

## 4. A real example: secrets that leak, and keep working

In February 2025, Truffle Security scanned a snapshot of Common Crawl, a public archive of web pages that many language models are trained on. They report finding "11,908 Live Secrets ... in 400TB of web data", where "a 'live' secret authenticates successfully", spread across "2.76 Million Web Pages". "63% were repeated across multiple web pages", and "nearly 1,500 unique Mailchimp API keys were hardcoded in front-end HTML and JavaScript", because "developers hardcoded them into HTML forms and JavaScript snippets instead of using server-side environment variables."

Two lessons carry straight over to model providers:

1. **Keys end up where they shouldn't.** Every app that holds a provider key is one more place it can leak from: a front-end bundle, a log, a repository, a support ticket.
2. **A leaked key keeps working until someone revokes it.** If ten apps share one provider key, revoking it breaks all ten, so people hesitate, and the leak stays live.

A gateway fixes both. Provider keys exist in exactly one place. Each app gets its own virtual key, so a leaked one can be revoked in seconds and only that app notices.

Source: [Truffle Security, "Research finds 12,000 'Live' API Keys and Passwords in DeepSeek's Training Data" (27 February 2025)](https://trufflesecurity.com/blog/research-finds-12-000-live-api-keys-and-passwords-in-deepseek-s-training-data)

## 5. Tutorial: keys for two apps

### Storing a key: only its fingerprint

```python title="gatey/keys.py"
def hash_secret(secret: str) -> str:
    # A fast hash is right here: the secret is 32 random bytes, so there's nothing to guess.
    # (Passwords chosen by people need a slow hash such as bcrypt or argon2 instead.)
    return hashlib.sha256(secret.encode()).hexdigest()
```

Why store a hash? If someone copies the database file, they get fingerprints, not keys. When a request arrives, gatey hashes the presented key and looks for that fingerprint.

Why is a *fast* hash (SHA-256) fine here, when passwords need a deliberately *slow* one? A person's password is guessable: an attacker with the hash can try millions of likely passwords per second. A gatey key is 32 random bytes from `secrets.token_urlsafe(32)`: 2²⁵⁶ possibilities. Even at a trillion guesses a second, trying them all would take vastly longer than the age of the universe. There's nothing to guess, so the slowness would buy nothing.

### Creating a key: the secret is shown once

```python title="gatey/keys.py"
        secret = "gk-" + secrets.token_urlsafe(32)
        key = VirtualKey("key_" + secrets.token_hex(4), name, team, models, rpm, tpm, daily_budget_usd)
```

The `gk-` prefix makes gatey keys easy to recognise, both for people and for secret scanners that look for known key shapes in code and logs.

### Checking a request

```python title="gatey/auth.py"
def authenticate(header: str | None, keys: KeyStore) -> VirtualKey:
    if not header:
        raise _refuse("missing API key")
    scheme, _, secret = header.partition(" ")
    if scheme.lower() != "bearer" or not secret.strip():
        raise _refuse("malformed Authorization header")
    key = keys.verify(secret.strip())
    if key is None:
        raise _refuse("invalid or revoked API key")
    return key
```

Note what `_refuse` never does: repeat the key it was given. Error messages end up in logs, and a log full of rejected keys is a list of keys someone tried, some of them real.

Turning it on is one line of config:

```yaml title="ops/gatey.yaml"
state_path: var/gatey.db
auth:
  required: true
```

### Run it

Start gatey (`uv run gatey serve`) and create two keys for a support team: `app-a` may only use two aliases; `app-b` may use everything.

```text
$ uv run gatey keys create --name app-a --team support --models gatey-small,gatey-echo
created key_4aa3bbf6  name=app-a  team=support
secret: gk-LFy-ydHac…
This secret is shown once. Store it now; gatey keeps only its hash.
$ uv run gatey keys create --name app-b --team support
created key_226e7525  name=app-b  team=support
secret: gk-UHfjjuA8f…
This secret is shown once. Store it now; gatey keeps only its hash.
$ uv run gatey keys list
id            name             team         models                         rpm     tpm budget/day  status
key_4aa3bbf6  app-a            support      gatey-small,gatey-echo           -       -          -  active
key_226e7525  app-b            support      *                                -       -          -  active
```

(The secrets are shortened here. The real ones are 46 characters long.)

What the database holds:

```text
$ sqlite3 var/gatey.db 'select id, name, hash from keys'
key_4aa3bbf6|app-a|24abf02597ca976093a408dd32d0f82d267fb956ab621d216abf3731fc75d8ae
key_226e7525|app-b|97a33ec927faf7ec56ccdbf234a9c6890d8fa50fffbd3e2a35ff0f652d5be83e
```

No secrets, only fingerprints. Now seven requests (`$A` and `$B` hold the two secrets):

```bash
curl -s localhost:4100/v1/chat/completions -H "Authorization: Bearer $A" -H 'content-type: application/json' \
  -d '{"model":"gatey-small","max_tokens":20,"messages":[{"role":"user","content":"Name one planet."}]}'
```

```text
--- 1. no key
{"error":{"message":"missing API key. Send 'Authorization: Bearer <your gatey key>'.","type":"invalid_request_error","code":"invalid_api_key"}}  [HTTP 401]
--- 2. a wrong key
{"error":{"message":"invalid or revoked API key. Send 'Authorization: Bearer <your gatey key>'.","type":"invalid_request_error","code":"invalid_api_key"}}  [HTTP 401]
--- 3. app-a, gatey-small
{… "model":"gatey-small", … "content":"Mars." … "usage":{"prompt_tokens":29,"completion_tokens":4,"total_tokens":33}}  [HTTP 200]
--- 4. app-a, gatey-claude (not in its list)
{"error":{"message":"this key may not use 'gatey-claude'. Allowed: gatey-echo, gatey-small","type":"permission_error","code":"model_not_allowed"}}  [HTTP 403]
--- 5. app-a, /v1/models
{"object":"list","data":[{"id":"gatey-echo","object":"model","owned_by":"gatey"},{"id":"gatey-small","object":"model","owned_by":"gatey"}]}
--- 6. revoke app-a, then retry 3
revoked key_4aa3bbf6
{"error":{"message":"invalid or revoked API key. Send 'Authorization: Bearer <your gatey key>'.","type":"invalid_request_error","code":"invalid_api_key"}}  [HTTP 401]
--- 7. app-b still works
{… "content":"Jupiter." …}  [HTTP 200]
```

### Walking through it

| # | What happened | Why |
| --- | --- | --- |
| 1 | 401 | no `Authorization` header at all |
| 2 | 401, and the message doesn't contain `gk-not-a-real-key` | its hash isn't in the table; the presented key is never echoed |
| 3 | 200 | known key, allowed model |
| 4 | **403**, not 401 | gatey knows exactly who this is; this key just may not use `gatey-claude` |
| 5 | two models listed | `/v1/models` shows each key only what it may use, so an app can't even discover the rest |
| 6 | 401 straight after revoking | the revoke wrote one row; the very next request saw it, with no restart |
| 7 | 200 | revoking `app-a` didn't touch `app-b`: that's the point of one key per app |

And the server's log for all of this contains no `gk-` secrets at all: `grep -c gk- serve.log` printed `0`.

Notice too that the 401 and 403 errors use the same JSON shape as the OpenAI API. An app using the OpenAI SDK gets an `AuthenticationError` or a `PermissionDeniedError`, just as it would from OpenAI.

## What this doesn't do (yet)

- **Rotation.** To replace a key: create a new one, move the app to it, then revoke the old one. gatey has no automatic expiry.
- **Who manages keys?** Anyone who can run `gatey keys` on the gateway's machine. A production gateway puts key management behind its own admin authentication. Chapter 12 looks at the gateway itself as a security risk.

## Self-check

1. Why does gatey store a SHA-256 hash of each key rather than the key itself?
2. Why is a fast hash fine for gatey keys but wrong for user passwords?
3. Request 4 got a 403, not a 401. What's the difference?
4. Ten apps share one provider key, and one of them leaks it. What does fixing that cost, with and without a gateway?
5. Why doesn't the 401 message repeat the key it was sent?

<details><summary>Answers</summary>

1. A copy of the database then holds fingerprints, which can't be turned back into working keys.
2. A gatey key is 32 random bytes, so there's nothing to guess. Passwords are guessable, so a slow hash is needed to make each guess expensive.
3. 401: the key is missing or unknown. 403: the key is valid, but not allowed this model.
4. Without a gateway: rotate the provider key and update all ten apps at once. With one: revoke that app's virtual key; the other nine never notice.
5. Error messages end up in logs; repeating keys would turn the log into a list of them.

</details>

## Key terms

- **Virtual key**: a per-app key that only works against the gateway.
- **Allow-list**: the aliases a key may use.
- **Hash**: the one-way fingerprint stored in place of the key.
- **401 vs 403**: unknown caller vs known caller who isn't allowed.

## Sources

- Truffle Security, "Research finds 12,000 'Live' API Keys and Passwords in DeepSeek's Training Data", 27 February 2025: <https://trufflesecurity.com/blog/research-finds-12-000-live-api-keys-and-passwords-in-deepseek-s-training-data>
