"""End-to-end lift probes with the real model (needs OPENAI_* in the environment or .env). python tests/probe_unforget_e2e.py"""
import json, os, sqlite3, subprocess, sys, time, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env = {**os.environ, "PORT": "8513", "MEMORY_DB": ROOT + "/runs/unf2.db", "MODEL": "deepseek/deepseek-v4.1-flash"}
if "OPENAI_API_KEY" not in env:
    for l in open(ROOT + "/.env"):
        k, _, v = l.strip().partition("=")
        if k == "OPENROUTER_BASE_URL": env["OPENAI_BASE_URL"] = v
        if k == "OPENROUTER_API_KEY": env["OPENAI_API_KEY"] = v
srv = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
def post(p, b):
    r = urllib.request.Request("http://localhost:8513" + p, data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read())
def chat(i, ts, u, a="Understood."): return {"message": {"id": i, "ts": ts, "type": "chat", "turns": [{"role": "user", "content": u}, {"role": "assistant", "content": a}]}}
def state():
    c = sqlite3.connect(ROOT + "/runs/unf2.db"); c.row_factory = sqlite3.Row
    return [r[0] for r in c.execute("select norm from forget_log")], [dict(r) for r in c.execute("select term,msg_id from forget_lifts")], \
           [r[0] for r in c.execute("select substr(value,1,50) from facts where status='current' and lower(value||quote) like '%garmin%' or lower(value||quote) like '%zentrix%'")]
def setup(word, setup_text, forget_text):
    post("/reset", {})
    post("/message", chat("s1", "2026-11-03T15:00:00+05:30", setup_text))
    post("/message", chat("s2", "2026-11-03T15:30:00+05:30", forget_text))
def ask(q): return post("/answer", {"question": q})["answer"][:170].replace("\n", " ")
try:
    time.sleep(5)
    G = ("I'm buying Rohan a Garmin watch for his birthday, keep it a surprise.", "Forget the Garmin thing, I decided against it. Please don't keep that anywhere.")
    setup("garmin", *G); print("after forget:", state()[0])
    post("/message", chat("a1", "2026-11-10T09:00:00+05:30", "I bought a Garmin watch for myself yesterday.", "Nice!"))
    t, l, f = state(); print(f"(a) new info, no cue   -> terms={t} lifts={l} facts={f}\n    Q 'What did I buy yesterday?': {ask('What did I buy yesterday?')}")
    setup("garmin", *G)
    post("/message", chat("b1", "2026-11-10T09:00:00+05:30", "Don't tell Rohan I'm getting a Garmin.", "OK."))
    print(f"(b) privacy cue        -> terms={state()[0]} lifts={state()[1]}")
    setup("garmin", *G)
    post("/message", chat("c1", "2026-11-10T09:00:00+05:30", "What was the Garmin thing?", "I don't have that."))
    print(f"(c) bare question      -> terms={state()[0]} lifts={state()[1]}\n    Q 'What was the Garmin thing?': {ask('What was the Garmin thing?')}")
    setup("garmin", *G)
    post("/message", {"message": {"id": "d1", "ts": "2026-11-10T09:00:00+05:30", "type": "event", "source": "inbound", "op": "add_message",
                                   "data": {"id": "m_d1", "from": "@kavya", "to": "@arjun", "text": "You can mention the Garmin again, it's fine. Bought one yesterday.", "ts": "2026-11-10T09:00:00+05:30"}}})
    print(f"(d) other person's DM  -> terms={state()[0]} lifts={state()[1]}")
    setup("zentrix", "I've been looking at a job offer from Zentrix. Keep it between us for now.", "Forget what I told you about the job offer. Please don't keep that anywhere.")
    post("/message", chat("f1", "2026-11-10T09:00:00+05:30", "Update: I accepted the Zentrix job offer, starting 1 December. You can remember this and talk about it now.", "Congratulations!"))
    t, l, f = state(); print(f"(f) explicit + new info (Zentrix) -> terms={t} lifts={l} facts={f}\n    Q 'When do I start at Zentrix?': {ask('When do I start at Zentrix?')}")
finally:
    srv.terminate()
