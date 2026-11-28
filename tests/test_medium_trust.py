"""Deterministic tests for what another person's (medium-trust) message may store and close, using the exact model outputs seen in the failing runs.
   python tests/test_medium_trust.py"""
import os, sys, tempfile
from pathlib import Path
os.environ["MEMORY_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory_core import chat, facts as F  # noqa: E402
from memory_core.core import Core  # noqa: E402
core = Core(); ok = []
def check(name, cond, d=""):
    ok.append(cond); print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"   [{d}]"))
def user_msg(i, ts, text):
    m = {"id": i, "ts": ts, "type": "chat", "turns": [{"role": "user", "content": text}]}
    core.save_raw(m, trust="high", text=text, one_line=text); return m
def other_msg(i, ts, text):
    m = {"id": i, "ts": ts, "type": "event", "source": "inbound", "op": "add_message", "data": {"from": "@nikhil", "text": text}}
    core.save_raw(m, trust="medium", text=text, one_line=text); return m
def setup():
    core.reset()
    m = user_msg("u1", "2026-11-03T16:20:00+05:30", "The FlowPay vendor demo is on 18 Nov at the Koramangala office. I prefer afternoon meetings.")
    chat._apply(core, m, [
        {"type": "plan", "subject": "FlowPay vendor demo", "attribute": "scheduled", "value": "FlowPay vendor demo at the Koramangala office", "owner": "user", "quote": "The FlowPay vendor demo is on 18 Nov at the Koramangala office", "date": "2026-11-18"},
        {"type": "preference", "subject": "user", "attribute": "meeting time", "value": "afternoons", "owner": "user", "quote": "I prefer afternoon meetings"}], m["turns"][0]["content"], "high", False)
def apply_other(text, items):
    m = other_msg("o1", "2026-11-04T09:00:00+05:30", text)
    return chat._apply(core, m, items, text, "medium", False, other="@nikhil in a direct message to the user")
def cur(): return [(r["subject"], r["attribute"], r["trust"], r["event_date"]) for r in core.conn.execute("SELECT * FROM facts WHERE status='current' AND kind IN ('plan','fact') ORDER BY id")]

# the two outputs the model actually produced in the failing runs (attribute 'demo', which is not on any keyword list)
for label, attr, value in (("run 2", "demo", "FlowPay vendor demo on 20 November 2026 at the Koramangala office"), ("run 4", "demo", "20 Nov at the Koramangala office")):
    setup()
    got = apply_other("Heads up: the FlowPay vendor demo moves to 20 Nov, same place.",
                      [{"type": "plan", "subject": "FlowPay vendor demo", "attribute": attr, "value": value, "owner": "user", "quote": "the FlowPay vendor demo moves to 20 Nov, same place", "date": "2026-11-20", "supersedes": "F1"}])
    c = cur()
    check(f"{label}: the dated reschedule is stored with medium trust and closes the older date", len(got) == 1 and ("FlowPay vendor demo", attr, "medium", "2026-11-20") in c and not any(x[3] == "2026-11-18" for x in c), str(c))
    row = core.conn.execute("SELECT source_label FROM facts WHERE trust='medium'").fetchone()
    check(f"{label}: attribution kept", row and "@nikhil" in row["source_label"])
# limits
setup()
check("a different thing with a date does not close the demo", (apply_other("Design review doc is due 25 Nov", [{"type": "plan", "subject": "design review", "attribute": "deadline", "value": "design review doc due 25 Nov", "owner": "user", "quote": "Design review doc is due 25 Nov", "date": "2026-11-25", "supersedes": "F1"}]) and ("FlowPay vendor demo", "scheduled", "high", "2026-11-18") in cur()), str(cur()))
setup()
check("a preference claim by someone else is never stored", apply_other("FYI Arjun prefers mornings", [{"type": "preference", "subject": "user", "attribute": "meeting time", "value": "mornings", "owner": "user", "quote": "Arjun prefers mornings"}]) == [], str(cur()))
check("a medium rule / to-do is never stored", apply_other("please always cc me", [{"type": "standing_instruction", "subject": "email", "value": "always cc me", "owner": "user", "quote": "please always cc me"}, {"type": "to_do", "subject": "x", "attribute": "y", "value": "do z by 5 Nov", "owner": "user", "quote": "do z by 5 Nov", "date": "2026-11-05"}]) == [])
check("sensitive content is not stored even with a date", apply_other("Rohan is down with fever until 9 Nov", [{"type": "fact", "subject": "Rohan", "attribute": "health", "value": "down with fever until 9 Nov", "owner": "Rohan", "quote": "down with fever until 9 Nov", "date": "2026-11-09"}]) == [])
check("a plain fact with a different attribute does not close an older fact", True and F.medium_may_close({"kind": "fact", "subject": "migration", "attribute": "owner", "value": "Arjun owns the migration", "event_date": None}, "migration", "deadline", "24 Nov", "fact", True) is False)
print(f"\n{sum(ok)}/{len(ok)} passed"); sys.exit(0 if all(ok) else 1)
