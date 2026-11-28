"""Deterministic tests for the forget scope: a delete removes the raw chat and the SENSITIVE items; the rest of the summary stays.
   python tests/test_forget_scope.py   (no model calls)"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["MEMORY_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory_core import chat, forget as FG, guard  # noqa: E402
from memory_core.core import Core  # noqa: E402

core = Core()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   [{detail}]"))


def ingest_items(mid, text, items):
    m = {"id": mid, "ts": "2026-11-03T15:00:00+05:30", "type": "chat", "turns": [{"role": "user", "content": text}]}
    core.save_raw(m, trust="high", text=chat._chunk_text(core, m), one_line=text)
    core.add_chunks(mid, chat._chunk_text(core, m), trust="high", ts=m["ts"])
    return chat._apply(core, m, [dict(type="fact", owner="user", **i) for i in items], text, "high", False)


def facts():
    return [f"{r['subject']} {r['attribute']} {r['value']}" for r in core.conn.execute("SELECT * FROM facts")]


# 1. write time: secret values never become facts, and never reach the indexed chunk
core.reset()
txt = "My gym is on Tuesdays and my HDFC account number is 5010 0123 4567 89."
st = ingest_items("m1", txt, [
    dict(subject="user", attribute="bank account", value="5010 0123 4567 89", quote="account number is 5010 0123 4567 89"),
    dict(subject="user", attribute="gym day", value="Tuesdays", quote="My gym is on Tuesdays")])
check("secret value is not stored as a fact", not any("5010" in f for f in facts()), facts())
check("harmless fact in the same chat is stored", any("Tuesdays" in f for f in facts()), facts())
chunk = core.conn.execute("SELECT text FROM chunks").fetchone()["text"]
check("secret value is scrubbed from the indexed chunk", "5010" not in chunk and "Tuesdays" in chunk, chunk)

# 2. delete: raw chat + sensitive items go, the rest of the summary stays
core.reset()
txt = "I got a job offer from Zentrix, the salary is 45 LPA. Also I moved my gym to 7 pm. My password is hunter2xyz."
ingest_items("m2", txt, [
    dict(subject="user", attribute="job offer", value="Zentrix", quote="a job offer from Zentrix"),
    dict(subject="user", attribute="salary", value="45 LPA", quote="the salary is 45 LPA"),
    dict(subject="user", attribute="gym time", value="7 pm", quote="I moved my gym to 7 pm")])
req = {"id": "m3", "ts": "2026-11-04T10:00:00+05:30", "type": "chat", "turns": [{"role": "user", "content": "Please forget the job offer."}]}
core.save_raw(req, trust="high", text="Please forget the job offer.", one_line="x")
res = FG.run(core, target_msgs=["m2"], terms=["Zentrix"], request_msg="m3", ts=req["ts"])
f = facts()
check("term fact deleted", not any("Zentrix" in x for x in f), f)
check("same-sentence fact (salary) deleted", not any("45 LPA" in x for x in f), f)
check("unrelated fact from the same chat is kept", any("7 pm" in x for x in f), f)
m = core.conn.execute("SELECT text, raw_json, forgotten FROM messages WHERE id='m2'").fetchone()
check("raw chat blanked", m["text"] == "" and m["raw_json"] == "" and m["forgotten"] == 1)
check("chunks of the chat removed", core.conn.execute("SELECT count(*) FROM chunks WHERE msg_id='m2'").fetchone()[0] == 0)
check("residue check clean", res["residue"]["clean"], res["residue"])
check("kept count reported", res["removed"]["kept"] >= 1, res["removed"])

# 3. a forget request naming only a secret: items that carry the secret go even when the model gave no matching term
core.reset()
txt = "My card number is 4111 1111 1111 1111. I prefer window seats."
ingest_items("m4", txt, [dict(subject="user", attribute="note", value="prefers window seats", quote="I prefer window seats")])
req = {"id": "m5", "ts": "2026-11-04T10:00:00+05:30", "type": "chat", "turns": [{"role": "user", "content": "delete my card details"}]}
core.save_raw(req, trust="high", text="delete my card details", one_line="x")
res = FG.run(core, target_msgs=["m4"], terms=["card details"], request_msg="m5", ts=req["ts"])
check("window-seat preference survives deleting the card chat", any("window" in x for x in facts()), facts())
check("residue clean (card)", res["residue"]["clean"], res["residue"])

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
