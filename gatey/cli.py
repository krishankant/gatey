"""The gatey command: `serve` runs the gateway; `keys` manages virtual keys."""

from __future__ import annotations

import argparse
import os
import signal
import sys


def _keys(args) -> None:
    from gatey.config import load_config
    from gatey.keys import KeyStore
    from gatey.store import open_store

    ks = KeyStore(open_store(load_config(args.config).state_path))
    if args.keys_cmd == "create":
        models = [m.strip() for m in args.models.split(",")] if args.models else None
        try:
            key, secret = ks.create(args.name, args.team, models, args.rpm, args.tpm, args.budget)
        except ValueError as e:
            print(f"gatey keys create: {e}", file=sys.stderr)
            raise SystemExit(2) from None
        print(f"created {key.id}  name={key.name}  team={key.team}")
        print(f"secret: {secret}")
        print("This secret is shown once. Store it now; gatey keeps only its hash.")
    elif args.keys_cmd == "list":
        print(f"{'id':12}  {'name':16} {'team':12} {'models':28} {'rpm':>5} {'tpm':>7} {'budget/day':>10}  status")
        for key, revoked in ks.list():
            models = ",".join(key.models) if key.models else "*"
            budget = f"{key.daily_budget_usd:.2f}" if key.daily_budget_usd is not None else "-"
            print(
                f"{key.id:12}  {key.name:16} {key.team:12} {models:28} {key.rpm or '-':>5} {key.tpm or '-':>7} "
                f"{budget:>10}  {'revoked' if revoked else 'active'}"
            )
    elif args.keys_cmd == "revoke":
        print(f"revoked {args.key_id}" if ks.revoke(args.key_id) else f"no active key {args.key_id}")


def _spend(args) -> None:
    from datetime import datetime, timezone

    from gatey.config import load_config
    from gatey.spend import Ledger
    from gatey.store import open_store

    day = args.day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = Ledger(open_store(load_config(args.config).state_path)).report(args.by, day)
    print(f"spend on {day} (UTC), by {args.by}")
    print(f"{args.by:24} {'prompt tok':>11} {'compl. tok':>11} {'cost USD':>12}")
    for group, p, c, cost in rows:
        print(f"{group:24} {p:>11} {c:>11} {cost:>12.6f}")
    print(f"{'total':24} {sum(r[1] for r in rows):>11} {sum(r[2] for r in rows):>11} {sum(r[3] for r in rows):>12.6f}")


def _serve(args) -> None:
    import logging

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from gatey.app import create_app
    from gatey.config import build_providers, load_config

    from gatey.store import open_store

    from gatey import logfilter

    config = load_config(args.config)
    admin_token = os.environ.get("GATEY_ADMIN_TOKEN") or None
    provider_secrets = [os.environ.get(p.key_env, "") for p in config.providers.values() if p.key_env]
    logfilter.install([*provider_secrets, admin_token or ""])  # before anything can log a secret
    store = open_store(config.state_path)
    app = create_app(config, build_providers(config), store=store, admin_token=admin_token, config_path=args.config)
    if hasattr(signal, "SIGHUP"):  # `kill -HUP <pid>` re-reads the config file, the same as POST /admin/reload
        signal.signal(signal.SIGHUP, lambda *_: app.state.reload())
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gatey")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the gateway")
    serve.add_argument("--config", default="ops/gatey.yaml")
    serve.add_argument("--port", type=int, default=4100)
    serve.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 only behind something that terminates TLS")

    keys = sub.add_parser("keys", help="manage virtual keys")
    keys_sub = keys.add_subparsers(dest="keys_cmd", required=True)
    create = keys_sub.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--team", required=True)
    create.add_argument("--models", help="comma-separated aliases; default: all")
    create.add_argument("--rpm", type=int)
    create.add_argument("--tpm", type=int)
    create.add_argument("--budget", type=float, help="USD per UTC day")
    keys_sub.add_parser("list")
    revoke = keys_sub.add_parser("revoke")
    revoke.add_argument("key_id")
    for p in (create, keys_sub.choices["list"], revoke):
        p.add_argument("--config", default="ops/gatey.yaml")

    spend = sub.add_parser("spend", help="report spend for one UTC day")
    spend.add_argument("--by", choices=["key", "team", "alias", "deployment"], default="team")
    spend.add_argument("--day", help="YYYY-MM-DD (default: today, UTC)")
    spend.add_argument("--config", default="ops/gatey.yaml")

    args = parser.parse_args(argv)
    {"serve": _serve, "keys": _keys, "spend": _spend}[args.cmd](args)


if __name__ == "__main__":
    main()
