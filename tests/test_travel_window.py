"""Deterministic test for preflight.commitments_for_day travel windows.   python tests/test_travel_window.py"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["MEMORY_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory_core.core import Core  # noqa: E402
from memory_core.preflight import commitments_for_day  # noqa: E402

core = Core()
DAY = date(2026, 11, 10)
results = []


def window(value):
    core.reset()
    core.conn.execute("INSERT INTO facts(subject,attribute,value,kind,quote,event_date,importance,src_msg) VALUES('user','trip',?, 'plan', ?, ?, 3, 'm1')",
                      (value, value, DAY.isoformat()))
    w = commitments_for_day(core, DAY)
    return (w[0]["start"].strftime("%H:%M"), w[0]["end"].strftime("%d %H:%M")) if w else None


def check(name, got, want):
    ok = got == want
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got} want {want}"))


check("morning flight, back the same evening", window("Flight to Delhi at 7 am, back home by 8 pm"), ("04:00", "10 20:00"))
check("departure with no arrival time: until end of day", window("Flight to Goa at 6:30 pm"), ("15:30", "11 00:00"))
check("flight from a city counts as departure", window("Flight from Pune at 9 am"), ("06:00", "11 00:00"))
check("flight for a city, from an airport code", window("Booked my flight for Jaipur. Friday 13th Nov, 6:15 pm from BLR."), ("15:15", "11 00:00"))
check("arrival is not travel away: normal 1 h window", window("Mom arriving at 6 pm"), ("18:00", "10 19:00"))
check("pickup is not travel away", window("Pickup at the airport at 5 pm"), ("17:00", "10 18:00"))
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
