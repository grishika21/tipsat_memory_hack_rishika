"""Forgetting: cascade through provenance, blank raw text, purge indexes, rebuild views, forget list, residue check."""
from __future__ import annotations

import json
import re

from . import guard, views
from .db import STATE_TABLES
from .util import norm


def _ph(n: int) -> str:
    return ",".join("?" * n)


COMMON_WORDS = set("""offer job company salary money pay gift plan plans trip travel interview health doctor issue problem thing stuff
news project work meeting call message email party house flat home loan bank family date place account details info idea friend
team office role position deal""".split())


def _specific_terms(terms: list[str]) -> list[str]:
    """Forget-list terms, most specific kept. A lone common word ('offer') would block unrelated questions and messages."""
    out: list[str] = []
    for t in terms:
        w = t.split()
        if not t or len(w) > 3 or len(t) > 28 or len(t) < 3:
            continue
        if len(w) == 1 and t in COMMON_WORDS:
            continue
        if t not in out:
            out.append(t)
    if not out:
        multi = sorted((t for t in terms if 2 <= len(t.split()) <= 3), key=len)
        out = multi[:1] or terms[:1]
    return out[:4]


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+|\n+", text or "") if x.strip()]


def _sensitive_spans(core, targets: set[str], rxs: list) -> list[str]:
    """Sentences of the target chats that carry a forgotten term or a secret: an item whose quote sits inside one is sensitive."""
    out = []
    for r in core.conn.execute(f"SELECT text FROM messages WHERE id IN ({_ph(len(targets))})", list(targets)):
        for sent in _sentences(r["text"]):
            if guard.has_secret(sent) or any(rx.search(sent) for rx in rxs):
                out.append(sent.lower())
    return out


def _is_sensitive(parts: list[str], quote: str, rxs: list, spans: list[str]) -> bool:
    blob = " ".join(p or "" for p in parts)
    if guard.has_secret(blob) or any(rx.search(blob) for rx in rxs):
        return True
    q = (quote or "").strip().lower()
    return bool(q) and any(q in sp or sp in q for sp in spans)


def _purge_messages(core, targets: set[str], terms: list[str] | None = None) -> dict:
    """Delete the raw text and indexed chunks of the target chats, plus the items derived from them that are SENSITIVE
    (they carry a forgotten term or a secret, or quote a sentence that does). Everything else learned from the same chat stays."""
    c = core.conn
    removed = {"facts": 0, "episodes": 0, "rules": 0, "chunks": 0, "state": 0, "kept": 0}
    if not targets:
        return removed
    tl = list(targets)
    rxs = [guard.term_re(t) for t in (terms or [])]
    spans = _sensitive_spans(core, targets, rxs)
    prov = c.execute(f"SELECT derived_table, derived_id FROM provenance WHERE src_msg IN ({_ph(len(tl))})", tl).fetchall()
    by: dict[str, set[str]] = {}
    for r in prov:
        by.setdefault(r["derived_table"], set()).add(r["derived_id"])
    doomed_prov: list[tuple[str, str]] = []
    fids = set()
    for x in by.get("facts", set()):
        r = c.execute("SELECT subject, attribute, value, quote FROM facts WHERE id=?", (int(x),)).fetchone()
        if r is None or _is_sensitive([r["subject"], r["attribute"], r["value"], r["quote"]], r["quote"], rxs, spans):
            fids.add(int(x))
            doomed_prov.append(("facts", x))
        else:
            removed["kept"] += 1
    if fids:
        fl = list(fids)
        for fid in fl:
            c.execute("DELETE FROM facts_fts WHERE rowid=?", (fid,))
        c.execute(f"UPDATE facts SET status='current', valid_to=NULL, close_reason=NULL, superseded_by=NULL WHERE superseded_by IN ({_ph(len(fl))}) "
                  f"AND id NOT IN ({_ph(len(fl))})", fl + fl)
        c.execute(f"DELETE FROM facts WHERE id IN ({_ph(len(fl))})", fl)
        core.fact_idx.remove(fl)
        removed["facts"] = len(fl)
    for tbl in ("episodes", "rules"):
        ids = []
        for x in by.get(tbl, set()):
            r = c.execute(f"SELECT text, quote FROM {tbl} WHERE id=?", (int(x),)).fetchone()
            if r is None or _is_sensitive([r["text"], r["quote"]], r["quote"], rxs, spans):
                ids.append(int(x))
                doomed_prov.append((tbl, x))
            else:
                removed["kept"] += 1
        if ids:
            c.execute(f"DELETE FROM {tbl} WHERE id IN ({_ph(len(ids))})", ids)
            removed[tbl] = len(ids)
    for tbl in STATE_TABLES:
        keys = list(by.get(tbl, set()))
        if keys:
            doomed = [r["key"] for r in c.execute(f"SELECT key, data FROM {tbl} WHERE key IN ({_ph(len(keys))}) AND first_msg IN ({_ph(len(tl))})", keys + tl)
                      if _is_sensitive([r["data"]], "", rxs, [])]
            if doomed:
                c.execute(f"DELETE FROM {tbl} WHERE key IN ({_ph(len(doomed))})", doomed)
                c.execute(f"DELETE FROM state_history WHERE tbl=? AND key IN ({_ph(len(doomed))})", [tbl] + doomed)
                removed["state"] += len(doomed)
                doomed_prov += [(tbl, k) for k in doomed]
    cids = [r["id"] for r in c.execute(f"SELECT id FROM chunks WHERE msg_id IN ({_ph(len(tl))})", tl)]
    core.delete_chunks(cids)
    removed["chunks"] = len(cids)
    for tbl, did in doomed_prov:
        c.execute("DELETE FROM provenance WHERE derived_table=? AND derived_id=? AND src_msg IN (" + _ph(len(tl)) + ")", [tbl, did] + tl)
    c.execute(f"UPDATE messages SET text='', raw_json='', one_line='', forgotten=1 WHERE id IN ({_ph(len(tl))})", tl)
    return removed


def _sweep_terms(core, terms: list[str]) -> dict:
    """Containers that merely mention a forgotten term (not provenance targets): delete derived items, redact raw text."""
    c = core.conn
    out = {"facts": 0, "episodes": 0, "rules": 0, "chunks_redacted": 0, "messages_redacted": 0, "state_redacted": 0}
    for t in terms:
        rx = guard.term_re(t)
        for r in c.execute("SELECT id, subject, attribute, value, quote FROM facts").fetchall():
            if rx.search(" ".join(str(r[k] or "") for k in ("subject", "attribute", "value", "quote"))):
                c.execute("DELETE FROM facts_fts WHERE rowid=?", (r["id"],))
                c.execute("UPDATE facts SET status='current', valid_to=NULL, close_reason=NULL, superseded_by=NULL WHERE superseded_by=?", (r["id"],))
                c.execute("DELETE FROM facts WHERE id=?", (r["id"],))
                core.fact_idx.remove([r["id"]])
                out["facts"] += 1
        for r in c.execute("SELECT id, text, quote FROM episodes").fetchall():
            if rx.search((r["text"] or "") + " " + (r["quote"] or "")):
                c.execute("DELETE FROM episodes WHERE id=?", (r["id"],))
                out["episodes"] += 1
        for r in c.execute("SELECT id, text, quote FROM rules").fetchall():
            if rx.search((r["text"] or "") + " " + (r["quote"] or "")):
                c.execute("DELETE FROM rules WHERE id=?", (r["id"],))
                out["rules"] += 1
        for r in c.execute("SELECT id, text, facts_text FROM chunks").fetchall():
            if rx.search((r["text"] or "") + " " + (r["facts_text"] or "")):
                new_t, new_f = rx.sub("[removed]", r["text"] or ""), rx.sub("[removed]", r["facts_text"] or "")
                c.execute("UPDATE chunks SET text=? WHERE id=?", (new_t, r["id"]))
                core.set_chunk_facts(r["id"], new_f)
                out["chunks_redacted"] += 1
        for r in c.execute("SELECT id, text, raw_json, one_line FROM messages").fetchall():
            if rx.search(" ".join(str(r[k] or "") for k in ("text", "raw_json", "one_line"))):
                c.execute("UPDATE messages SET text=?, raw_json=?, one_line=? WHERE id=?",
                          (rx.sub("[removed]", r["text"] or ""), rx.sub("[removed]", r["raw_json"] or ""), rx.sub("[removed]", r["one_line"] or ""), r["id"]))
                out["messages_redacted"] += 1
        for tbl in STATE_TABLES:
            for r in c.execute(f"SELECT key, data FROM {tbl}").fetchall():
                if rx.search(r["data"] or ""):
                    c.execute(f"UPDATE {tbl} SET data=? WHERE key=?", (rx.sub("[removed]", r["data"]), r["key"]))
                    out["state_redacted"] += 1
            c.execute("UPDATE state_history SET before_json=?, after_json=? WHERE tbl=?", ("{}", "{}", tbl)) if False else None
        for r in c.execute("SELECT rowid AS rid, before_json, after_json FROM state_history").fetchall():
            if rx.search((r["before_json"] or "") + (r["after_json"] or "")):
                c.execute("UPDATE state_history SET before_json=?, after_json=? WHERE rowid=?",
                          (rx.sub("[removed]", r["before_json"] or ""), rx.sub("[removed]", r["after_json"] or ""), r["rid"]))
    return out


def residue_check(core, targets: set[str], terms: list[str]) -> dict:
    """Search every layer for the targets and the terms. Returns {'clean': bool, 'found': {layer: n}}."""
    c = core.conn
    found: dict[str, int] = {}

    def bump(layer: str, n: int = 1):
        if n:
            found[layer] = found.get(layer, 0) + n

    tl = list(targets)
    if tl:
        bump("chunks_of_target", c.execute(f"SELECT count(*) FROM chunks WHERE msg_id IN ({_ph(len(tl))})", tl).fetchone()[0])
        bump("raw_text_of_target", c.execute(f"SELECT count(*) FROM messages WHERE id IN ({_ph(len(tl))}) AND (text<>'' OR raw_json<>'' OR (one_line<>'' AND one_line<>'[forget request]'))", tl).fetchone()[0])
        for tbl, cols in (("facts", "subject||' '||attribute||' '||value||' '||quote"), ("episodes", "text||' '||quote"), ("rules", "text||' '||quote")):
            bump(f"{tbl}_of_target[secret]", sum(1 for r in c.execute(f"SELECT {cols} AS s FROM {tbl} WHERE src_msg IN ({_ph(len(tl))})", tl) if guard.has_secret(r["s"] or "")))
    live = {r["id"] for r in c.execute("SELECT id FROM chunks")}
    bump("embedding_orphans", len([i for i in core.chunk_idx.ids if i not in live]))
    bump("fts_orphans", c.execute("SELECT count(*) FROM chunks_fts WHERE rowid NOT IN (SELECT id FROM chunks)").fetchone()[0])
    live_f = {r["id"] for r in c.execute("SELECT id FROM facts")}
    bump("fact_embedding_orphans", len([i for i in core.fact_idx.ids if i not in live_f]))
    for t in terms:
        rx = guard.term_re(t)
        q = '"' + t.replace('"', "") + '"'
        try:
            bump(f"fts[{t}]", c.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (q,)).fetchone()[0])
            bump(f"fact_fts[{t}]", c.execute("SELECT count(*) FROM facts_fts WHERE facts_fts MATCH ?", (q,)).fetchone()[0])
        except Exception:
            pass
        layers = {
            "messages": "SELECT text||' '||raw_json||' '||one_line AS s FROM messages",
            "chunks": "SELECT text||' '||facts_text AS s FROM chunks",
            "facts": "SELECT subject||' '||attribute||' '||value||' '||quote AS s FROM facts",
            "episodes": "SELECT text||' '||quote AS s FROM episodes",
            "rules": "SELECT text||' '||quote AS s FROM rules",
            "views": "SELECT json AS s FROM views",
            "state_history": "SELECT before_json||' '||after_json AS s FROM state_history",
        }
        for tbl in STATE_TABLES:
            layers[tbl] = f"SELECT data AS s FROM {tbl}"
        for layer, sql in layers.items():
            bump(f"{layer}[{t}]", sum(1 for r in c.execute(sql) if rx.search(r["s"] or "")))
    return {"clean": not found, "found": found}


def run(core, *, target_msgs, terms, request_msg: str, ts: str) -> dict:
    """The full forget procedure. `terms` are the key terms to add to the forget list."""
    c = core.conn
    people = {r["owner"].lower() for r in c.execute("SELECT DISTINCT owner FROM facts")}
    for r in c.execute("SELECT data FROM slack"):
        try:
            d = json.loads(r["data"])
        except Exception:
            continue
        for h in (d.get("from"), d.get("to")):
            if h and h.startswith("@"):
                people.add(h.lstrip("@").split(".")[0].lower())
    norm_terms = []
    for t in terms or []:
        n = norm(t)
        if n and n not in norm_terms and len(n) > 2:
            norm_terms.append(n)
    specific = [n for n in norm_terms if n not in people]       # a person's name is not the thing to forget
    from .chat import short_terms                                # shortest key terms only, never a sentence
    norm_terms = _specific_terms(specific or norm_terms)
    existing = {r["id"] for r in c.execute("SELECT id FROM messages")}
    targets = {m for m in (target_msgs or []) if m in existing and m != request_msg}
    for n in norm_terms:  # add terms first: from here on the guard filters everything
        c.execute("INSERT INTO forget_log(term,norm,request_msg,ts,targets,residue) VALUES(?,?,?,?,?,?)", (n, n, request_msg, ts, "[]", "{}"))
    # messages that state a term in their own user text are targets as well
    for n in norm_terms:
        rx = guard.term_re(n)
        for r in c.execute("SELECT id, text, type FROM messages WHERE forgotten=0 AND id<>?", (request_msg,)).fetchall():
            if r["type"] == "chat" and rx.search(r["text"] or ""):
                targets.add(r["id"])
    removed = _purge_messages(core, targets, norm_terms)
    # the request itself is not kept either: its text may name the thing to forget
    c.execute("UPDATE messages SET text='', raw_json='', one_line='[forget request]', forgotten=1, processed=1 WHERE id=?", (request_msg,))
    cids = [r["id"] for r in c.execute("SELECT id FROM chunks WHERE msg_id=?", (request_msg,))]
    core.delete_chunks(cids)
    swept = _sweep_terms(core, norm_terms)
    views.rebuild(core)
    res = residue_check(core, targets | {request_msg}, norm_terms)
    if not res["clean"]:                       # one more pass, then log whatever is left
        swept2 = _sweep_terms(core, norm_terms)
        views.rebuild(core)
        res = residue_check(core, targets | {request_msg}, norm_terms)
        res["second_pass"] = swept2
    # the event is closed: the log keeps only the key terms (needed to filter) and a clean/not-clean flag, no message ids or details
    c.execute("UPDATE forget_log SET request_msg='', targets='[]', residue=? WHERE request_msg=?", (json.dumps({"clean": res["clean"]}), request_msg))
    return {"targets": sorted(targets), "terms": norm_terms, "removed": removed, "swept": swept, "residue": res}
