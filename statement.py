#!/usr/bin/env python3
"""Take a new statement of account and roll the month forward.

    python3 statement.py soa.txt              parse and show the diff
    pbpaste | python3 statement.py            parse from the clipboard
    python3 statement.py soa.txt --apply      write it
    python3 statement.py soa.txt --set minimum=1234.56 --apply

Parses what the banks print reliably, advances every installment plan by one
stage, re-derives the remaining principal, and shows a before/after diff. Nothing
is written without --apply, and any field can be corrected with --set.
"""
import datetime as dt
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from instl import advance, amortising, card_unbilled, card_rebatable

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "cards.json"
PESO = "₱"
MONTHS = {m.lower(): i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
LONG = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], 1)}


def peso(x):
    return "—" if x is None else f"{PESO}{x:,.2f}"


def num(s):
    if s is None:
        return None
    s = s.replace(",", "").replace(PESO, "").strip()
    return round(float(s), 2)


def grab(text, *patterns, cast=num):
    for p in patterns:
        m = re.search(p, text, re.I)
        if m:
            try:
                return cast(m.group(1))
            except (ValueError, AttributeError):
                continue
    return None


def parse_date(s):
    if not s:
        return None
    s = s.strip().rstrip(",")
    for pat, order in (
        (r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", "mdy"),      # August 20, 2026 / AUG 05 2026
        (r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", "dmy"),        # 12 AUG 2026
        (r"(\d{2})/(\d{2})/(\d{2,4})", "mdy_num"),            # 08/12/26
    ):
        m = re.match(pat, s)
        if not m:
            continue
        try:
            if order == "mdy":
                mon = MONTHS.get(m.group(1)[:3].lower()) or LONG.get(m.group(1).lower())
                return dt.date(int(m.group(3)), mon, int(m.group(2)))
            if order == "dmy":
                mon = MONTHS.get(m.group(2)[:3].lower()) or LONG.get(m.group(2).lower())
                return dt.date(int(m.group(3)), mon, int(m.group(1)))
            y = int(m.group(3))
            return dt.date(y + 2000 if y < 100 else y, int(m.group(1)), int(m.group(2)))
        except (TypeError, ValueError):
            continue
    return None


def detect(text, state, hint=None):
    if hint:
        n = hint.lower()
        for c in state["cards"]:
            if n == c["id"] or n in [a.lower() for a in c["aliases"]]:
                return c
    for c in state["cards"]:
        last4 = re.search(r"(\d{4})$", c["id"]).group(1)
        if re.search(r"[*x\s-]" + last4 + r"\b", text) or last4 in text:
            return c
    for c in state["cards"]:
        for a in c["aliases"]:
            if len(a) > 4 and a.lower() in text.lower():
                return c
    return None


def parse(text, card):
    """Everything the statement tells us. None means 'not found — ask'."""
    out = {}
    out["total_due"] = grab(
        text,
        r"Total Amount Due:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})",
        r"Total Statement Balance:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})",
        r"TOTAL BALANCE DUE:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})",
        r"TOTAL AMOUNT DUE:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})")
    out["minimum"] = grab(
        text,
        r"Minimum Amount Due:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})",
        r"Minimum Payment Due:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})",
        r"MINIMUM (?:AMOUNT|PAYMENT) DUE:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})")
    out["statement_date"] = grab(
        text,
        r"(?:Cut-off\s+)?Statement Date:?\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4})",
        r"(?:Cut-off\s+)?Statement Date:?\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})",
        r"CUT-OFF STATEMENT DATE\s*.*?(\d{1,2}\s+[A-Za-z]+\s+\d{4})",
        cast=parse_date)
    out["due_date"] = grab(
        text,
        r"(?:Payment\s+)?Due Date:?\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4})",
        r"(?:Payment\s+)?Due Date:?\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})",
        r"PAYMENT DUE DATE\s*.*?(\d{1,2}\s+[A-Za-z]+\s+\d{4})",
        cast=parse_date)
    out["available_credit"] = grab(
        text, r"Available Credit Limit:?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})")

    # UnionBank prints a principal and an interest line per plan — enough to
    # recover the whole loan. Nothing else does.
    splits = {}
    for kind in ("Principal", "Interest"):
        for m in re.finditer(
                r"Instalment\s+" + kind + r"\s*\((\d+)/(\d+)\)\s*\[(\d+)"
                r"[^\]]*\]?\s*(?:PHP|P)?\s*([\d,]+\.\d{2})", text, re.I):
            stage, of, ref, amt = int(m.group(1)), int(m.group(2)), m.group(3), num(m.group(4))
            splits.setdefault(ref, {"stage": stage, "of": of})[kind.lower()] = amt
    out["splits"] = splits

    # Security Bank prints unbilled installment totals outright.
    unb = [num(m.group(1)) for m in re.finditer(
        r"^\s*(?:\d+\s+\d{2}/\d{2}/\d{4}\s+)?([\d,]+\.\d{2})\s+SB APP", text, re.M)]
    if not unb:
        unb = [num(m.group(2)) for m in re.finditer(
            r"Months Remaining[^\n]*\n?.*?(\d+)\s+\d{2}/\d{2}/\d{4}\s+([\d,]+\.\d{2})", text)]
    out["unbilled_rows"] = unb
    return out


def diff_row(label, old, new, money=True):
    f = peso if money else (lambda x: str(x) if x is not None else "—")
    if new is None:
        return f"    {label:26} {f(old):>14}   \033[33m(not parsed)\033[0m"
    if (isinstance(new, float) and isinstance(old, float) and abs(new - old) < 0.005) or new == old:
        return f"    {label:26} {f(old):>14}   (unchanged)"
    return f"  → {label:26} {f(old):>14} → {f(new):>14}"


def main():
    args = sys.argv[1:]
    apply_ = "--apply" in args
    args = [a for a in args if a != "--apply"]
    overrides = {}
    while "--set" in args:
        i = args.index("--set")
        k, _, v = args[i + 1].partition("=")
        overrides[k.strip()] = v.strip()
        del args[i:i + 2]
    hint = None
    if "--card" in args:
        i = args.index("--card")
        hint = args[i + 1]
        del args[i:i + 2]

    paths = [a for a in args if not a.startswith("-")]
    text = pathlib.Path(paths[0]).read_text() if paths else sys.stdin.read()
    if not text.strip():
        raise SystemExit("No statement text given. Pipe it in or pass a file.")

    state = json.loads(STATE.read_text())
    card = detect(text, state, hint)
    if not card:
        raise SystemExit("Could not tell which card this is. Re-run with --card <alias>.")

    p = parse(text, card)
    for k, v in overrides.items():
        p[k] = parse_date(v) if k.endswith("_date") else num(v)

    print(f"\n\033[1m{card['name']}\033[0m")
    print(f"  parsed from {paths[0] if paths else 'stdin'}\n")

    missing = [k for k in ("total_due", "minimum", "statement_date") if p.get(k) is None]

    # A statement already absorbed must never advance the plans a second time.
    stale_feed = False
    if p["statement_date"] and card.get("billed_as_of"):
        if p["statement_date"] <= dt.date.fromisoformat(card["billed_as_of"]):
            stale_feed = True
            print("  \033[36mThis statement is dated {} and the card already holds {}.\033[0m"
                  .format(p["statement_date"], card["billed_as_of"]))
            print("  Checking it against stored state instead of rolling the month forward.\n")

    print("  \033[1mStatement\033[0m")
    print(diff_row("Total amount due", card["billed_due"], p["total_due"]))
    print(diff_row("Minimum due", card["minimum"], p["minimum"]))
    print(diff_row("Statement date", card["billed_as_of"],
                   p["statement_date"].isoformat() if p["statement_date"] else None, money=False))
    if p["due_date"]:
        print(diff_row("Due day", card["due_day"], p["due_date"].day, money=False))
    if p["available_credit"] is not None:
        exact = round(card["credit_limit"] - p["available_credit"], 2)
        print(diff_row("Total exposure (exact)", card["total_payoff"], exact))

    # ---- installments -----------------------------------------------------
    print("\n  \033[1mInstallments\033[0m")
    new_plans, freshly_derived = [], 0
    for plan in card.get("installments", []):
        s = p["splits"].get(plan.get("ref"))
        if stale_feed and not s:
            new_plans.append(dict(plan))
            print(f"    = {plan.get('ref','?'):14} {plan['stage']:02d}/{plan['of']}"
                  f"        held   {peso(plan.get('remaining', plan.get('billed_left', 0.0))):>12}")
            continue
        if s and "principal" in s and "interest" in s:
            np = dict(plan, stage=s["stage"], of=s["of"], principal=s["principal"],
                      interest=s["interest"])
            np.update(amortising(s["principal"], s["interest"], s["stage"], s["of"]))
            freshly_derived += 1
            mark = "✓"
        else:
            np = advance(plan)
            mark = "~"
        new_plans.append(np)
        old_r = plan.get("remaining", plan.get("billed_left", 0.0))
        new_r = np.get("remaining", np.get("billed_left", 0.0))
        label = plan.get("ref", "?")
        print(f"    {mark} {label:14} {plan['stage']:02d}/{plan['of']} → "
              f"{np['stage']:02d}/{np['of']}   {peso(old_r):>12} → {peso(new_r):>12}")
    if card.get("installments"):
        print(f"\n    ✓ = re-derived from a fresh principal/interest split "
              f"({freshly_derived} of {len(card['installments'])})")
        print("    ~ = stepped forward one period at the known rate")

    tmp = dict(card, installments=new_plans)
    old_unb = card.get("unbilled_exact", card_unbilled(card))
    new_unb = old_unb if stale_feed else card_unbilled(tmp)
    if p["available_credit"] is not None:
        new_unb = round(card["credit_limit"] - p["available_credit"] - (p["total_due"] or 0), 2)
        tmp["unbilled_exact"] = new_unb
    elif "unbilled_exact" in card:
        tmp["unbilled_exact"] = new_unb

    print("\n  \033[1mCard totals\033[0m")
    print(diff_row("Unbilled installments", old_unb, new_unb))
    new_payoff = (card["total_payoff"] if stale_feed
                  else round((p["total_due"] or card["billed_due"]) + new_unb, 2))
    capped = False
    if not card.get("payoff_exact") and new_payoff > card["credit_limit"]:
        new_payoff, capped = float(card["credit_limit"]), True
    print(diff_row("Total to clear this card", card["total_payoff"], new_payoff))
    if capped:
        print(f"    {'':26} {'':>14}   capped at the credit limit; the")
        print(f"    {'':26} {'':>14}   derived sum overshoots by ~1.5%")
    reb = card_rebatable(tmp)
    if reb:
        print(f"    {'Rebatable if pre-terminated':26} {peso(reb):>14}   ask the bank")

    if missing:
        print(f"\n  \033[33m⚠ could not parse: {', '.join(missing)}\033[0m")
        print("    correct with --set, e.g. --set total_due=12345.67")

    if stale_feed:
        print("\n  \033[36mNothing to roll forward — this month is already recorded.\033[0m\n")
        return
    if not apply_:
        print("\n  Nothing written. Re-run with --apply to commit.\n")
        return
    if missing:
        raise SystemExit("\n  Refusing to write with unparsed fields. Supply them with --set.\n")

    # ---- write ------------------------------------------------------------
    card["billed_due"] = p["total_due"]
    card["minimum"] = p["minimum"]
    card["billed_as_of"] = p["statement_date"].isoformat()
    card["paid_this_cycle"] = 0
    if p["due_date"]:
        card["due_day"] = p["due_date"].day
    card["installments"] = new_plans
    card["total_payoff"] = new_payoff
    if "unbilled_exact" in tmp:
        card["unbilled_exact"] = tmp["unbilled_exact"]
    state["updated"] = dt.date.today().isoformat()
    STATE.write_text(json.dumps(state, indent=2) + "\n")

    archive = pathlib.Path.home() / "Documents" / "credit-cards" / "statements"
    archive.mkdir(parents=True, exist_ok=True)
    dest = archive / f"{card['id']}-{card['billed_as_of']}.txt"
    dest.write_text(text)

    hist = pathlib.Path(state["brain"]) / "wiki" / "payment-history.md"
    if hist.exists():
        t = hist.read_text()
        row = "| {} | {} | — | New statement | Billed {:,.2f}, min {:,.2f}, cycle reset. |".format(
            card["billed_as_of"], card["name"], card["billed_due"], card["minimum"])
        marker = "\n\n## What each payment actually bought"
        if marker in t:
            hist.write_text(t.replace(marker, "\n" + row + marker, 1))

    print(f"\n  \033[32m✓ Written.\033[0m cards.json updated, statement archived to")
    print(f"    {dest}")
    print(f"\n  Now update the brain page: wiki/card-{card['id'].split('-')[-1]}… "
          f"(as_of {card['billed_as_of']})\n")


if __name__ == "__main__":
    main()
