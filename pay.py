#!/usr/bin/env python3
"""Record a credit-card or loan payment.

    python3 pay.py 1234 5000             record a payment
    python3 pay.py visa 2500 --date 2026-08-26
    python3 pay.py "personal loan" 3000.00
    python3 pay.py loan1 1500 --covers 2026-09-04   name the installment it settles
    python3 pay.py gold 25000.00 --settle    clear a card against its payoff quote
    python3 pay.py --status              show every card without changing anything

Updates cards.json, appends to the brain's payment history, and reports what the
payment actually bought — including the average-daily-balance interest a partial
payment leaves behind, which is not 3% of the residual.
"""
import calendar
import datetime as dt
import json
import pathlib
import sys

import state as S

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "cards.json"
PESO = "₱"


def peso(x):
    return f"{PESO}{x:,.2f}"


def clamp(y, m, d):
    return min(d, calendar.monthrange(y, m)[1])


def accounts(state):
    """Cards and loans together — both are payable, both are matched by alias."""
    return state["cards"] + state.get("loans", [])


def find(state, needle):
    n = needle.lower().strip()
    pool = accounts(state)
    hits = [c for c in pool
            if n == c["id"] or n in [a.lower() for a in c["aliases"]]]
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
    s = s.lower().replace(",", "").replace(PESO, "").replace("php", "").strip()
    mult = 1
    if s.endswith("k"):
        mult, s = 1000, s[:-1]
    return round(float(s) * mult, 2)


def adb_interest(card, paid, on_date):
    """Average-daily-balance interest estimate for a partial payment."""
    sd = card["statement_day"]
    y, m = (on_date.year, on_date.month)
    start = dt.date(y, m, clamp(y, m, sd))
    if start > on_date:
        y2, m2 = (y - 1, 12) if m == 1 else (y, m - 1)
        start = dt.date(y2, m2, clamp(y2, m2, sd))
    ny, nm = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    end = dt.date(ny, nm, clamp(ny, nm, sd))
    cycle = (end - start).days
    before = max(1, (on_date - start).days)
    after = max(0, cycle - before)
    full = card["billed_due"]
    resid = full - paid
    adb = (full * before + resid * after) / cycle
    rate = card.get("interest_monthly_pct", 3.0) / 100.0
    return adb * rate, adb, cycle


def status(state):
    print(f"{'Card':42} {'Owing':>13} {'Min left':>11}")
    print("-" * 68)
    tot = totmin = 0.0
    for c in state["cards"]:
        out = round(c["billed_due"] - c.get("paid_this_cycle", 0), 2)
        ml = round(max(0.0, c["minimum"] - c.get("paid_this_cycle", 0)), 2)
        tot += max(0.0, out)
        totmin += ml
        print(f"{c['name']:42} {peso(max(0.0,out)):>13} {peso(ml):>11}")
    print("-" * 68)
    print(f"{'TOTAL BILLED':42} {peso(tot):>13} {peso(totmin):>11}")
    print(f"{'TO WIPE EVERY CARD':42} {peso(sum(c['total_payoff'] for c in state['cards'])):>13}")

    for lo in state.get("loans", []):
        due = round(lo["monthly"] - lo.get("paid_this_cycle", 0), 2)
        print()
        print(f"{lo['name']:42} {peso(max(0.0, due)):>13}"
              f"  due the {lo['due_day']}")
        if lo.get("term_months") is None or lo.get("payments_left") is None:
            print(f"{'  payment %d - term unknown' % (lo['payments_made'] + 1):42}"
                  f" {'?':>13}  ask the lender how many are left")
            continue
        print(f"{'  payment %d of %d' % (lo['payments_made'] + 1, lo['term_months']):42}"
              f" {peso(lo['remaining_total']):>13}  left over {lo['payments_left']} payments")


def log_to_brain(state, on, name, paid, covered, effect):
    hist = pathlib.Path(state["brain"]) / "wiki" / "payment-history.md"
    if not hist.exists():
        return None
    t = hist.read_text()
    row = "| {} | {} | {:,.2f} | {} | {} |".format(on.isoformat(), name, paid, covered, effect)
    marker = "\n\n## What each payment actually bought"
    if marker not in t:
        return None
    hist.write_text(t.replace(marker, "\n" + row + marker, 1))
    return hist


def mark_cycles_paid(loan, whole, on, covers=None):
    """Flag the installments this payment settles, so the briefings stop asking.

    paid_this_cycle cannot carry the flag: it is spent the moment a whole
    amortisation lands and payments_made ticks over, which left the loan looking
    unpaid again the next morning. paid_through is the due date of the last
    installment settled, and it survives.
    """
    due_day = loan.get("due_day")
    if whole < 1 or due_day is None:
        return None
    d = covers or S.cycle_paid(due_day, on)
    prev = loan.get("paid_through")
    if prev and not covers:
        prev = dt.date.fromisoformat(prev)
        if prev >= d:                      # this cycle was already settled
            d = S.add_month(prev, due_day)
    for _ in range(whole - 1):             # one payment, one cycle forward
        d = S.add_month(d, due_day)
    loan["paid_through"] = d.isoformat()
    return d


def settle_card(state, card, paid, on):
    """Clear a card outright against a payoff quote — billed, unbilled and plans.

    A settlement is not a big payment. The billed figure on file is usually a
    stale statement, so running one through the ordinary path books the
    difference as imaginary credit and leaves ten dead installment plans
    standing. Only a quoted payoff can be settled: a payoff that was estimated
    rather than quoted is not a number to close a card on.
    """
    quote = card.get("total_payoff")
    if not card.get("payoff_exact"):
        raise SystemExit(
            f"{card['name']}'s payoff of {peso(quote)} is an estimate, not a quote.\n"
            "Settlement needs a figure from the bank — unearned interest cannot be\n"
            "derived here. Call for a settlement quote, then record it.")
    short = round(quote - paid, 2)
    if short > 0.005:
        raise SystemExit(
            f"{peso(paid)} is {peso(short)} short of the {peso(quote)} payoff quoted for\n"
            f"{card['name']}. A part payment is not a settlement — record it without\n"
            "--settle, or check the amount.")

    over = round(paid - quote, 2)
    plans = len(card.get("installments", []))
    hotline = card.get("hotline", "the bank")

    print(f"\nSettled {card['name']} in full on {on:%d %b %Y} for {peso(paid)}\n")
    print(f"  ✅ Card CLEARED against the {peso(quote)} payoff quote"
          f"{f' — {peso(over)} over, sitting as credit' if over > 0.005 else ''}.")
    if plans:
        print(f"     All {plans} installment plans closed with it.")
    print(f"     Confirm with {hotline} that the card reads zero, that every plan is")
    print("     terminated with no pre-termination fee, and that no residual interest")
    print("     posts on the next statement.")

    card["billed_due"] = 0.0
    card["minimum"] = 0.0
    card["paid_this_cycle"] = 0.0
    card["total_payoff"] = 0.0
    card["installments"] = []
    if "unbilled_exact" in card:
        card["unbilled_exact"] = 0.0
    card["billed_as_of"] = on.isoformat()
    card["pay_order"] = 99
    card["payoff_source"] = (
        f"Settled in full {on.isoformat()} for {paid:,.2f} (reported by owner). "
        f"Supersedes: {card.get('payoff_source', 'no earlier source recorded')}")
    card["warning"] = (
        f"SETTLED {on.isoformat()} for {paid:,.2f}"
        + (f" - all {plans} installment plans closed with it." if plans else ".")
        + f" Confirm with {hotline} that the card reads zero, that every plan is"
        " terminated with no pre-termination fee, and that no residual interest"
        " posts on the next statement.")
    state["updated"] = on.isoformat()

    S.save(state)
    covered = "Full settlement against {:,.2f} payoff quote".format(quote)
    effect = ("Card cleared"
              + (f", {plans} plans closed" if plans else "")
              + (f", {over:,.2f} credit." if over > 0.005 else "."))
    hist = log_to_brain(state, on, card["name"], paid, covered, effect)
    if hist:
        print(f"\n  Written to {hist}")
    print()
    status(state)
    print()


def pay_loan(state, loan, paid, on, covers=None):
    """A loan payment is a whole amortisation or a shortfall — no minimum, no interest maths."""
    loan["paid_this_cycle"] = round(loan.get("paid_this_cycle", 0) + paid, 2)
    banked = loan["paid_this_cycle"]
    short = round(loan["monthly"] - banked, 2)

    print(f"\nRecorded {peso(paid)} to {loan['name']} on {on:%d %b %Y}\n")

    if short > 0.005:
        print(f"  \U0001f534 SHORT by {peso(short)} of the {peso(loan['monthly'])} amortisation.")
        print("     A loan arrear is a default, not a card late fee. Pay the rest before the due date.")
        covered = "Part of {:,.2f} amortisation".format(loan["monthly"])
        effect = "Short {:,.2f}.".format(short)
    else:
        whole = int(banked // loan["monthly"])
        loan["payments_made"] += whole
        term = loan.get("term_months")
        if term:
            loan["payments_left"] = max(0, term - loan["payments_made"])
            loan["remaining_total"] = round(loan["monthly"] * loan["payments_left"], 2)
        else:                              # term unknown — never guess one
            loan["payments_left"] = None
            loan["remaining_total"] = None
        loan["paid_this_cycle"] = round(banked - whole * loan["monthly"], 2)
        nth = loan["payments_made"]
        through = mark_cycles_paid(loan, whole, on, covers)
        if term:
            print(f"  ✅ Payment {nth} of {term} made.")
            print(f"     {loan['payments_left']} left — {peso(loan['remaining_total'])} in future payments.")
        else:
            print(f"  ✅ Payment {nth} made.")
            print("     Term is unknown, so payments left and remaining total stay a")
            print("     known gap — ask the lender for the term to close it.")
        if through:
            print(f"     Covers the {through:%-d %b} installment — it drops out of the")
            print(f"     weekly brief and the 7 AM check until {S.add_month(through, loan['due_day']):%-d %b}.")
            print(f"     Wrong cycle? Re-run with --covers YYYY-MM-DD.")
        if loan["paid_this_cycle"] > 0.005:
            print(f"     {peso(loan['paid_this_cycle'])} carried toward the next one.")
        if term:
            covered = "Amortisation {} of {}".format(nth, term)
            effect = "{} payments left, {:,.2f}.".format(loan["payments_left"], loan["remaining_total"])
        else:
            covered = "Amortisation {} (term unknown)".format(nth)
            effect = "Term unknown - payments left not derivable."

    loan["as_of"] = on.isoformat()
    state["updated"] = on.isoformat()

    if loan.get("warning"):
        print(f"\n  Note: {loan['warning']}")

    S.save(state)
    hist = log_to_brain(state, on, loan["name"], paid, covered, effect)
    if hist:
        print(f"\n  Written to {hist}")
    print()
    status(state)
    print()


def main():
    args = [a for a in sys.argv[1:]]
    state = json.loads(STATE.read_text())

    if not args or args[0] in ("--status", "-s"):
        status(state)
        return

    on = dt.date.today()
    if "--date" in args:
        i = args.index("--date")
        on = dt.date.fromisoformat(args[i + 1])
        del args[i:i + 2]

    settle = "--settle" in args
    if settle:
        args.remove("--settle")

    covers = None
    if "--covers" in args:
        i = args.index("--covers")
        covers = dt.date.fromisoformat(args[i + 1])
        del args[i:i + 2]

    if len(args) < 2:
        raise SystemExit(__doc__)

    card = find(state, args[0])
    paid = parse_amount(args[1])

    if card.get("kind") == "loan":
        if settle:
            raise SystemExit(
                f"{card['name']} is a loan — its remaining total is the sum of the\n"
                "payments left, never a payoff. Early settlement needs a quote from the\n"
                "lender, so there is nothing here to settle against.")
        pay_loan(state, card, paid, on, covers)
        return
    if covers:
        raise SystemExit("--covers is for loan installments, not cards.")
    if settle:
        settle_card(state, card, paid, on)
        return

    already = card.get("paid_this_cycle", 0)
    card["paid_this_cycle"] = round(already + paid, 2)
    total_paid = card["paid_this_cycle"]
    resid = round(card["billed_due"] - total_paid, 2)
    min_left = round(max(0.0, card["minimum"] - total_paid), 2)
    card["total_payoff"] = round(max(0.0, card["total_payoff"] - paid), 2)
    state["updated"] = on.isoformat()

    print(f"\nRecorded {peso(paid)} to {card['name']} on {on:%d %b %Y}\n")

    if total_paid >= card["billed_due"] - 0.005:
        over = round(total_paid - card["billed_due"], 2)
        print(f"  ✅ Billed balance CLEARED{f' — {peso(over)} in credit' if over > 0 else ''}.")
        print("     Grace period preserved. Installments behind the card are untouched.")
    elif total_paid >= card["minimum"] - 0.005:
        interest, adb, cycle = adb_interest(card, total_paid, on)
        print(f"  ✅ Minimum of {peso(card['minimum'])} met — no late fee.")
        print(f"  ⚠️  Residual {peso(resid)} carries over.")
        print(f"     Interest is on average daily balance ({peso(adb)} over {cycle} days),")
        print(f"     so expect ~{peso(interest)} next statement — not 3% of the residual.")
        print(f"     Grace period is gone until this card is back to zero. Do not spend on it.")
    else:
        print(f"  \U0001f534 BELOW MINIMUM — {peso(min_left)} short of {peso(card['minimum'])}.")
        print("     A late fee is coming. Pay the shortfall before the due date.")

    if card.get("warning"):
        print(f"\n  Note: {card['warning']}")

    S.save(state)

    # append to the brain's payment history
    hist = pathlib.Path(state["brain"]) / "wiki" / "payment-history.md"
    if hist.exists():
        t = hist.read_text()
        cleared = resid <= 0.005
        covered = "Full billed balance" if cleared else "Part of {:,.2f}".format(card["billed_due"])
        effect = "Cleared." if cleared else "Residual {:,.2f} carried.".format(resid)
        row = "| {} | {} | {:,.2f} | {} | {} |".format(
            on.isoformat(), card["name"], paid, covered, effect)
        marker = "\n\n## What each payment actually bought"
        if marker in t:
            t = t.replace(marker, "\n" + row + marker, 1)
            hist.write_text(t)
            print(f"\n  Written to {hist}")

    print()
    status(state)
    print()


if __name__ == "__main__":
    main()
