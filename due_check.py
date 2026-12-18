#!/usr/bin/env python3
"""Daily credit-card and loan due-date check -> Telegram.

Deterministic by design: no network reads, no model call, no dependency beyond
the standard library, so a 7 AM reminder cannot fail for an interesting reason.
Reads cards.json, works out what is due, and messages only when something needs
attention. Run with --dry-run to print instead of send, --force to alert anyway.
"""
import calendar
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "cards.json"
ENV = pathlib.Path.home() / ".claude" / "channels" / "telegram" / ".env"
PESO = "₱"


def peso(x):
    return f"{PESO}{x:,.2f}"


def clamp_day(year, month, day):
    return min(day, calendar.monthrange(year, month)[1])


def next_due(due_day, today):
    """Next occurrence of due_day on or after today."""
    if due_day is None:
        return None
    d = dt.date(today.year, today.month, clamp_day(today.year, today.month, due_day))
    if d >= today:
        return d
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return dt.date(y, m, clamp_day(y, m, due_day))


def next_unpaid_due(loan, today):
    """Next due date the loan still owes. paid_through settles a cycle; the
    calendar alone does not, or the 7 AM check nags for a bill already paid."""
    d = next_due(loan.get("due_day"), today)
    through = loan.get("paid_through")
    if d is None or not through:
        return d
    through = dt.date.fromisoformat(through)
    while d <= through:
        y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        d = dt.date(y, m, clamp_day(y, m, loan["due_day"]))
    return d


def last_statement(statement_day, today):
    """Most recent statement date on or before today."""
    d = dt.date(today.year, today.month, clamp_day(today.year, today.month, statement_day))
    if d <= today:
        return d
    y, m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    return dt.date(y, m, clamp_day(y, m, statement_day))


def assess(card, today):
    outstanding = round(card["billed_due"] - card.get("paid_this_cycle", 0), 2)
    min_left = round(max(0.0, card["minimum"] - card.get("paid_this_cycle", 0)), 2)
    due = next_due(card.get("due_day"), today)
    days = (due - today).days if due else None
    stale = False
    if card.get("billed_as_of"):
        as_of = dt.date.fromisoformat(card["billed_as_of"])
        stale = last_statement(card["statement_day"], today) > as_of
    return {
        "card": card,
        "outstanding": outstanding,
        "min_left": min_left,
        "due": due,
        "days": days,
        "stale": stale,
        "settled": outstanding <= 0.005,
    }


def assess_loan(loan, today):
    """Loans are fixed amortisations: one amount, one due day, no minimum."""
    outstanding = round(loan["monthly"] - loan.get("paid_this_cycle", 0), 2)
    due = next_unpaid_due(loan, today)
    return {
        "loan": loan,
        "outstanding": outstanding,
        "due": due,
        "days": (due - today).days if due else None,
        "settled": outstanding <= 0.005,
    }


def loan_alert(a, window):
    if a["settled"] or a["days"] is None:
        return False
    return a["days"] <= window


def funding_line(held, amount):
    """One line on whether the envelope already covers this bill."""
    if held <= 0.005:
        return None
    if held + 0.005 >= amount:
        return "<i>\u2705 funded from envelope</i>"
    return f"<i>\U0001f7e1 {peso(held)} of {peso(amount)} saved</i>"


def loan_block(a, show_when=False, held=0.0):
    lo = a["loan"]
    L = [f"<b>{lo['name']}</b>"]
    if show_when and a["due"]:
        if a["days"] == 0:
            when = "TODAY"
        elif a["days"] == 1:
            when = "tomorrow"
        elif a["days"] < 0:
            when = f"{abs(a['days'])} days OVERDUE"
        else:
            when = f"in {a['days']} days"
        L.append(f"<i>{a['due']:%a %-d %b} · {when}</i>")
    nth = lo["payments_made"] + 1
    term = lo.get("term_months")
    stage = f"payment {nth} of {term}" if term else f"payment {nth}"
    L.append(f"<b>{peso(a['outstanding'])}</b>   <i>{stage}</i>")
    fl = funding_line(held, a["outstanding"])
    if fl:
        L.append(fl)
    return "\n".join(L)


def needs_alert(a, window):
    if a["stale"]:
        return True
    if a["settled"] or a["days"] is None:
        return False
    return a["days"] <= window


def short_name(full):
    """'UnionBank Gold Visa ****1234' -> ('Bank Gold Visa', '1234')"""
    bank, _, last4 = full.partition("****")
    bank = bank.strip()
    drops = (" Platinum", " Mastercard", " Credit Card", " Bankard", " JCB Gold", " Flex Visa")
    for d in drops:
        bank = bank.replace(d, "")
    return bank.strip(), last4.strip()


def card_block(r, show_when=False, held=0.0):
    bank, last4 = short_name(r["card"]["name"])
    L = [f"<b>{bank}</b> ··{last4}"]
    if show_when and r["due"]:
        when = "tomorrow" if r["days"] == 1 else f"in {r['days']} days"
        L.append(f"<i>{r['due']:%a %-d %b} · {when}</i>")
    line = f"<b>{peso(r['outstanding'])}</b>"
    if r["min_left"] > 0.005:
        line += f"   <i>min {peso(r['min_left'])}</i>"
    L.append(line)
    fl = funding_line(held, r["min_left"])
    if fl:
        L.append(fl)
    return "\n".join(L)


def build_message(rows, loan_rows, state, today, full=False):
    window = state.get("alert_window_days", 7)
    alloc = state.get("envelope", {}).get("allocations", {})
    alerts = [r for r in rows if needs_alert(r, window)]
    alerts.sort(key=lambda r: (r["days"] is None, r["days"] if r["days"] is not None else 99))

    urgent = [r for r in alerts if not r["settled"] and r["days"] is not None and r["days"] <= 0]
    soon = [r for r in alerts if not r["settled"] and r["days"] is not None and 0 < r["days"] <= window]
    stale = [r for r in alerts if r["stale"]]

    loans_due = [a for a in loan_rows if loan_alert(a, window)]
    loans_due.sort(key=lambda a: a["days"])

    heading = "💳 Credit cards" + (" &amp; loans" if loan_rows else "")
    L = [f"<b>{heading}</b>  <i>{today:%a %-d %b}</i>"]

    if urgent:
        L.append("")
        L.append("<b>🔴 DUE TODAY</b>")
        for r in urgent:
            L.append("")
            L.append(card_block(r, held=alloc.get(r["card"]["id"], 0.0)))

    if soon:
        L.append("")
        L.append(f"<b>🟠 NEXT {window} DAYS</b>")
        for r in soon:
            L.append("")
            L.append(card_block(r, show_when=True,
                                held=alloc.get(r["card"]["id"], 0.0)))

    if loans_due:
        L.append("")
        L.append("<b>🏦 LOANS</b>")
        for a in loans_due:
            L.append("")
            L.append(loan_block(a, show_when=True,
                                held=alloc.get(a["loan"]["id"], 0.0)))
        L.append("")
        L.append("<i>fixed amortisation — missing one is a default, not a late fee</i>")

    if stale:
        L.append("")
        names = ", ".join(short_name(r["card"]["name"])[1] for r in stale)
        L.append(f"<b>📄 New statement due</b> — ··{names}")
        L.append("<i>send it over and I'll roll the month</i>")

    live = [r for r in rows if not r["settled"]]
    total_out = sum(r["outstanding"] for r in live)
    total_min = sum(r["min_left"] for r in live)
    L.append("")
    L.append("──────────────────")
    L.append(f"Cards owing <b>{peso(total_out)}</b>   <i>min {peso(total_min)}</i>")

    env_bal = state.get("envelope", {}).get("balance", 0.0)
    if env_bal > 0.005:
        L.append(f"Envelope held <b>{peso(env_bal)}</b>")

    live_loans = [a for a in loan_rows if not a["settled"]]
    if live_loans:
        L.append(f"Loans this month <b>{peso(sum(a['outstanding'] for a in live_loans))}</b>")

    if full:
        L.append(f"To clear all cards: <b>{peso(sum(r['card']['total_payoff'] for r in rows))}</b>")
        for a in loan_rows:
            lo = a["loan"]
            L.append(f"{lo['name']}: <b>{peso(lo['remaining_total'])}</b> "
                     f"<i>over {lo['payments_left']} payments</i>")
        act = [r for r in (urgent + soon) if r["outstanding"] > 0.005]
        if len(act) > 1:
            L.append("")
            L.append("<b>Order</b>")
            for i, r in enumerate(sorted(act, key=lambda x: x["card"]["pay_order"]), 1):
                L.append(f"{i}. {short_name(r['card']['name'])[0]} — {peso(r['outstanding'])}")
        for r in act:
            if r["card"].get("warning"):
                L.append("")
                L.append(f"⚠️ <i>{r['card']['warning']}</i>")

    return "\n".join(L)


def send(text, chat_id):
    token = None
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                token = line.split("=", 1)[1].strip()
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("no TELEGRAM_BOT_TOKEN found in %s" % ENV)
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    dry = "--dry-run" in sys.argv
    force = "--force" in sys.argv
    full = "--full" in sys.argv
    today = dt.date.today()
    if "--date" in sys.argv:                       # for testing
        today = dt.date.fromisoformat(sys.argv[sys.argv.index("--date") + 1])

    state = json.loads(STATE.read_text())
    rows = [assess(c, today) for c in state["cards"]]
    loan_rows = [assess_loan(l, today) for l in state.get("loans", [])
                 if not (l.get("payments_left") is not None
                         and l["payments_left"] <= 0)]
    window = state.get("alert_window_days", 7)

    quiet = (not any(needs_alert(r, window) for r in rows)
             and not any(loan_alert(a, window) for a in loan_rows))
    if quiet and not force:
        print(f"[{today}] nothing due within {window} days — staying quiet")
        return

    msg = build_message(rows, loan_rows, state, today, full=full)
    if dry:
        print(msg)
        return
    res = send(msg, state["telegram_chat_id"])
    print(f"[{today}] sent ok={res.get('ok')}")


if __name__ == "__main__":
    main()
