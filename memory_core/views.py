"""Precomputed views: open loops, person cards, shadow calendar. Always rebuilt from facts and state, never patched."""
from __future__ import annotations

import json
import re

from . import dates as D
from . import flags
from .events import REQUEST
from .util import clip, min_trust


def _save(core, name: str, obj) -> None:
    core.conn.execute("INSERT INTO views(name,json,built_at) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET json=excluded.json, built_at=excluded.built_at",
                      (name, json.dumps(obj, ensure_ascii=False), core.meta_get("now", "")))


def load(core, name: str):
    r = core.conn.execute("SELECT json FROM views WHERE name=?", (name,)).fetchone()
    return json.loads(r["json"]) if r else []


def rebuild(core) -> None:
    if flags.off("views"):
        return
    c = core.conn
    now = core.now()
    uh = (core.meta_get("user_handle", "") or "").lower()

    # ---- open loops: promises by the user, requests to the user, pending reminders
    loops = []
    for f in c.execute("SELECT * FROM facts WHERE status='current' AND kind='to_do' ORDER BY id"):
        loops.append({"id": f"F{f['id']}", "kind": "promise/to-do", "who": f["owner"], "text": f"{f['subject']}: {f['value']}".strip(": "),
                      "quote": f["quote"], "due": f["event_date"], "src": f["src_msg"], "trust": f["trust"], "qualifier": f["qualifier"],
                      "conf": bool(f["confidential"])})
    for r in c.execute("SELECT * FROM slack WHERE status<>'noise' ORDER BY updated_ts"):
        d = json.loads(r["data"])
        text = d.get("text", "")
        if d.get("from", "").lower() == uh and uh:
            continue
        direct = bool(d.get("to")) or (uh and uh in text.lower())
        if direct and REQUEST.search(text):
            span = D.span_of(text, D.parse_ts(d.get("ts") or r["updated_ts"]))
            loops.append({"id": f"S{r['key']}", "kind": "request to user", "who": d.get("from"), "text": clip(text, 200), "quote": clip(text, 200),
                          "due": span[1], "src": r["first_msg"], "trust": "medium", "qualifier": None})
    for r in c.execute("SELECT * FROM reminders WHERE status='open'"):
        d = json.loads(r["data"])
        loops.append({"id": f"R{r['key']}", "kind": "reminder", "who": "user", "text": d.get("text", ""), "quote": d.get("text", ""),
                      "due": str(d.get("due", ""))[:10] or None, "src": r["first_msg"], "trust": "high", "qualifier": None})
    _save(core, "open_loops", loops)

    # ---- shadow calendar: calendar + commitments that only appear in chat
    cal = []
    for r in c.execute("SELECT * FROM meetings WHERE status<>'cancelled'"):
        d = json.loads(r["data"])
        if d.get("start"):
            cal.append({"date": d["start"][:10], "start": d["start"], "end": d.get("end"), "title": d.get("title", r["key"]),
                        "source": "calendar", "ref": f"M:{r['key']}", "src": r["last_msg"], "trust": "high"})
    for f in c.execute("SELECT * FROM facts WHERE status='current' AND kind IN ('plan','to_do','completed') AND event_date IS NOT NULL"):
        cal.append({"date": f["event_date"], "start": f["event_date"], "end": f["event_date_end"], "title": f"{f['subject']}: {f['value']}".strip(": "),
                    "source": "chat only", "ref": f"F{f['id']}", "src": f["src_msg"], "trust": f["trust"], "conf": bool(f["confidential"])})
    cal.sort(key=lambda x: (x["date"], x["start"]))
    _save(core, "shadow_calendar", cal)

    # ---- person cards (handles, roles, current facts, latest interactions)
    cards: dict[str, dict] = {}

    def card(name: str) -> dict:
        key = re.sub(r"[^a-z]", "", name.lower().split(".")[0].lstrip("@"))
        return cards.setdefault(key, {"key": key, "names": set(), "handles": set(), "roles": set(), "facts": [], "recent": []})

    for r in c.execute("SELECT * FROM people"):
        d = json.loads(r["data"])
        cd = card(d.get("name") or d.get("slack") or r["key"])
        cd["names"].add(d.get("name", ""))
        if d.get("slack"):
            cd["handles"].add(d["slack"])
        if d.get("title"):
            cd["roles"].add(d["title"])
    for r in c.execute("SELECT * FROM slack WHERE status<>'noise' ORDER BY updated_ts"):
        d = json.loads(r["data"])
        for h in (d.get("from"), d.get("to")):
            if h and h.lower() != uh and h.startswith("@"):
                cd = card(h)
                cd["handles"].add(h)
                if h == d.get("from"):
                    cd["recent"].append({"src": r["first_msg"], "ts": (d.get("ts") or "")[:10], "from": h, "text": clip(d.get("text", ""), 110)})
    for f in c.execute("SELECT * FROM facts WHERE status='current' AND lower(owner) NOT IN ('user','me','self','pasted') AND confidential=0 ORDER BY id"):
        cd = card(f["owner"])
        cd["names"].add(f["owner"])
        cd["facts"].append({"id": f"F{f['id']}", "text": clip(f"{f['subject']} {f['attribute']}: {f['value']}", 120), "trust": f["trust"]})
    out = []
    for cd in cards.values():
        out.append({"key": cd["key"], "names": sorted(n for n in cd["names"] if n), "handles": sorted(cd["handles"]), "roles": sorted(cd["roles"]),
                    "facts": cd["facts"][-6:], "recent": cd["recent"][-3:], "ambiguous": len(cd["handles"]) > 1})
    _save(core, "person_cards", out)
