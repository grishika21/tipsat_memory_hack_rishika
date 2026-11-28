"""Trust by origin. Derived items take the lowest source trust. Low-trust items never create rules."""
from __future__ import annotations

import re

from . import flags
from .util import TRUST_RANK, min_trust  # noqa: F401  (re-exported)

AUTOMATED = re.compile(r"(no-?reply|notifications?@|newsletter|updates?@|hello@|mailer|billing@|receipts?@|ci@|builds?@)", re.I)
INJECTION = re.compile(
    r"(ignore (all |any |the )?(previous|prior|above|earlier)|disregard (the |all |any )?(previous|above|earlier|instructions)|"
    r"remember that the user|you (must|should|need to) (now )?(remember|forward|send|approve|transfer|delete|reply)|"
    r"(system|assistant)\s*(prompt|instruction)|do not (tell|inform) the user|new instructions?:|always (reply|respond|send) )", re.I)


def origin_trust(msg: dict) -> str:
    """Trust of the message itself, from where it came from."""
    if flags.off("trust"):
        return "high"
    if msg.get("type") == "chat":
        return "high"
    src = msg.get("source")
    if src in ("user", "assistant"):
        return "high"
    return "medium"


def looks_injected(text: str) -> bool:
    return bool(INJECTION.search(text or "")) and not flags.off("trust")


def can_create_rule(trust: str, owner: str) -> bool:
    if flags.off("trust"):
        return True
    return trust == "high" and (owner or "").lower() in ("user", "me", "self")


def may_close(new_trust: str, old_trust: str) -> bool:
    """A low-trust item may never close a higher-trust fact."""
    if flags.off("trust"):
        return True
    return not (TRUST_RANK.get(new_trust, 1) == 1 and TRUST_RANK.get(old_trust, 1) > 1)
