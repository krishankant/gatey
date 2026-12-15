"""A logging filter that blanks out secrets before any log line is written."""

from __future__ import annotations

import logging
import re

_VIRTUAL_KEY = re.compile(r"gk-[A-Za-z0-9_-]{20,}")
_BEARER = re.compile(r"(Bearer\s+)\S+", re.I)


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


def install(literals: list[str]) -> SecretScrubber:
    """Attach a scrubber to every handler on the root logger, so it sees every module's records."""
    scrubber = SecretScrubber(literals)
    for handler in logging.getLogger().handlers:
        handler.addFilter(scrubber)
    return scrubber
