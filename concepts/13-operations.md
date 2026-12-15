# 13 · Running it for real: reloads, readiness, more than one copy

**[← Course plan](../COURSE_PLAN.md)** · **Previous: [12 The gateway as a risk](12-gateway-risk.md)** · **Next: [14 Capstone: gatey vs LiteLLM](14-litellm.md)**

---

## Words you'll meet

| Term | Plain meaning | Where it shows up in gatey |
| --- | --- | --- |
| **Reload** | Reading the configuration again without restarting the process. | `POST /admin/reload`, `kill -HUP` |
| **SIGHUP** | A Unix signal that, by long convention, asks a server to re-read its configuration. | `kill -HUP <pid>` |
| **Atomic swap** | Replacing something in one step, so nothing ever sees it half-replaced. | `app.state.runtime = runtime` |
| **In-flight request** | A request that has started but not finished. | finishes on the config it started with |
| **Liveness** | "Is the process running and answering at all?" If not, restart it. | `GET /healthz` |
| **Readiness** | "Should traffic be sent here right now?" If not, stop sending, but don't restart. | `GET /readyz` |
| **Instance** | One running copy of gatey. Several can share the work. | ports 4100 and 4101 |
| **Shared state** | Data every instance must agree on, such as rate-limit buckets and spend. | `var/gatey.db` |
| **Wheel** | Python's standard package file, installable with `pip`. | `dist/gatey-0.1.0-py3-none-any.whl` |

## 1. The idea in one sentence

**Running a gateway for real means changing its configuration without dropping requests or accepting a bad file, telling the load balancer honestly whether it can take traffic, and running more than one copy without letting each copy keep its own idea of limits and spend.**

## 2. An analogy: changing the timetable at a busy station

A station changes its train timetable.

- **Validate before you swap:** someone checks the new timetable for impossible connections before it goes on the boards, not after the first train is sent to a platform that doesn't exist.
- **Atomic swap:** the boards change all at once. Nobody sees half old, half new.
- **In-flight:** trains already travelling finish their journeys on the old timetable.
- **Readiness:** when a platform is closed, the departure board stops sending passengers there. The station isn't broken; that platform just shouldn't get traffic.
- **More than one copy:** two ticket offices selling seats on the same train must share one seat map, or they'll sell the same seat twice.

**Where the analogy breaks:** a station can't undo a timetable change that's gone wrong. gatey can, in a sense: a bad file never gets swapped in, so the old configuration simply carries on.

## 3. The generic architecture

```mermaid
flowchart TD
    F[ops/gatey.yaml edited] --> T{reload:<br/>POST /admin/reload<br/>or SIGHUP}
    T --> V[parse YAML, validate schema,<br/>check fallback cycles,<br/>build provider adapters]
    V -->|any error| KEEP[keep the running config<br/>log a warning, report the error]
    V -->|all ok| NEW[build a new Runtime:<br/>config, adapters, dispatcher,<br/>limiter, cache; carry circuit state over]
    NEW --> SWAP[one assignment:<br/>app.state.runtime = new]
    R1[request already running] -.keeps.-> OLD[the Runtime it started with]
    R2[request arriving after] -.reads.-> SWAP
    LB[load balancer] -->|GET /readyz| RZ{config loaded,<br/>state file takes writes?}
    RZ -->|yes| OK200[200: send traffic]
    RZ -->|no| N503[503: send it elsewhere]
```

*In words: a reload reads the file and checks all of it (the YAML, the schema, cross-checks such as fallback cycles, and building the provider adapters) before changing anything. If any step fails, the running configuration stays and the error is reported. If all succeed, gatey builds a complete new "runtime" and swaps it in with one assignment. Requests already running keep the runtime they started with; new ones get the new one. Separately, a load balancer asks `/readyz` whether to send traffic, and gets 503 when the state file can't take writes.*

## 4. Real example: a bad configuration file, propagated everywhere

On 18 November 2025, Cloudflare had what it called its "worst outage since 2019". Its write-up explains the cause: a change to a database's permissions "caused the database to output multiple entries into a "feature file" used by our Bot Management system. That feature file, in turn, doubled in size. The larger-than-expected feature file was then propagated to all the machines that make up our network." The software reading it "had a limit on the size of the feature file that was below its doubled size. That caused the software to fail."

It was made harder to diagnose by flapping: the file was regenerated every five minutes, and "every five minutes there was a chance of either a good or a bad set of configuration files being generated and rapidly propagated across the network." The fix was to "stop the propagation of the larger-than-expected feature file and replace it with an earlier version of the file." The first item in their list of follow-ups: "Hardening ingestion of Cloudflare-generated configuration files in the same way we would for user-generated input".

The lesson for a gateway is direct. Configuration is input, even when your own team wrote it, and the moment it's loaded is the moment to check it. A file that fails the check should never replace one that works.

Source: [Cloudflare, "Cloudflare outage on November 18, 2025"](https://blog.cloudflare.com/18-november-2025-outage/)

## 5. Tutorial: reload, readiness, two copies, a package

### One Runtime per request

Everything a configuration change can replace lives in one object:

```python title="gatey/app.py"
@dataclass(frozen=True)
class Runtime:
    """Everything a config change replaces. Each request reads one Runtime at its start and keeps it,
    so a reload never changes the rules halfway through a request."""

    config: Config
    providers: dict[str, Provider]
    dispatcher: Dispatcher
    limiter: RateLimiter | None
    semantic_cache: SemanticCache | None
```

At the start of every chat request, the handler reads `app.state.runtime` once into a local variable and uses only that for the rest of the request. A reload replaces `app.state.runtime`; it never modifies the old one (it's frozen), so a request that started before the reload finishes, consistently, on the old configuration. The test `test_inflight_request_finishes_on_old_config` starts a slow request, reloads to point the alias somewhere else, and checks that the slow request was answered by the *old* deployment while the next one goes to the new.

### Validate everything, then swap

```python title="gatey/app.py"
    def reload() -> ReloadResult:
        """Read the config file again; swap it in only if all of it is valid. On any error nothing changes."""
        old = app.state.runtime
        if config_path is None:
            return ReloadResult(False, "this gateway was not started from a config file", [])
        try:
            new_config = load_config(config_path)  # schema, then cross-checks such as fallback cycles
            check_store_needs(new_config, store)
            new_providers = build_providers(new_config)
            runtime = build_runtime(new_config, new_providers, old=old)
        except Exception as e:  # noqa: BLE001 — every failure means "keep the old config"
            ops_log.warning("reload refused, keeping the running config: %s", e)
            return ReloadResult(False, str(e), [])
        if telemetry is not None:
            runtime.dispatcher.on_attempt = telemetry.on_attempt
            telemetry.config, telemetry.obs, telemetry.breakers = new_config, new_config.observability, runtime.dispatcher.breakers
        names = set(old.config.models) | set(new_config.models)
        changed = sorted(a for a in names if old.config.models.get(a) != new_config.models.get(a))
        app.state.runtime = runtime  # one assignment: requests already running keep the Runtime they started with
        ops_log.info("config reloaded from %s; changed aliases: %s", config_path, ", ".join(changed) or "none")
        return ReloadResult(True, None, changed)
```

Points worth noticing:

- **Everything that can fail runs before the swap:** YAML parsing, the schema, fallback-cycle detection (chapter 05), the state-store requirements, building the provider adapters. Only then does one line change what requests see.
- **Circuit state survives** for deployments that are still in the new file (inside `build_runtime`). A reload shouldn't make gatey forget that a deployment was failing a moment ago.
- **What a reload can't change:** the state file, the admin token, the size cap, and whether observability is on at all are set when the process starts. Changing those needs a restart. Everything about models, routing, limits, budgets, caches and guardrails can be reloaded.

`gatey serve` connects the Unix signal to the same function:

```python title="gatey/cli.py"
    app = create_app(config, build_providers(config), store=store, admin_token=admin_token, config_path=args.config)
    if hasattr(signal, "SIGHUP"):  # `kill -HUP <pid>` re-reads the config file, the same as POST /admin/reload
        signal.signal(signal.SIGHUP, lambda *_: app.state.reload())
```

### Run it: a good reload, then two bad ones

On a copy of `ops/gatey.yaml` at `var/ch13.yaml`, with gatey running from it:

```text
$ GET /v1/models
gatey-broken gatey-claude gatey-cut gatey-echo gatey-fast gatey-primary-broken gatey-slow gatey-small gatey-small-cached gatey-small-guarded gatey-small-semantic
$ (add alias gatey-tiny) POST /admin/reload
{"ok":true,"error":null,"changed_aliases":["gatey-tiny"]} 200
$ GET /v1/models
gatey-broken gatey-claude gatey-cut gatey-echo gatey-fast gatey-primary-broken gatey-slow gatey-small gatey-small-cached gatey-small-guarded gatey-small-semantic gatey-tiny
$ (add two aliases that fall back to each other) POST /admin/reload
{"ok":false,"error":"fallback cycle: loop-a -> loop-b -> loop-a","changed_aliases":[]} 400
$ GET /v1/models
gatey-broken gatey-claude gatey-cut gatey-echo gatey-fast gatey-primary-broken gatey-slow gatey-small gatey-small-cached gatey-small-guarded gatey-small-semantic gatey-tiny
$ (break the YAML itself) kill -HUP
$ GET /v1/models
gatey-broken gatey-claude gatey-cut gatey-echo gatey-fast gatey-primary-broken gatey-slow gatey-small gatey-small-cached gatey-small-guarded gatey-small-semantic gatey-tiny
```

The first reload adds `gatey-tiny`, and the response names exactly what changed. The second file is valid YAML with a valid schema, but two aliases fall back to each other forever; the cross-check refuses it and `gatey-tiny` is still served. The third isn't even valid YAML, sent by signal this time; nothing changes. The server log tells the same story:

```text
2026-12-15 09:12:33,189 INFO gatey.ops: config reloaded from var/ch13.yaml; changed aliases: gatey-tiny
2026-12-15 09:12:33,343 WARNING gatey.ops: reload refused, keeping the running config: fallback cycle: loop-a -> loop-b -> loop-a
2026-12-15 09:12:33,508 WARNING gatey.ops: reload refused, keeping the running config: while parsing a flow sequence
```

### Liveness and readiness are different questions

`/healthz` answers "is the process alive?" and checks nothing else. If it fails, the right action is to restart the process. `/readyz` answers "should traffic come here?":

```python title="gatey/app.py"
    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        """Readiness: should a load balancer send traffic here? Config loaded, and the state store takes writes."""
        checks = {"config": "ok" if app.state.runtime.config is not None else "failed: no config"}
        if store is not None:
            # A probe must answer quickly: wait at most 0.5 s for the write lock, not the usual 5 s.
            normal_wait = 5000
            try:
                (normal_wait,) = store.execute("PRAGMA busy_timeout").fetchone()
                store.execute("PRAGMA busy_timeout = 500")
                store.execute("BEGIN IMMEDIATE")  # takes the write lock, so a locked or read-only file fails here
                store.execute("ROLLBACK")
                checks["state_store"] = "ok"
            except sqlite3.OperationalError as e:
                checks["state_store"] = "failed: locked" if "locked" in str(e) else f"failed: {e}"
            except Exception as e:  # noqa: BLE001
                checks["state_store"] = f"failed: {type(e).__name__}"
            finally:
                try:
                    store.execute(f"PRAGMA busy_timeout = {int(normal_wait)}")
                except Exception:  # noqa: BLE001 — a closed connection has nothing to restore
                    pass
        ready = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ready" if ready else "not ready", "checks": checks}, status_code=200 if ready else 503)
```

It tries to take the state file's write lock and gives it straight back. That's the same lock every request that records spend or settles a rate limit needs, so if it can't be taken, those requests would stall or fail. It waits at most 0.5 s: a readiness probe usually gives up after a second or so, and an earlier version of this check waited the store's normal 5 s, blocking the whole server while it did.

To see it fail, another process takes the write lock on the state file and holds it:

```text
$ GET /readyz
{"status":"ready","checks":{"config":"ok","state_store":"ok"}} 200
$ (another process holds the state file's write lock) GET /readyz
{"status":"not ready","checks":{"config":"ok","state_store":"failed: locked"}} 503  (0.547137s)
$ GET /healthz
{"status":"ok"} 200
```

Ready, then not ready within 0.55 s, while `/healthz` still says the process is fine. That's the point of having two: a load balancer should stop sending traffic here, but restarting the process wouldn't help, because the problem is the lock, not gatey.

### Two copies, one set of books

Running two copies of gatey is the usual answer to "gatey is a single point of failure" (chapter 12). But each copy enforcing its own rate limit would double every key's limit. gatey keeps buckets, spend and the cache in the state file, and every read-modify-write happens inside a `BEGIN IMMEDIATE` transaction (chapter 07), so two processes sharing one file share one set of books.

`examples/ch13/two_instances.py` starts two real `gatey serve` processes on ports 4100 and 4101 with one state file, and sends 10 requests alternating between them:

```text
rate-limit: key --rpm 4, 10 requests alternating between ports 4100 and 4101
  port 4100: 2 x 200, 3 x 429
  port 4101: 2 x 200, 3 x 429
  total 200s: 4

budget: key --budget 0.02, 10 requests alternating between ports 4100 and 4101
  port 4100: 2 x 200, 3 x 429
  port 4101: 1 x 200, 4 x 429
  total 200s: 3
```

- **Rate limit:** the key allows 4 requests a minute, and exactly 4 succeeded in total, two through each port. If each process had its own bucket, it would have been 8.
- **Budget:** each call costs (2 + 5 tokens) × $1,000 per million = $0.007 (the example uses deliberately large prices). The budget is checked before each call: after 2 calls spend is $0.014, under $0.02, so a 3rd goes through; after 3 it's $0.021, so every later call is refused, whichever port it reaches.

### When one file stops being enough

This works because both processes are on **one machine** and can open the same file. SQLite's documentation explains why that matters: "SQLite relies on exclusive locks for write operations, and those have been known to operate incorrectly for some network filesystems. This has led to database corruption." So the limit is clear: two processes on one host, yes; two hosts sharing a file over the network, no.

Past that point, the shared state moves to a server both hosts can reach. Most production gateways use **Redis** for the fast-changing counters (rate-limit buckets, where an atomic increment with an expiry does the job of gatey's transaction) and **Postgres** for the records that must last (keys, spend, audit). gatey's design would carry over: the same three tables, the same "read, decide and write in one transaction" rule. Only the store changes. This course doesn't run them; the point is to know where the line is.

### A package

`pyproject.toml` already declares the `gatey` command, so `uv build` produces a wheel that installs anywhere Python 3.12 runs:

```text
Building wheel from source distribution...
Successfully built dist/gatey-0.1.0.tar.gz
Successfully built dist/gatey-0.1.0-py3-none-any.whl
```

Installed into a fresh virtual environment, it runs:

```text
usage: gatey serve [-h] [--config CONFIG] [--port PORT] [--host HOST]

options:
  -h, --help       show this help message and exit
  --config CONFIG
  --port PORT
  --host HOST      use 0.0.0.0 only behind something that terminates TLS
```

## Self-check

1. Why does a reload build the whole new Runtime before assigning it, rather than updating the running config piece by piece?
2. A request is halfway through when a reload changes its alias's deployment. Which deployment answers it, and why?
3. `/readyz` fails but `/healthz` passes. What should a load balancer do, and what should it not do?
4. With the example's prices and a budget of $0.05, how many calls would succeed across the two instances?
5. Why can't you run two gatey hosts on two machines sharing `var/gatey.db` over a network share?

<details><summary>Answers</summary>

1. So that nothing ever sees a half-changed configuration, and so that if any part of the new file is bad, nothing has changed at all. Updating piece by piece could fail halfway and leave a mixture of old and new.
2. The old one. The request read the Runtime once at its start and uses only that; the reload replaced `app.state.runtime` but didn't modify the old Runtime.
3. Stop sending new traffic to that instance until `/readyz` passes again. It should not restart the process: the process is alive, and the problem (here, the state file) isn't one a restart would fix.
4. Calls go through while spend is under $0.05. After 7 calls spend is 7 × $0.007 = $0.049 (under), so the 8th goes through; after 8 it's $0.056. **8 calls.**
5. SQLite's locking depends on the file system, and network file systems don't provide the locking guarantees it needs, so two hosts could both believe they hold the lock. Across hosts, the shared state belongs in a server such as Redis or Postgres.

</details>

## Key terms

- **Validate, then swap atomically**; a bad file never replaces a good one.
- **In-flight requests** keep the configuration they started with.
- **Liveness** (`/healthz`): restart if it fails. **Readiness** (`/readyz`): stop sending traffic if it fails.
- **Shared state**: one SQLite file for processes on one host; Redis or Postgres across hosts.

## Sources

- Cloudflare, "Cloudflare outage on November 18, 2025": <https://blog.cloudflare.com/18-november-2025-outage/>
- SQLite, "SQLite Over a Network, Caveats and Considerations": <https://sqlite.org/useovernet.html>
