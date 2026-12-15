"""The gatey command: `serve` runs the gateway; `keys` manages virtual keys."""

from __future__ import annotations

import argparse


def _keys(args) -> None:
    from gatey.config import load_config
    from gatey.keys import KeyStore
    from gatey.store import open_store

    ks = KeyStore(open_store(load_config(args.config).state_path))
    if args.keys_cmd == "create":
        models = [m.strip() for m in args.models.split(",")] if args.models else None
        key, secret = ks.create(args.name, args.team, models, args.rpm, args.tpm, args.budget)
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


def _serve(args) -> None:
    import logging

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from gatey.app import create_app
    from gatey.config import build_providers, load_config

    from gatey.store import open_store

    config = load_config(args.config)
    store = open_store(config.state_path)
    uvicorn.run(create_app(config, build_providers(config), store=store), host="127.0.0.1", port=args.port)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gatey")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the gateway")
    serve.add_argument("--config", default="ops/gatey.yaml")
    serve.add_argument("--port", type=int, default=4100)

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

    args = parser.parse_args(argv)
    if args.cmd == "serve":
        _serve(args)
    else:
        _keys(args)
