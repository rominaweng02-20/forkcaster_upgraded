"""Read OpenStreetMap `opening_hours` and say whether a place is open for a visit.

Covers the patterns that make up almost all NYC restaurant data:

    Mo-Th 10:00-22:00, Fr-Sa 10:00-23:00, Su 10:00-22:00
    Tu-We 11:00-14:30, 17:00-21:00; Su off
    Mo-Sa 18:00-02:00          (past midnight)
    11:00-04:00                (no days = every day)
    24/7

Anything else (months, sunrise/sunset, week numbers, free text) is reported as "unknown"
rather than guessed. Public-holiday rules (PH, SH) are ignored.
Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

DAY_NAMES = ["mo", "tu", "we", "th", "fr", "sa", "su"]
_DAYSPEC = r"[A-Za-z]{2}(?:\s*-\s*[A-Za-z]{2})?"
_TIMES = r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}"
_PART = re.compile(rf"(?P<days>{_DAYSPEC})?\s*(?P<what>{_TIMES}|off|closed)?", re.I)
_WEEK = 7 * 1440


class Unparseable(ValueError):
    """The string uses OSM opening_hours features this module does not read."""


def _days(spec: str) -> list[int]:
    """'Mo-Th' -> [0,1,2,3]; 'Fr-Mo' wraps; 'PH'/'SH' (holidays) -> []."""
    spec = spec.strip().lower()
    if spec in ("ph", "sh"):
        return []
    ends = [p.strip() for p in spec.split("-")]
    if any(e not in DAY_NAMES for e in ends):
        raise Unparseable(spec)
    first = DAY_NAMES.index(ends[0])
    last = DAY_NAMES.index(ends[-1])
    out, d = [first], first
    while d != last:
        d = (d + 1) % 7
        out.append(d)
    return out


def _interval(text: str) -> tuple[int, int]:
    a, b = [p.strip() for p in text.split("-")]
    (h1, m1), (h2, m2) = (map(int, a.split(":")), map(int, b.split(":")))
    if not (0 <= h1 <= 24 and 0 <= h2 <= 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
        raise Unparseable(text)
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if end <= start:          # runs past midnight, e.g. 18:00-02:00
        end += 1440
    return start, end


def _rule(rule: str) -> dict[int, list[tuple[int, int]]]:
    """One ';'-separated rule. Commas separate day lists or extra time ranges."""
    out: dict[int, list[tuple[int, int]]] = {}
    pending: list[int] = []      # days from a day-only part, e.g. "Mo-Th" in "Mo-Th, Su 12:00-22:30"
    last_days: list[int] | None = None
    for part in (p.strip() for p in rule.split(",")):
        if not part:
            continue
        m = _PART.fullmatch(part)
        if not m or (m.group("days") is None and m.group("what") is None):
            raise Unparseable(part)
        spec, what = m.group("days"), m.group("what")
        if what is None:                       # day-only part: remember it for the next part
            pending += _days(spec)
            continue
        if spec:
            days = pending + _days(spec)
        elif pending:
            days = pending
        else:
            days = last_days if last_days is not None else list(range(7))
        pending, last_days = [], days
        for d in days:
            if what.lower() in ("off", "closed"):
                out[d] = []
            else:
                out.setdefault(d, []).append(_interval(what))
    if pending:
        raise Unparseable(rule)
    return out


def parse(text: str) -> dict[int, list[tuple[int, int]]]:
    """weekday (0=Monday) -> [(start_minute, end_minute)]; end > 1440 means it runs past midnight."""
    s = (text or "").strip()
    if not s:
        raise Unparseable("empty")
    if s.lower().rstrip(";") == "24/7":
        return {d: [(0, 1440)] for d in range(7)}
    schedule: dict[int, list[tuple[int, int]]] = {}
    saw_rule = False
    for rule in s.split(";"):
        rule = rule.strip()
        if not rule:
            continue
        saw_rule = True
        for day, intervals in _rule(rule).items():     # later rules override earlier ones
            schedule[day] = intervals
    if not saw_rule:
        raise Unparseable("empty")
    return {d: iv for d, iv in schedule.items() if iv}


def _merged_week(schedule) -> list[tuple[int, int]]:
    """Absolute minutes from Monday 00:00, repeated for the weeks before and after so overnight
    hours that spill across Sunday midnight work."""
    spans = []
    for day, intervals in schedule.items():
        for s, e in intervals:
            for shift in (-_WEEK, 0, _WEEK):
                spans.append((day * 1440 + s + shift, day * 1440 + e + shift))
    spans.sort()
    merged: list[list[int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:           # touching ranges (12:00-24:00 + 00:00-02:00) join up
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _clock(minute: int) -> str:
    minute %= 1440
    return f"{minute // 60:02d}:{minute % 60:02d}"


def status(opening_hours: str | None, when: datetime, duration_hours: float = 2.0) -> dict:
    """Is the place open for the whole visit?

    status is one of:
      open                 open at the start and for the whole visit
      closes_during_visit  open at the start but closes before the visit ends
      closed               not open at the start
      unknown              no usable opening_hours data (never guessed)
    """
    if not opening_hours:
        return {"status": "unknown", "reason": "no opening_hours tag in OpenStreetMap"}
    try:
        schedule = parse(opening_hours)
    except Unparseable:
        return {"status": "unknown", "reason": "opening_hours uses a format that could not be read",
                "opening_hours": opening_hours}
    start = when.weekday() * 1440 + when.hour * 60 + when.minute
    end = start + round(duration_hours * 60)
    for s, e in _merged_week(schedule):
        if s <= start < e:
            if end <= e:
                return {"status": "open", "closes_at": _clock(e), "opening_hours": opening_hours}
            return {"status": "closes_during_visit", "closes_at": _clock(e), "opening_hours": opening_hours}
    return {"status": "closed", "opening_hours": opening_hours}
