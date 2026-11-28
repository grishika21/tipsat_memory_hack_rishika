"""Deterministic test for chat._proper_nouns.   python tests/test_proper_nouns.py   (no model calls)"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["MEMORY_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory_core.chat import _proper_nouns  # noqa: E402

CASES = [
    ("Random thing - I got an offer from Zentrix. Actually never mind.", ["Zentrix"]),
    ("Please keep it quiet. I met Zentrix and Hooli today", ["Zentrix", "Hooli"]),
    ("I will keep this. Keep going", []),                       # "Keep" appears in lowercase too
    ("Dinner with Sam\nUnderstood, then Priya came", ["Priya"]),   # newline starts a sentence
]
bad = 0
for text, want in CASES:
    got = _proper_nouns(text)
    ok = got == want
    bad += not ok
    print(("PASS " if ok else "FAIL ") + repr(text) + ("" if ok else f"  got {got} want {want}"))
sys.exit(1 if bad else 0)
