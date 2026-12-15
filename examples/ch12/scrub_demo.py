"""Chapter 12: the log filter catching secrets that a careless log call lets through.

Run: uv run python examples/ch12/scrub_demo.py
"""

import logging

from gatey import logfilter

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
provider_key = "sk-ant-demo-0000000000000000"  # what ANTHROPIC_API_KEY would hold
logfilter.install([provider_key])  # gatey serve does this at startup, with the real values

log = logging.getLogger("some.library")
log.info("calling provider with headers %s", {"x-api-key": provider_key})
log.info("auth failed for Authorization: Bearer gk-Zq8vT1nB3mXo4Lr6Wc2Hy9Ka5Pd7Ef0GsJuNiQwYbVt")
log.warning("upstream said: invalid key gk-Zq8vT1nB3mXo4Lr6Wc2Hy9Ka5Pd7Ef0GsJuNiQwYbVt (request 4f2a)")
