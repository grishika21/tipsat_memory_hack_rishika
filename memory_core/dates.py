"""Relative-date resolution in code (reference = message timestamp, tz +05:30)."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

DEFAULT_TZ = timezone(timedelta(hours=5, minutes=30))
TZ = DEFAULT_TZ  # replaced by the offset of every incoming message timestamp (core.save_raw)
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WD_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WD = r"(mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"


def set_tz_from_ts(ts: str) -> None:
    """Use the offset of the latest message timestamp: works for any persona's timezone and for DST changes."""
    global TZ
    try:
        d = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return
    if d.tzinfo is not None:
        TZ = d.tzinfo


def tz_label() -> str:
    off = datetime.now(TZ).utcoffset() or timedelta(0)
    sign = "+" if off >= timedelta(0) else "-"
    mins = abs(int(off.total_seconds() // 60))
    return f"{sign}{mins // 60:02d}:{mins % 60:02d}"


def parse_ts(s: str) -> datetime:
    try:
        d = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return datetime.now(TZ)
    return d if d.tzinfo else d.replace(tzinfo=TZ)


def to_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def week_bounds(d: date, offset: int = 0) -> tuple[date, date]:
    mon = d - timedelta(days=d.weekday()) + timedelta(weeks=offset)
    return mon, mon + timedelta(days=6)


def _month_day(day: int, month: int, ref: date) -> date | None:
    for year in (ref.year, ref.year + 1, ref.year - 1):
        try:
            cand = date(year, month, day)
        except ValueError:
            return None
        if -200 <= (cand - ref).days <= 165:
            return cand
    return None


def _weekday(target: int, ref: date, prefix: str) -> date:
    if prefix == "last":
        return ref - timedelta(days=((ref.weekday() - target) % 7) or 7)
    delta = (target - ref.weekday()) % 7
    return ref + timedelta(days=delta or 7)


def resolve(text: str, ref: datetime) -> list[dict]:
    """Return [{phrase, start, end}] (dates inclusive) for every date expression found."""
    t = text or ""
    low = t.lower()
    r = ref.date()
    found: list[dict] = []
    taken: list[tuple[int, int]] = []

    def add(m, start: date, end: date | None = None):
        s, e = m.span()
        if any(s < b and a < e for a, b in taken):
            return
        taken.append((s, e))
        found.append({"phrase": t[s:e], "start": start, "end": end or start})

    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", low):
        d = to_date(m.group(0))
        if d:
            add(m, d)
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?{_MON}\b(?:,?\s*(\d{{4}}))?", low):
        d = _month_day(int(m.group(1)), MONTHS[m.group(2)[:3]], r)
        if m.group(3):
            try:
                d = date(int(m.group(3)), MONTHS[m.group(2)[:3]], int(m.group(1)))
            except ValueError:
                d = None
        if d:
            add(m, d)
    for m in re.finditer(rf"\b{_MON}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?!\s*:)", low):
        d = _month_day(int(m.group(2)), MONTHS[m.group(1)[:3]], r)
        if d:
            add(m, d)
    for m in re.finditer(r"\b(day after tomorrow)\b", low):
        add(m, r + timedelta(days=2))
    for m in re.finditer(r"\b(tomorrow|tmrw)\b", low):
        add(m, r + timedelta(days=1))
    for m in re.finditer(r"\b(yesterday)\b", low):
        add(m, r - timedelta(days=1))
    for m in re.finditer(r"\b(today|tonight|this morning|this afternoon|this evening)\b", low):
        add(m, r)
    for m in re.finditer(r"\b(next|this|last)\s+week\b", low):
        off = {"next": 1, "this": 0, "last": -1}[m.group(1)]
        a, b = week_bounds(r, off)
        add(m, a, b)
    for m in re.finditer(r"\b(this|coming|next)\s+weekend\b", low):
        a, _ = week_bounds(r, 1 if m.group(1) == "next" else 0)
        add(m, a + timedelta(days=5), a + timedelta(days=6))
    for m in re.finditer(r"\b(next|this|last)\s+month\b", low):
        this_first = r.replace(day=1)
        if m.group(1) == "this":
            first = this_first
        elif m.group(1) == "next":
            first = (this_first + timedelta(days=32)).replace(day=1)
        else:
            first = (this_first - timedelta(days=1)).replace(day=1)
        add(m, first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1))
    for m in re.finditer(r"\bin (\d{1,2}) days?\b", low):
        add(m, r + timedelta(days=int(m.group(1))))
    for m in re.finditer(r"\b(\d{1,2}) days? ago\b", low):
        add(m, r - timedelta(days=int(m.group(1))))
    for m in re.finditer(rf"\b(?:(next|this|coming|last|on)\s+)?{_WD}\b", low):
        tail = low[m.end():m.end() + 24]
        if re.match(rf"[,\s]*(?:the\s+)?(?:\d{{1,2}}(?:st|nd|rd|th)?\s*(?:of\s+)?{_MON}\b|{_MON}\.?\s+\d)", tail):
            continue  # the explicit date right after the weekday wins
        add(m, _weekday(WEEKDAYS[m.group(2)[:3]], r, m.group(1) or ""))
    for m in re.finditer(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b", low):
        day, cand = int(m.group(1)), None
        for months_ahead in (0, 1, -1):
            y, mo = r.year, r.month + months_ahead
            y, mo = y + (mo - 1) // 12, (mo - 1) % 12 + 1
            try:
                c = date(y, mo, day)
            except ValueError:
                continue
            if -20 <= (c - r).days <= 40:
                cand = c
                break
        if cand:
            add(m, cand)
    found.sort(key=lambda x: x["start"])
    return found


def span_of(text: str, ref: datetime) -> tuple[str | None, str | None]:
    f = resolve(text, ref)
    if not f:
        return None, None
    return iso(min(x["start"] for x in f)), iso(max(x["end"] for x in f))


def question_range(question: str, now: datetime) -> tuple[date, date] | None:
    f = resolve(question, now)
    low = question.lower()
    if f:
        return min(x["start"] for x in f), max(x["end"] for x in f)
    r = now.date()
    if re.search(r"\b(recent(ly)?|lately|past few days|the other day)\b", low):
        return r - timedelta(days=14), r
    if re.search(r"\b(coming up|upcoming|ahead|soon)\b", low):
        return r, r + timedelta(days=14)
    return None


def calendar_table(now: datetime, back: int = 3, ahead: int = 14) -> str:
    r = now.date()
    out = []
    for k in range(-back, ahead + 1):
        d = r + timedelta(days=k)
        out.append(f"{WD_NAMES[d.weekday()]} {d.isoformat()}" + (" (today)" if k == 0 else ""))
    return "; ".join(out)


def describe(d: date | None, now: datetime) -> str:
    if not d:
        return ""
    delta = (d - now.date()).days
    rel = "today" if delta == 0 else (f"in {delta} days" if delta > 0 else f"{-delta} days ago")
    return f"{WD_NAMES[d.weekday()]} {d.isoformat()} ({rel})"
