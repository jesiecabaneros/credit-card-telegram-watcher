#!/usr/bin/env python3
"""Shared state access for the credit-card notifier.

Three scripts now write cards.json (pay.py, loan.py, week.py). A bare
write_text() that dies halfway leaves the file truncated and the whole
position is gone, so every write goes through save(): temp file in the same
directory, fsync, then os.replace() — atomic on one filesystem. One .bak is
kept from before each write.

Stdlib only, like the rest of this folder.
"""
import calendar
import datetime as dt
import json
import os
import pathlib
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "cards.json"
BAK = HERE / "cards.json.bak"
PESO = "₱"

WEEKDAYS = {"mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1,
            "wed": 2, "weds": 2, "wednesday": 2, "thu": 3, "thur": 3,
            "thurs": 3, "thursday": 3, "fri": 4, "friday": 4,
            "sat": 5, "saturday": 5, "sun": 6, "sunday": 6}


def peso(x):
    return f"{PESO}{x:,.2f}"


def load():
    return json.loads(STATE.read_text())


def save(state):
    """Atomic write with one generation of backup."""
    if STATE.exists():
        BAK.write_text(STATE.read_text())
    fd, tmp = tempfile.mkstemp(dir=str(HERE), prefix=".cards.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(state, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def clamp_day(year, month, day):
    return min(day, calendar.monthrange(year, month)[1])


def next_due(due_day, today):
    """Next occurrence of due_day on or after today. None when unknown."""
    if due_day is None:
        return None
    d = dt.date(today.year, today.month, clamp_day(today.year, today.month, due_day))
    if d >= today:
        return d
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return dt.date(y, m, clamp_day(y, m, due_day))


def prev_due(due_day, today):
    """Most recent occurrence of due_day on or before today. None when unknown."""
    if due_day is None:
        return None
    d = dt.date(today.year, today.month, clamp_day(today.year, today.month, due_day))
    if d <= today:
        return d
    y, m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    return dt.date(y, m, clamp_day(y, m, due_day))


def add_month(d, due_day):
    """The next month's occurrence of due_day, after the cycle dated d."""
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return dt.date(y, m, clamp_day(y, m, due_day))


def cycle_paid(due_day, on):
    """Which installment a payment made on `on` settles - the nearer due date.

    A monthly amortisation gets paid within a few days either side of its due
    day, so the closer of the two is the one the money was for. A payment made
    well off-cycle needs the cycle named explicitly.
    """
    if due_day is None:
        return None
    p, n = prev_due(due_day, on), next_due(due_day, on)
    return p if (on - p).days <= (n - on).days else n


def next_unpaid_due(loan, today):
    """Next due date the loan still owes, skipping cycles already settled.

    next_due() is pure calendar - it rolls past the 1st whether or not the 1st
    was paid. This is the one to ask when the question is "does he still owe
    this", which is every question the briefings ask.
    """
    due_day = loan.get("due_day")
    d = next_due(due_day, today)
    if d is None:
        return None
    through = loan.get("paid_through")
    if not through:
        return d
    through = dt.date.fromisoformat(through)
    while d <= through:
        d = add_month(d, due_day)
    return d


def accounts(state):
    """Cards and loans together - both payable, both matched by alias."""
    return state["cards"] + state.get("loans", [])


def find(state, needle):
    """Same matching rules as pay.py: exact id or alias first, then substring."""
    n = needle.lower().strip()
    pool = accounts(state)
    hits = [c for c in pool if n == c["id"] or n in [a.lower() for a in c["aliases"]]]
    if not hits:
        hits = [c for c in pool
                if any(n in a.lower() for a in c["aliases"]) or n in c["name"].lower()]
    if not hits:
        raise SystemExit(f"No account matches {needle!r}. Known: " +
                         ", ".join(c["aliases"][0] for c in pool))
    if len(hits) > 1:
        raise SystemExit(f"{needle!r} matches several accounts: " +
                         ", ".join(h["name"] for h in hits) + ". Be more specific.")
    return hits[0]


def parse_amount(s):
    s = str(s).lower().replace(",", "").replace(PESO, "").replace("php", "").strip()
    mult = 1
    if s.endswith("k"):
        mult, s = 1000, s[:-1]
    return round(float(s) * mult, 2)


def parse_weekday(s):
    key = str(s).lower().strip()
    if key not in WEEKDAYS:
        raise SystemExit(f"Not a weekday: {s!r}. Use mon/tue/wed/thu/fri/sat/sun.")
    return WEEKDAYS[key]


def weekday_name(i):
    return calendar.day_name[i]


def income(state):
    return state.setdefault("income", {
        "weekly_amount": None, "payday_weekday": None,
        "last_confirmed": None, "history": []})


def envelope(state):
    return state.setdefault("envelope", {
        "balance": 0.0, "allocations": {}, "updated": None})


def retired(loan):
    """A loan with no payments left is history: no alert, no envelope, no total."""
    left = loan.get("payments_left")
    return left is not None and left <= 0


def live_loans(st):
    return [lo for lo in st.get("loans", []) if not retired(lo)]
