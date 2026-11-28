"""Semantic facts, rules and supersession. A new value closes the old one (valid_to) and keeps history."""
from __future__ import annotations

import json
import re
from datetime import timedelta

from . import dates as D
from . import trust as T
from .util import clip, content_words, norm

KINDS = {"fact", "preference", "plan", "to_do", "hypothetical", "completed", "routine"}


def fact_text(f) -> str:
    return f"{f['owner']} | {f['subject']} | {f['attribute']}: {f['value']}"


def add_fact(core, *, subject: str, attribute: str, value: str, owner: str, kind: str, quote: str, src_msg: str,
             trust: str, ts: str, valid_from: str | None = None, event_date: str | None = None,
             event_date_end: str | None = None, confidence: float = 0.8, importance: int = 3, qualifier: str | None = None,
             routine_of: int | None = None, confidential: bool = False, conf_terms: list | None = None, source_label: str | None = None) -> int:
    c = core.conn
    cur = c.execute(
        "INSERT INTO facts(subject,attribute,value,owner,kind,status,quote,qualifier,valid_from,valid_to,event_date,event_date_end,"
        "confidence,importance,trust,src_msg,created_ts,routine_of,confidential,conf_terms,source_label) VALUES(?,?,?,?,?,'current',?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?)",
        (subject, attribute, value, owner, kind, clip(quote, 300), qualifier, valid_from or ts[:10], event_date,
         event_date_end or event_date, confidence, importance, trust, src_msg, ts, routine_of, int(bool(confidential)),
         json.dumps(conf_terms or [], ensure_ascii=False), source_label))
    fid = cur.lastrowid
    c.execute("INSERT INTO facts_fts(rowid,subject,attribute,value,quote) VALUES(?,?,?,?,?)", (fid, subject, attribute, value, quote))
    row = c.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
    core.fact_idx.add(fid, core.embedder.encode([fact_text(row) + ". " + (quote or "")])[0])
    core.link("facts", fid, src_msg)
    return fid


def get(core, fid: int):
    return core.conn.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()


def close_fact(core, fid: int, *, valid_to: str, reason: str, by: int | None = None) -> bool:
    row = get(core, fid)
    if not row or row["status"] != "current":
        return False
    core.conn.execute("UPDATE facts SET status='closed', valid_to=?, close_reason=?, superseded_by=? WHERE id=?",
                      (valid_to, reason, by, fid))
    return True


def closing_date(new_valid_from: str | None, msg_date: str) -> str:
    """The old value stops the day before a later-dated new value starts, else on the message date."""
    nv = D.to_date(new_valid_from)
    md = D.to_date(msg_date)
    if nv and md and nv > md:
        return D.iso(nv - timedelta(days=1))
    return msg_date


def find_conflict(core, *, owner: str, subject: str, attribute: str, kind: str, exclude: int | None = None):
    """Code-side supersession when the model did not name the fact: same owner + subject + attribute."""
    if not attribute:
        return None
    rows = core.conn.execute(
        "SELECT * FROM facts WHERE status='current' AND kind=? AND lower(owner)=lower(?) AND lower(attribute)=lower(?)",
        (kind, owner, attribute)).fetchall()
    for r in rows:
        if r["id"] != exclude and (not subject or norm(r["subject"]) == norm(subject) or kind in ("preference", "routine")):
            return r
    return None


def same_value(row, value: str) -> bool:
    return norm(row["value"]) == norm(value)


def current(core, kinds=None, limit: int = 200):
    q = "SELECT * FROM facts WHERE status='current'"
    args: list = []
    if kinds:
        q += " AND kind IN (%s)" % ",".join("?" * len(kinds))
        args += list(kinds)
    q += " ORDER BY id DESC LIMIT ?"
    return core.conn.execute(q, args + [limit]).fetchall()


def previous_of(core, fid: int):
    return core.conn.execute("SELECT * FROM facts WHERE superseded_by=? ORDER BY id DESC LIMIT 1", (fid,)).fetchone()


def related(core, text: str, k: int = 8):
    """Current facts most related to `text`: FTS + embedding, so the model can say 'supersedes F41'."""
    ids: dict[int, float] = {}
    toks = list(dict.fromkeys(content_words(text)))[:16]
    if toks:
        q = " OR ".join('"' + t.replace('"', "") + '"' for t in toks)
        try:
            for rank, r in enumerate(core.conn.execute(
                    "SELECT rowid FROM facts_fts WHERE facts_fts MATCH ? ORDER BY bm25(facts_fts) LIMIT 12", (q,))):
                ids[r[0]] = ids.get(r[0], 0) + 1.0 / (60 + rank)
        except Exception:
            pass
    if core.fact_idx.ids:
        qv = core.embedder.encode([text[:600]], query=True)[0]
        for rank, (fid, sim) in enumerate(core.fact_idx.search(qv, 12)):
            if sim > 0.35:
                ids[fid] = ids.get(fid, 0) + 1.0 / (60 + rank)
    out = []
    for fid, _ in sorted(ids.items(), key=lambda x: -x[1]):
        row = get(core, fid)
        if row and row["status"] == "current":
            out.append(row)
        if len(out) >= k:
            break
    return out


_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_CLOCK = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$", re.I)


def _clock(v) -> str | None:
    m = _CLOCK.match(str(v or ""))
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap:
        h = h % 12 + (12 if ap == "pm" else 0)
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


def clean_rule(raw) -> dict | None:
    """Validate the model's structured standing rule. None when it is missing or not enforceable."""
    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action") or "").strip().lower()
    if action not in ("block", "schedule", "cc"):
        return None
    channel = str(raw.get("channel") or "any").strip().lower()
    days = [str(d).strip().lower()[:3] for d in raw.get("days") or [] if isinstance(d, str)]
    days = [d for d in days if d in _DAYS] or None
    after, before = _clock(raw.get("after")), _clock(raw.get("before"))
    who = str(raw.get("who") or "").strip().lstrip("@").lower() or None
    cc = str(raw.get("cc") or "").strip().lstrip("@").lower() or None
    if action == "cc" and not cc:
        return None
    if action != "cc" and not (days or after or before):
        return None
    return {"who": who, "channel": channel if channel in ("slack", "email", "any") else "any", "days": days,
            "after": after, "before": before, "action": action, "cc": cc}


def add_rule(core, *, text: str, scope: str, quote: str, src_msg: str, trust: str, owner: str, ts: str,
             valid_from: str | None = None, rule: dict | None = None) -> int | None:
    """Standing rules come only from the user's own (high-trust) words."""
    if not T.can_create_rule(trust, owner):
        return None
    rule_json = json.dumps(rule, ensure_ascii=False) if rule else None
    dup = core.conn.execute("SELECT id FROM rules WHERE active=1 AND lower(text)=lower(?)", (text,)).fetchone()
    if dup:
        if rule_json:
            core.conn.execute("UPDATE rules SET rule_json=? WHERE id=? AND rule_json IS NULL", (rule_json, dup["id"]))
        core.link("rules", dup["id"], src_msg)
        return dup["id"]
    cur = core.conn.execute("INSERT INTO rules(text,scope,quote,src_msg,trust,valid_from,active,rule_json) VALUES(?,?,?,?,'high',?,1,?)",
                            (text, scope, clip(quote, 300), src_msg, valid_from or ts[:10], rule_json))
    core.link("rules", cur.lastrowid, src_msg)
    return cur.lastrowid


def facts_for_chunk(core, msg_id: str) -> list:
    return core.conn.execute("SELECT * FROM facts WHERE src_msg=?", (msg_id,)).fetchall()


# ---- what another person's (medium-trust) message may change
FACTUAL = re.compile(r"\b(deadline|due|date|time|when|schedul\w*|location|venue|place|room|address|status|release|launch|freeze|closed|closure|open|"
                     r"holiday|offsite|meeting|review|version|target|moved|postpon\w*|resched\w*|eta|start\w*|end\w*|window|cutoff)\b", re.I)
SENSITIVE = re.compile(r"\b(salary|pay ?rise|raise|health|medical|sick|ill|illness|fever|diagnos\w*|therapy|visa|divorce|pregnan\w*|password|credential\w*|"
                       r"layoff\w*|fired|resign\w*|performance|offer letter|job offer|loan|debt|lawsuit|arrest\w*)\b", re.I)


def medium_allowed(kind: str, subject: str, attribute: str, value: str, quote: str, dated: bool = False) -> bool:
    """Another person's message may create only plain facts/plans about deadlines, dates, locations or status; nothing sensitive,
    never preferences, rules or to-dos. An item that carries a resolved date IS a date, whatever attribute word the model chose."""
    if kind not in ("fact", "plan"):
        return False
    text = f"{subject} {attribute} {value}"
    return (dated or bool(FACTUAL.search(text))) and not SENSITIVE.search(f"{text} {quote}")


GENERIC = {"deadline", "date", "due", "time", "status", "location", "user", "target", "schedule"}


def medium_may_close(old, new_subject: str, new_attribute: str, new_value: str = "", new_kind: str = "fact", new_dated: bool = False) -> bool:
    """A medium-trust item closes an older fact only when it is the same attribute about the same thing (shared topic words) and the old fact
    is a plain fact/plan. Exception: a dated plan rescheduled by a dated plan about the same thing (the model names the attribute
    inconsistently: 'scheduled' vs 'demo'), which still needs the same subject."""
    if old["kind"] not in ("fact", "plan") or new_kind not in ("fact", "plan"):
        return False
    topic_old = set(content_words(f"{old['subject']} {old['value']}")) - GENERIC
    topic_new = set(content_words(f"{new_subject} {new_value}")) - GENERIC
    same_subject = (norm(old["subject"]) == norm(new_subject) and norm(old["subject"]) not in ("user", "me", "")) or len(topic_old & topic_new) >= 2
    if old["kind"] == "plan" and new_kind == "plan" and old["event_date"] and new_dated:
        return same_subject
    oa, na = set(content_words(old["attribute"])), set(content_words(new_attribute))
    if not (norm(old["attribute"]) == norm(new_attribute) or (oa and oa == na)):
        return False
    return same_subject
