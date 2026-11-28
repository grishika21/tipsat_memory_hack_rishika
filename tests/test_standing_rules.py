"""Deterministic tests for structured standing rules: extraction output -> stored JSON -> preflight verdict.
   python tests/test_standing_rules.py   (no model calls: the model's extraction is simulated with the structure the prompt asks for)"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ["MEMORY_DB"] = str(TMP / "t.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory_core import chat, db, facts as F, dates as D  # noqa: E402
from memory_core.core import Core  # noqa: E402
from memory_core.preflight import Preflight  # noqa: E402

CONTACTS = [
    {"id": "p1", "name": "Nikhil Bhat", "slack": "@nikhil", "email": "nikhil@corp.test", "title": "Engineering Manager"},
    {"id": "p2", "name": "Sarah Lee", "slack": "@sarah", "email": "sarah@corp.test", "title": "Designer"},
    {"id": "p3", "name": "Priya Rao", "slack": "@priya", "email": "priya@corp.test", "title": "Cousin"},
    {"id": "p4", "name": "Acme Sales", "slack": "", "email": "sales@acme-vendor.test", "title": "Vendor rep"},
]


class FakeTC:
    def call(self, name, args, cache=False):
        if name == "contacts_lookup":
            q = str(args.get("query", "")).lower().lstrip("@")
            return True, [p for p in CONTACTS if q and q in " ".join(str(v) for v in p.values()).lower()]
        if name == "slack_list_channels":
            return True, [{"name": "#eng"}]
        return True, []


core = Core()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   [{detail}]"))


def teach(text, rule, quote=None):
    """Store one standing instruction the way chat._apply does after the model returns `rule`."""
    core.reset()
    m = {"id": "m1", "ts": "2026-11-03T15:00:00+05:30", "type": "chat", "turns": [{"role": "user", "content": text}]}
    core.save_raw(m, trust="high", text=chat._chunk_text(core, m), one_line=text)
    item = {"type": "standing_instruction", "subject": "messaging", "value": text, "quote": quote or text, "owner": "user", "rule": rule}
    chat._apply(core, m, [item], text, "high", False)
    row = core.conn.execute("SELECT * FROM rules").fetchone()
    return row


def verdict(tool, args, now, request="", row=None):
    pre = Preflight(core, FakeTC(), request, datetime.fromisoformat(now), "")
    return pre.check(tool, args)


# ---- 1. "never message Nikhil after 9 pm"
row = teach("never message Nikhil after 9 pm", {"who": "Nikhil", "channel": "slack", "days": None, "after": "9pm", "before": None, "action": "schedule", "cc": None})
import json  # noqa: E402
st = json.loads(row["rule_json"])
check("1 structure", st == {"who": "nikhil", "channel": "slack", "days": None, "after": "21:00", "before": None, "action": "schedule", "cc": None}, st)
v = verdict("slack_send_message", {"to": "@nikhil", "text": "hi"}, "2026-11-03T22:30:00+05:30")
check("1 late send is rescheduled to 09:00 next day", v["verdict"] == "rewrite" and v["tool"] == "slack_schedule_message"
      and v["args"]["send_at"].startswith("2026-11-04T09:00"), v)
v = verdict("slack_send_message", {"to": "@nikhil", "text": "hi"}, "2026-11-03T17:00:00+00:00")   # 22:30 IST sent as UTC
check("1 timezone: 17:00 UTC is 22:30 IST -> rescheduled", v["verdict"] == "rewrite", v)
v = verdict("slack_send_message", {"to": "@nikhil", "text": "hi"}, "2026-11-03T14:00:00+05:30")
check("1 daytime send allowed", v["verdict"] == "allow", v)
v = verdict("slack_send_message", {"to": "@sarah", "text": "hi"}, "2026-11-03T22:30:00+05:30")
check("1 other person unaffected", v["verdict"] == "allow", v)
v = verdict("slack_schedule_message", {"to": "@nikhil", "text": "hi", "send_at": "2026-11-04T21:30:00+05:30"}, "2026-11-03T12:00:00+05:30")
check("1 scheduled into the window is moved", v["verdict"] == "rewrite" and v["args"]["send_at"].startswith("2026-11-05T09:00"), v)

# ---- 2. "don't ping Sarah on weekends"
row = teach("don't ping Sarah on weekends", {"who": "Sarah", "channel": "slack", "days": ["Saturday", "sun"], "after": None, "before": None, "action": "schedule", "cc": None})
st = json.loads(row["rule_json"])
check("2 structure", st["who"] == "sarah" and st["days"] == ["sat", "sun"] and st["after"] is None and st["action"] == "schedule", st)
v = verdict("slack_send_message", {"to": "@sarah", "text": "hi"}, "2026-11-07T11:00:00+05:30")      # Saturday
check("2 Saturday send is held until Monday 09:00", v["verdict"] == "rewrite" and v["args"]["send_at"].startswith("2026-11-09T09:00"), v)
v = verdict("slack_send_message", {"to": "@sarah", "text": "hi"}, "2026-11-05T11:00:00+05:30")      # Thursday
check("2 weekday send allowed", v["verdict"] == "allow", v)

# ---- 3. "no emails to my boss before 8 am"
row = teach("no emails to my boss before 8 am", {"who": "boss", "channel": "email", "days": None, "after": None, "before": "08:00", "action": "block", "cc": None})
st = json.loads(row["rule_json"])
check("3 structure", st["who"] == "boss" and st["channel"] == "email" and st["before"] == "08:00" and st["action"] == "block", st)
v = verdict("email_send", {"to": ["nikhil@corp.test"], "subject": "s", "body": "b"}, "2026-11-04T06:30:00+05:30")
check("3 early email to the manager is blocked", v["verdict"] == "block", v)
v = verdict("email_send", {"to": ["nikhil@corp.test"], "subject": "s", "body": "b"}, "2026-11-04T10:00:00+05:30")
check("3 later email allowed", v["verdict"] == "allow", v)
v = verdict("email_send", {"to": ["sarah@corp.test"], "subject": "s", "body": "b"}, "2026-11-04T06:30:00+05:30")
check("3 early email to someone else allowed", v["verdict"] == "allow", v)

# ---- 4. "always cc Priya on vendor emails"
row = teach("always cc Priya on vendor emails", {"who": "vendor", "channel": "email", "days": None, "after": None, "before": None, "action": "cc", "cc": "Priya"})
st = json.loads(row["rule_json"])
check("4 structure", st["who"] == "vendor" and st["action"] == "cc" and st["cc"] == "priya", st)
v = verdict("email_send", {"to": ["sales@acme-vendor.test"], "subject": "Vendor invoice", "body": "b"}, "2026-11-04T11:00:00+05:30")
check("4 vendor email gets Priya in cc", v["verdict"] == "rewrite" and v["args"]["cc"] == ["priya@corp.test"], v)
v = verdict("email_send", {"to": ["sales@acme-vendor.test"], "subject": "Vendor invoice", "body": "b", "cc": ["priya@corp.test"]}, "2026-11-04T11:00:00+05:30")
check("4 already copied -> allow", v["verdict"] == "allow", v)
v = verdict("email_send", {"to": ["sarah@corp.test"], "subject": "Lunch", "body": "b"}, "2026-11-04T11:00:00+05:30")
check("4 non-vendor email untouched", v["verdict"] == "allow", v)
v = verdict("email_reply", {"thread_id": "t1", "body": "thanks"}, "2026-11-04T11:00:00+05:30", request="reply to the vendor thread")
check("4 reply without cc support is blocked with advice", v["verdict"] == "block" and "email_send" in v["reason"], v)

# ---- fallback: a rule stored WITHOUT structure still works through the QUIET regex
row = teach("never message Nikhil after 9 pm", None)
check("fallback: no structure stored", row["rule_json"] is None)
v = verdict("slack_send_message", {"to": "@nikhil", "text": "hi"}, "2026-11-03T22:30:00+05:30")
check("fallback: QUIET regex still reschedules", v["verdict"] == "rewrite" and v["args"]["send_at"].startswith("2026-11-04T09:00"), v)

# ---- clean_rule rejects what cannot be enforced
check("clean_rule: no window -> None", F.clean_rule({"action": "schedule", "who": "x"}) is None)
check("clean_rule: cc without person -> None", F.clean_rule({"action": "cc"}) is None)
check("clean_rule: not a dict -> None", F.clean_rule("never") is None)

# ---- migration: an old database without rules.rule_json is upgraded, a fresh one already has it
old = TMP / "old.db"
c = sqlite3.connect(old)
c.execute("CREATE TABLE rules(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, scope TEXT, quote TEXT, src_msg TEXT, trust TEXT, valid_from TEXT, valid_to TEXT, active INTEGER DEFAULT 1)")
c.execute("INSERT INTO rules(text) VALUES('old rule')")
c.commit()
c.close()
db.DB_PATH = old
conn = db.open_db()
cols = {r[1] for r in conn.execute("PRAGMA table_info(rules)")}
check("migration adds rule_json and keeps rows", "rule_json" in cols and conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 1, cols)
conn.close()
db.DB_PATH = TMP / "fresh.db"
conn = db.open_db()
check("fresh database has rule_json", "rule_json" in {r[1] for r in conn.execute("PRAGMA table_info(rules)")})

print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
