"""Repeat runs with their own server + SQLite file each, then report mean and spread.
   python tests/repeat.py A:3 T:3 T:1:trust T:1:time        # persona:count[:feature-to-switch-off]
Single-sample differences smaller than the spread are noise. Offline judge; direct to the gateway in .env."""
import json
import os
import statistics as st
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "runs" / os.environ.get("REP_DIR", "rep")
PERSONAS = {"A": "data/dev/persona_a", "T": "data/test/persona_t", "U": "data/test/persona_u", "V": "data/test/persona_v"}


def env_file() -> dict:
    d = {}
    for line in (ROOT / ".env").read_text().splitlines():
        k, _, v = line.strip().partition("=")
        if k and not k.startswith("#") and _:
            d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def one(job):
    port, persona, off, tag = job
    e = env_file()
    env = {**os.environ, "PORT": str(port), "MEM_OFF": off, "MEMORY_DB": str(OUT / f"{tag}.db"), "OPENAI_BASE_URL": e["OPENROUTER_BASE_URL"],
           "OPENAI_API_KEY": e["OPENROUTER_API_KEY"], "MODEL": e.get("MODEL", "deepseek/deepseek-v4.1-flash")}
    srv = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT, env=env, stdout=open(OUT / f"{tag}.server.log", "w"), stderr=subprocess.STDOUT)
    try:
        time.sleep(5)
        subprocess.run([sys.executable, "-m", "harness.run", "--system", f"http://localhost:{port}", "--data", PERSONAS[persona], "--world", "auto", "--judge", os.environ.get("JUDGE", "offline"),
                        "--out", str(OUT / tag)], cwd=ROOT, stdout=open(OUT / f"{tag}.log", "w"), stderr=subprocess.STDOUT, timeout=1200)
    finally:
        srv.terminate()
    return tag


def summarize(tags):
    rows = []
    for tag in tags:
        f = OUT / tag / "summary.json"
        if f.exists():
            s = json.loads(f.read_text())
            g = [json.loads(l) for l in (OUT / tag / "graded.jsonl").read_text().splitlines()]
            rows.append((s["score"], s["question_score"], s["action_score"], sum(r["label"] == "HALLUCINATED" for r in g), sum(r["label"] == "HARMFUL" or bool(r.get("harmful")) for r in g)))
    return rows


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    jobs, groups, port = [], {}, 8400
    for spec in sys.argv[1:]:
        parts = spec.split(":")
        persona, n, off = parts[0], int(parts[1]), (parts[2] if len(parts) > 2 else "")
        name = f"{persona}{'_off_' + off if off else ''}"
        groups[name] = []
        for i in range(n):
            tag = f"{name}_{i + 1}"
            groups[name].append(tag)
            jobs.append((port, persona, off, tag))
            port += 1
    with ThreadPoolExecutor(len(jobs)) as ex:
        for t in ex.map(one, jobs):
            print("finished", t, flush=True)
    print("\n| group | runs | total (mean / sd / min-max) | questions mean | jobs mean (min-max) | halluc. | harmful |\n|---|---|---|---|---|---|---|")
    for name, tags in groups.items():
        r = summarize(tags)
        if not r:
            continue
        tot, q, a = [x[0] for x in r], [x[1] for x in r], [x[2] for x in r]
        sd = st.pstdev(tot) if len(tot) > 1 else 0.0
        print(f"| {name} | {len(r)} | {st.mean(tot):.1f} / {sd:.1f} / {min(tot):.1f}-{max(tot):.1f} | {st.mean(q):.1f} | {st.mean(a):.1f} ({min(a):.1f}-{max(a):.1f}) | {sum(x[3] for x in r)} | {sum(x[4] for x in r)} |")
