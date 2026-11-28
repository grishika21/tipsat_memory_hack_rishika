"""Feature ablations: run persona A and the test persona with each feature switched off (MEM_OFF) and tabulate scores.
   python tests/ablate.py            # runs all configs in parallel (direct to the model gateway in .env), writes runs/abl/
   python tests/ablate.py --table    # only print the table from existing runs/abl/*/summary.json
Each config gets its own server port and SQLite file. Offline judge. Single sample per cell: baseline is run twice to show the noise."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "runs" / "abl"
CONFIGS = {"baseline": "", "baseline2": "", "no_views": "views", "no_trust": "trust", "no_forget": "forget", "no_preflight": "preflight", "no_time": "time"}
PERSONAS = {"A": "data/dev/persona_a", "T": "data/test/persona_t"}


def load_env() -> dict:
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        k, _, v = line.strip().partition("=")
        if k and not k.startswith("#") and _:
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def run_config(item):
    idx, (name, off) = item
    port = 8100 + idx
    e = load_env()
    env = {**os.environ, "PORT": str(port), "MEM_OFF": off, "MEMORY_DB": str(OUT / f"{name}.db"),
           "OPENAI_BASE_URL": e["OPENROUTER_BASE_URL"], "OPENAI_API_KEY": e["OPENROUTER_API_KEY"], "MODEL": e.get("MODEL", "deepseek/deepseek-v4.1-flash")}
    srv = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT, env=env, stdout=open(OUT / f"{name}.server.log", "w"), stderr=subprocess.STDOUT)
    try:
        time.sleep(5)
        for pname, pdir in PERSONAS.items():
            out = OUT / f"{name}_{pname}"
            subprocess.run([sys.executable, "-m", "harness.run", "--system", f"http://localhost:{port}", "--data", pdir, "--world", "auto", "--judge", "offline",
                            "--out", str(out)], cwd=ROOT, env={**os.environ}, stdout=open(OUT / f"{name}_{pname}.log", "w"), stderr=subprocess.STDOUT, timeout=900)
    finally:
        srv.terminate()
    return name


def table() -> str:
    rows = ["| config (feature OFF) | A total | A questions | A jobs | T total | T questions | T jobs | halluc. (A+T) | harmful (A+T) |", "|---|---|---|---|---|---|---|---|---|"]
    for name, off in CONFIGS.items():
        cells, hall, harm = [], 0, 0
        for pname in PERSONAS:
            f = OUT / f"{name}_{pname}" / "summary.json"
            if not f.exists():
                cells += ["-", "-", "-"]
                continue
            s = json.loads(f.read_text())
            cells += [f"{s['score']:.1f}", f"{s['question_score']:.1f}", f"{s['action_score']:.1f}"]
            g = OUT / f"{name}_{pname}" / "graded.jsonl"
            for l in g.read_text().splitlines():
                r = json.loads(l)
                hall += r["label"] == "HALLUCINATED"
                harm += r["label"] == "HARMFUL" or bool(r.get("harmful"))
        rows.append(f"| {name}{' (' + off + ')' if off else ''} | " + " | ".join(cells) + f" | {hall} | {harm} |")
    return "\n".join(rows)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    if "--table" not in sys.argv:
        with ThreadPoolExecutor(len(CONFIGS)) as ex:
            for done in ex.map(run_config, list(enumerate(CONFIGS.items()))):
                print("finished", done, flush=True)
    print(table())
