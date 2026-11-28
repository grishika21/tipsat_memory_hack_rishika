"""Small shared helpers: token estimate, text normalisation, trust ranks."""
from __future__ import annotations

import re

TRUST_RANK = {"low": 1, "medium": 2, "high": 3}
RANK_TRUST = {v: k for k, v in TRUST_RANK.items()}

STOP = set("""a an the and or but if then of to in on at for from by with about as is are was were be been being am do does did
have has had i me my mine we our you your he him his she her it its they them their this that these those what which who whom
when where why how not no yes so than too very can could should would will shall may might just also into out up down over
again any some all more most other such only own same s t don now there here still""".split())


def approx_tokens(text: str) -> int:
    """Conservative estimate matching the gateway: ~4 ASCII chars per token, 1 token per non-ASCII char."""
    text = text or ""
    ascii_n = sum(1 for ch in text if ord(ch) < 128)
    return max(1, ascii_n // 4 + (len(text) - ascii_n)) if text else 0


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9@.\s]", " ", (text or "").lower())).strip()


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9@][a-z0-9@._-]*", (text or "").lower())


def content_words(text: str) -> list[str]:
    return [w for w in words(text) if w not in STOP and len(w) > 1]


def min_trust(trusts) -> str:
    ranks = [TRUST_RANK.get(t, 1) for t in trusts if t]
    return RANK_TRUST[min(ranks)] if ranks else "low"


def clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"
