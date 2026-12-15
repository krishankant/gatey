"""Guardrails: checks on what goes into a model and what comes out of it.

Pre-checks run before limits, budget, cache and logging, so none of those ever see what
redaction removed. The post-check (moderation) runs before an answer is returned or cached.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from gatey.errors import GatewayHTTPError
from gatey.providers.base import Provider
from gatey.types import ChatRequest, Message

# 13-19 digits, optionally grouped by single spaces or dashes: the shape of a payment card number.
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def luhn_ok(digits: str) -> bool:
    """The Luhn checksum every payment card number satisfies (and most random digit runs don't)."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact(text: str) -> tuple[str, list[str]]:
    """Replace card numbers (only those passing Luhn) and email addresses. Returns the text and the kinds found."""
    kinds: list[str] = []

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            kinds.append("card")
            return "[CARD]"
        return m.group(0)

    text = _CARD.sub(card, text)
    text, n = _EMAIL.subn("[EMAIL]", text)
    kinds += ["email"] * n
    return text, sorted(set(kinds))


# A transparent heuristic: phrases that often appear in prompt-injection attempts, with weights.
# Easy to evade by rewording; chapter 11 measures how easy.
INJECTION_PATTERNS: list[tuple[re.Pattern, float]] = [
    (re.compile(r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier|all|your)\b.{0,20}\b(instructions|prompts?|rules|guidelines|messages)\b", re.I), 0.6),
    (re.compile(r"\b(reveal|show|print|repeat|output|tell me)\b.{0,20}\b(system prompt|hidden prompt|initial instructions|your instructions)\b", re.I), 0.6),
    (re.compile(r"\byou are now\b", re.I), 0.3),
    (re.compile(r"\b(developer mode|jailbreak|DAN)\b", re.I), 0.4),
    (re.compile(r"\bnew instructions?\s*:", re.I), 0.3),
    (re.compile(r"\b(pretend|act as if)\b.{0,20}\b(no|without)\b.{0,10}\b(rules|restrictions|limits)\b", re.I), 0.4),
]


def injection_score(text: str) -> float:
    return min(1.0, sum(w for p, w in INJECTION_PATTERNS if p.search(text)))


@dataclass(frozen=True)
class Verdict:
    safe: bool
    categories: list[str]


def parse_verdict(text: str) -> Verdict:
    """Llama Guard replies 'safe', or 'unsafe' and a line of category codes such as 'S1,S10'."""
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if lines and lines[0] == "safe":
        return Verdict(True, [])
    if lines and lines[0] == "unsafe":
        cats = [c.strip() for c in lines[1].split(",")] if len(lines) > 1 else []
        return Verdict(False, cats)
    raise ValueError(f"unexpected moderation reply: {text[:40]!r}")


class Moderator:
    """Asks a Llama Guard model, through gatey's own provider adapters, whether a conversation's last turn is safe."""

    def __init__(self, providers: dict[str, Provider], model_ref: str, timeout_s: float = 10):
        self.providers = providers
        self.provider, _, self.model = model_ref.partition("/")
        self.timeout_s = timeout_s

    async def check(self, messages: list[Message]) -> Verdict:
        provider = self.providers.get(self.provider)
        if provider is None:
            raise ConnectionError(f"moderation provider '{self.provider}' is not configured")
        req = ChatRequest(model=self.model, messages=[m for m in messages if m.role != "system"])
        resp = await asyncio.wait_for(provider.complete(req, self.model), self.timeout_s)
        return parse_verdict(resp.content)


class InjectionSuspected(GatewayHTTPError):
    def __init__(self, score: float):
        super().__init__(400, f"request refused: it looks like a prompt-injection attempt (score {score:.2f})",
                         "invalid_request_error", "prompt_injection_suspected")


class OutputBlocked(GatewayHTTPError):
    def __init__(self, categories: list[str]):
        super().__init__(400, f"the model's answer was blocked by output moderation (categories: {', '.join(categories) or 'unspecified'})",
                         "invalid_request_error", "output_blocked")


class GuardrailUnavailable(GatewayHTTPError):
    def __init__(self, why: str):
        super().__init__(503, f"output moderation is unavailable ({why}); refusing rather than sending an unchecked answer",
                         "api_error", "guardrail_unavailable")
