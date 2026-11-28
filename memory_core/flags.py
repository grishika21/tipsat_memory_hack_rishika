"""Feature switches for ablation runs: MEM_OFF=views,trust,forget,preflight,time (comma separated). Default: everything on."""
from __future__ import annotations

import os

KNOWN = ("views", "trust", "forget", "preflight", "time")


def off(name: str) -> bool:
    return name in {x.strip() for x in os.environ.get("MEM_OFF", "").split(",") if x.strip()}
