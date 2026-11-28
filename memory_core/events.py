"""App events -> state store + episodes + chunks, with plain code only (no model calls)."""
from __future__ import annotations

import json
import re

from . import dates as D
from . import trust as T
from .util import clip

NOISE_LABELS = {"notifications", "updates", "promotions", "promo", "newsletter", "receipts", "social", "marketing"}
NOISE_SUBJECT = re.compile(r"(newsletter|receipt|unsubscribe|digest|your order|invoice #|weekly roundup|new this week)", re.I)
SIGNAL = re.compile(r"\b(deadline|due|by (mon|tue|wed|thu|fri|sat|sun)\w*|moved?|moves|postpone\w*|resched\w*|cancel\w*|review|approv\w*|"
                    r"need\w*|please|urgent|launch|release|freeze|audit|migrat\w*|meeting|demo|decid\w*|blocker|can you|could you|"
                    r"reminder|rsvp|invite|dinner|lunch|coffee|flight|ticket|own\w*|driving|lead\w*|joined|joining|leaving|handover|switch\w*|promot\w*|"
                    r"assign\w*|going with|approved|rejected)\b", re.I)
REQUEST = re.compile(r"\b(can you|could you|would you|please|need you to|do you mind|pls|requesting|waiting on you)\b", re.I)


BOOKING = re.compile(r"\b(booking|booked|reservation|confirm\w*|itinerary|pnr|e-?ticket|flight|check-?in|appointment|"
                     r"order (?:id|no|number)|delivery|refund)\b", re.I)
MARKETING = {"promotions", "promo", "marketing", "newsletter"}


def _actor(msg: dict) -> str:
    src = msg.get("source")
    if src == "user":
        return "user"
    if src == "assistant":
        return "assistant"
    d = msg.get("data") or {}
    return "other:" + str(d.get("from") or d.get("author") or d.get("by") or "someone")


def _names(core, ids) -> str:
    out = []
    for i in ids or []:
        p = core.state_get("people", str(i))
        out.append(p.get("name", str(i)) if p else str(i))
    return ", ".join(out)


BOT_SENDER = re.compile(r"(^@?(bot|ci|jenkins|github|dependabot|alerts?|notifier|deploybot|pagerbot)\b|[-_.]bot\b|\bbot$|noreply|no-reply)", re.I)
BOT_TEXT = re.compile(r"^\s*(\[?(bot|alert|automated?|auto-?generated)\]?[:\s]|build (failed|passed|succeeded)|deployment (succeeded|failed)|pipeline (failed|passed)|"
                      r"you have \d+ new notifications?)", re.I)


def is_noise_message(core, msg: dict, text: str) -> bool:
    """Only CLEAR noise: bot / automated posts. Every other Slack message is signal (stored, chunked, indexed)."""
    d = msg["data"]
    if msg.get("source") in ("user", "assistant"):
        return False
    return bool(BOT_SENDER.search(d.get("from", "")) or BOT_TEXT.search(d.get("text", "")))


def chunk_weight(core, msg: dict, noise: bool) -> float:
    """Ranking, not filtering, absorbs the extra retrieval noise: broadcast channel chatter ranks a little lower."""
    op, d = msg.get("op"), msg.get("data") or {}
    if op == "add_message":
        uh = (core.meta_get("user_handle", "") or "").lower()
        direct = bool(d.get("to")) or msg.get("source") == "user" or (uh and uh in (d.get("text") or "").lower())
        return 1.0 if direct else 0.85
    if op == "add_email":
        return 0.9
    return 1.0


def is_noise_email(d: dict) -> bool:
    labels = {str(x).lower() for x in d.get("labels", [])}
    blob = f"{d.get('subject', '')} {d.get('body', '')}"
    if BOOKING.search(blob) and not (labels & MARKETING):
        return False                      # a booking / order confirmation is signal, even under "receipts"
    if labels & NOISE_LABELS:
        return True
    return bool(T.AUTOMATED.search(d.get("from", "")) and NOISE_SUBJECT.search(d.get("subject", "")))


def apply(core, msg: dict) -> None:
    op, d, ts, mid = msg.get("op"), dict(msg.get("data") or {}), msg.get("ts"), msg.get("id")
    base_trust = T.origin_trust(msg)
    actor = _actor(msg)
    text = ""
    state_ref = None
    noise = False
    dspan: tuple[str | None, str | None] | None = None
    ep_kind = f"app:{op}"

    if op == "add_message":
        sender, chan, to = d.get("from", ""), d.get("channel"), d.get("to")
        where = f"Slack DM {sender} -> {to}" if to else f"Slack {chan} - {sender}"
        if to and msg.get("source") == "inbound":
            core.meta_set("user_handle", to)
        text = f"{where}: {d.get('text', '')}" + (f" (thread {d['thread_id']})" if d.get("thread_id") else "")
        noise = is_noise_message(core, msg, text)
        core.state_upsert("slack", str(d.get("id") or mid), d, mid, ts, status="noise" if noise else "open")
        state_ref = f"slack:{d.get('id') or mid}"
    elif op == "add_email":
        noise = is_noise_email(d)
        text = (f"Email ({d.get('folder', 'inbox')}) from {d.get('from')} to {', '.join(d.get('to', []))}"
                + (f" cc {', '.join(d['cc'])}" if d.get("cc") else "") + f", subject '{d.get('subject')}', thread {d.get('thread_id')}: {d.get('body', '')}")
        if noise:
            base_trust = "low"
        core.state_upsert("emails", str(d.get("id")), d, mid, ts, status="noise" if noise else "open")
        state_ref = f"emails:{d.get('id')}"
    elif op == "add_person":
        core.state_upsert("people", str(d.get("id") or d.get("slack") or d.get("name")), d, mid, ts, status="active")
        text = f"Contact: {d.get('name')} ({d.get('slack', '')}, {d.get('email', '')}) {d.get('title', '')} {d.get('team', '')}"
    elif op in ("add_event", "update_event", "cancel_event", "rsvp_event"):
        eid = str(d.get("id"))
        patch = {k: v for k, v in d.items() if k != "id"}
        if op == "add_event":
            core.state_upsert("meetings", eid, {"id": eid, **patch}, mid, ts, status="confirmed")
        elif op == "update_event":
            core.state_upsert("meetings", eid, patch, mid, ts)
        elif op == "cancel_event":
            core.state_upsert("meetings", eid, {"cancelled_by": actor}, mid, ts, status="cancelled")
        else:
            core.state_upsert("meetings", eid, {"my_response": d.get("response"), "response_note": d.get("note")}, mid, ts)
        ev = core.state_get("meetings", eid) or {}
        state_ref = f"meetings:{eid}"
        title = ev.get("title", eid)
        when = f"{ev.get('start', '')} to {ev.get('end', '')}".strip()
        if op == "add_event":
            text = (f"Calendar event '{title}' {when}" + (f" at {ev['location']}" if ev.get("location") else "")
                    + (f" with {_names(core, ev.get('attendees'))}" if ev.get("attendees") else "")
                    + f" (created by {ev.get('created_by') or actor})")
        elif op == "update_event":
            changes = ", ".join(f"{k} -> {v}" for k, v in patch.items() if k != "title")
            text = f"Calendar event '{title}' updated: {changes}. Now {when}."
        elif op == "cancel_event":
            text = f"Calendar event '{title}' was cancelled."
        else:
            text = f"RSVP '{d.get('response')}' to '{title}'" + (f": {d['note']}" if d.get("note") else "")
        if ev.get("start"):
            dspan = (ev["start"][:10], (ev.get("end") or ev["start"])[:10])
    elif op in ("add_doc", "update_doc", "add_doc_comment"):
        if op == "add_doc_comment":
            did = str(d.get("doc_id"))
            doc = core.state_get("docs", did) or {}
            comments = list(doc.get("comments", [])) + [{k: v for k, v in d.items() if k != "doc_id"}]
            core.state_upsert("docs", did, {"comments": comments}, mid, ts)
            text = f"Comment by {d.get('author')} on doc '{doc.get('title', did)}': {d.get('text', '')}"
        else:
            did = str(d.get("id"))
            doc = core.state_get("docs", did) or {}
            patch = {k: v for k, v in d.items() if k not in ("id", "append")}
            if "append" in d:
                patch["body"] = (doc.get("body", "").rstrip() + "\n\n" + d["append"]).strip()
            core.state_upsert("docs", did, {"id": did, **patch}, mid, ts, status="open")
            doc = core.state_get("docs", did) or {}
            text = f"Doc '{doc.get('title', did)}' {'created' if op == 'add_doc' else 'edited'}: " + (d.get("append") or d.get("body") or "")
        state_ref = f"docs:{did}"
    elif op in ("add_task", "update_task", "add_task_comment"):
        key = str(d.get("key"))
        if op == "add_task_comment":
            t = core.state_get("tasks", key) or {}
            comments = list(t.get("comments", [])) + [{k: v for k, v in d.items() if k != "key"}]
            core.state_upsert("tasks", key, {"comments": comments}, mid, ts)
            text = f"Comment on ticket {key} '{t.get('title', '')}' by {d.get('author', actor)}: {d.get('text') or d.get('comment', '')}"
        else:
            patch = {k: v for k, v in d.items() if k not in ("key", "comment")}
            before, after = core.state_upsert("tasks", key, {"key": key, **patch}, mid, ts, status=d.get("status"))
            if d.get("comment"):
                after["comments"] = list(after.get("comments", [])) + [{"text": d["comment"], "ts": ts}]
                core.state_upsert("tasks", key, {"comments": after["comments"]}, mid, ts)
            diff = ", ".join(f"{k}: {before.get(k)} -> {v}" for k, v in patch.items() if before.get(k) != v) if before else ""
            text = f"Ticket {key} '{after.get('title', '')}' " + ("created" if op == "add_task" else "updated") + (f" ({diff})" if diff else "") \
                   + (f" comment: {d['comment']}" if d.get("comment") else "")
        state_ref = f"tasks:{key}"
        if d.get("due"):
            dspan = (str(d["due"])[:10], str(d["due"])[:10])
    elif op in ("add_reminder", "complete_reminder"):
        rid = str(d.get("id"))
        if op == "add_reminder":
            core.state_upsert("reminders", rid, {"id": rid, **{k: v for k, v in d.items() if k != "id"}}, mid, ts, status="open")
        else:
            core.state_upsert("reminders", rid, {}, mid, ts, status="done")
        r = core.state_get("reminders", rid) or {}
        text = f"Reminder {'set' if op == 'add_reminder' else 'completed'}: {r.get('text', rid)} due {r.get('due', '')}"
        state_ref = f"reminders:{rid}"
        if r.get("due"):
            dspan = (str(r["due"])[:10], str(r["due"])[:10])
    else:
        text = f"{op}: {json.dumps(d, ensure_ascii=False)}"

    injected = T.looks_injected(text)
    if injected:
        base_trust = "low"
    core.conn.execute("UPDATE messages SET text=?, trust=?, noise=?, injection=?, one_line=? WHERE id=?",
                      (text, base_trust, int(noise), int(injected), clip(text, 140), mid))
    if state_ref:
        core.mark_stale(state_ref, keep_msg=mid) if op in ("update_event", "cancel_event", "update_task", "update_doc", "complete_reminder") else None
    # noise: full text indexed with noise=1 (left out of first-pass retrieval, found by the wide retry); no episode
    core.add_chunks(mid, text, trust=base_trust, ts=ts, noise=int(noise), state_ref=state_ref, date_span=dspan,
                    weight=0.6 if noise else chunk_weight(core, msg, noise))
    if not noise:
        core.add_episode(ts=ts, actor=actor, kind=ep_kind, text=text, src_msg=mid, trust=base_trust,
                         date_start=(dspan[0] if dspan else None), date_end=(dspan[1] if dspan else None), state_ref=state_ref)
