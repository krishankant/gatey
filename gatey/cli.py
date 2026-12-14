"""`gatey serve`: run the gateway."""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gatey")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the gateway")
    serve.add_argument("--config", default="ops/gatey.yaml")
    serve.add_argument("--port", type=int, default=4100)
    args = parser.parse_args(argv)

    import logging

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from gatey.app import create_app
    from gatey.config import build_providers, load_config

    config = load_config(args.config)
    uvicorn.run(create_app(config, build_providers(config)), host="127.0.0.1", port=args.port)
