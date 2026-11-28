"""The forget list: checked on every answer, every outgoing tool call and every new write."""
from __future__ import annotations

import re

from .util import norm


def term_re(term: str):
    ws = term.split()
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-_]+".join(re.escape(w) for w in ws) + r"(?![A-Za-z0-9])", re.I)


def terms(conn) -> list[str]:
    return [r["norm"] for r in conn.execute("SELECT DISTINCT norm FROM forget_log WHERE norm<>''").fetchall()]


def hits(conn, text: str, allow_in: str = "") -> list[str]:
    """Forgotten terms present in `text`, ignoring terms the asker already used (allow_in)."""
    out = []
    for t in terms(conn):
        rx = term_re(t)
        if rx.search(text or "") and not rx.search(allow_in or ""):
            out.append(t)
    return out


def touches(conn, text: str) -> list[str]:
    return hits(conn, text, "")


def redact(conn, text: str, repl: str = "[removed]") -> str:
    out = text or ""
    for t in terms(conn):
        out = term_re(t).sub(repl, out)
    return out


def check_outgoing(conn, text: str) -> list[str]:
    """For tool calls (used by the act agent later): forgotten terms that must not leave the system."""
    return touches(conn, text)


# ------------------------------------------------------------------ secrets the user never wants kept
# Credentials and bank/card/ID numbers. Matched in code so they never land in facts or indexed text, and so a delete
# removes the items that carry them. The user's forget request names everything else.
_VALUE = r"[\s:=\-]*(?:is|are|was)?[\s:=\-]*"
SECRET_VALUE_RES = [
    re.compile(r"(?i)\b(?:account|a/c|acct|iban)\s*(?:number|no\.?|num|#)?" + _VALUE + r"[A-Z]{0,2}\d[\d \-]{5,}\d"),
    re.compile(r"(?i)\b(?:otp|one[- ]time (?:password|code)|cvv|cvc|pin)\b" + _VALUE + r"\d[\d\-]{2,}"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|passphrase|passcode)\b" + _VALUE + r"\S{4,}"),
    re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)"),                                    # card number
    re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b"),                                           # IFSC
    re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),                                             # PAN
    re.compile(r"(?<!\d)\d{4}\s\d{4}\s\d{4}(?!\d)"),                                    # Aadhaar
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),                                              # SSN
]
SECRET_TOPIC_RE = re.compile(r"(?i)\b(bank (account|details)|account number|card number|credit card|debit card|cvv|ifsc|routing number|iban|"
                             r"password|passcode|passphrase|otp|one[- ]time (password|code)|net ?banking|upi pin|atm pin|aadhaar|social security|seed phrase)\b")


def has_secret_value(text: str) -> bool:
    return any(rx.search(text or "") for rx in SECRET_VALUE_RES)


def has_secret(text: str) -> bool:
    t = text or ""
    return bool(SECRET_TOPIC_RE.search(t) or any(rx.search(t) for rx in SECRET_VALUE_RES))


def scrub_secrets(text: str, repl: str = "[removed]") -> str:
    """Replace the secret VALUES (numbers, passwords) in free text; the topic words stay."""
    out = text or ""
    for rx in SECRET_VALUE_RES:
        out = rx.sub(repl, out)
    return out
