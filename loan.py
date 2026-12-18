#!/usr/bin/env python3
"""Add and edit loans by chat.

    python3 loan.py add "Car Loan" --monthly 15000 --due-day 5 --left 24
    python3 loan.py add "BPI Salary Loan" --monthly 10k --due-day 15 --left 20 \
                       --term 24 --lender BPI --alias bpi --alias salary
    python3 loan.py list
    python3 loan.py set car --due-day 7
    python3 loan.py remove car

Anything you do not know is recorded as a known gap rather than guessed. The
remaining total is always the sum of the payments left - never a payoff figure,
because unearned interest is not knowable from an amortisation alone.
"""
import datetime as dt
import re
import sys

import state as S


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "loan"


def auto_aliases(name):
    """Useful short handles so 'car' finds 'Car Loan'."""
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]
    out = []
    for w in words:
        if w not in ("loan", "the", "my", "a") and len(w) > 2:
            out.append(w)
    return out or words


def show(lo):
    left = lo.get("payments_left")
    term = lo.get("term_months")
    made = lo.get("payments_made", 0)
    print(f"\n{lo['name']}")
    print(f"  {S.peso(lo['monthly'])} on the {lo['due_day']}"
          if lo.get("due_day") else f"  {S.peso(lo['monthly'])}  due day UNKNOWN")
    if left is not None:
        of = f" of {term}" if term else ""
        print(f"  payment {made + 1}{of} · {left} left")
        print(f"  {S.peso(lo['remaining_total'])} still to pay"
              "   (sum of payments, NOT a payoff)")
    print(f"  aliases: {', '.join(lo['aliases'])}")
    if lo.get("unknowns"):
        print(f"  ⚠ unknown: {', '.join(lo['unknowns'])}")


def cmd_list(st):
    loans = st.get("loans", [])
    if not loans:
        print("No loans tracked yet.")
        return
    total = 0.0
    done = []
    for lo in loans:
        if S.retired(lo):
            done.append(lo["name"])
            continue
        show(lo)
        total += lo["monthly"]
    print(f"\n{'-' * 46}\nFixed loan cost per month: {S.peso(total)}")
    if done:
        print(f"Finished (kept for the record): {', '.join(done)}")


def take(args, flag, cast=str, many=False):
    """Pull --flag value (repeatable when many) out of args, in place."""
    out = []
    while flag in args:
        i = args.index(flag)
        if i + 1 >= len(args):
            raise SystemExit(f"{flag} needs a value")
        out.append(cast(args[i + 1]))
        del args[i:i + 2]
    if many:
        return out
    return out[0] if out else None


def cmd_add(st, args):
    if not args or args[0].startswith("--"):
        raise SystemExit('Give the loan a name: loan.py add "Car Loan" --monthly 15000 ...')
    name = args.pop(0)

    monthly = take(args, "--monthly", S.parse_amount)
    due_day = take(args, "--due-day", int)
    left = take(args, "--left", int)
    term = take(args, "--term", int)
    made = take(args, "--made", int)
    lender = take(args, "--lender")
    hotline = take(args, "--hotline")
    aliases = take(args, "--alias", str, many=True)
    if args:
        raise SystemExit(f"Unrecognised: {' '.join(args)}")

    if monthly is None:
        raise SystemExit("--monthly is required. Everything else can come later.")

    loan_id = slugify(name)
    st.setdefault("loans", [])
    pool = S.accounts(st)
    if any(a["id"] == loan_id for a in pool):
        raise SystemExit(f"'{loan_id}' already exists. Use: loan.py set {loan_id} --due-day N")

    aliases = aliases or auto_aliases(name)
    clash = {a.lower() for a in aliases} & {
        al.lower() for acct in pool for al in acct["aliases"]}
    if clash:
        raise SystemExit(f"Alias already used by another account: {', '.join(sorted(clash))}. "
                         "Pass --alias to pick different ones.")

    if made is None and left is not None and term:
        made = term - left
    if left is None and term and made is not None:
        left = term - made

    unknowns = []
    for label, val in (("due day", due_day), ("payments left", left),
                       ("total term", term), ("lender", lender),
                       ("interest rate", None), ("outstanding principal", None)):
        if val is None:
            unknowns.append(label)

    lo = {
        "id": loan_id,
        "name": name,
        "aliases": aliases,
        "kind": "loan",
        "monthly": monthly,
        "due_day": due_day,
        "term_months": term,
        "payments_made": made or 0,
        "payments_left": left,
        "remaining_total": round(monthly * left, 2) if left is not None else None,
        "paid_this_cycle": 0,
        "as_of": dt.date.today().isoformat(),
        "fixed_obligation": True,
        "warning": ("Fixed amortisation - missing one is a loan arrear, not a card "
                    "late fee. Remaining total is the sum of payments left, NOT a "
                    "payoff: early settlement needs a quote from the lender."),
        "unknowns": unknowns,
    }
    if lender:
        lo["lender"] = lender
    if hotline:
        lo["hotline"] = hotline

    st["loans"].append(lo)
    st["updated"] = dt.date.today().isoformat()
    S.save(st)
    print(f"Added {name}.")
    show(lo)
    flags = {"due day": "--due-day N", "payments left": "--left N",
             "total term": "--term N", "lender": "--lender NAME"}
    fixable = [flags[u] for u in unknowns if u in flags]
    if fixable:
        print("\nFill the gaps any time:  loan.py set %s %s"
              % (aliases[0], " ".join(fixable)))
    rest = [u for u in unknowns if u not in flags]
    if rest:
        print("Only the lender can tell you: %s" % ", ".join(rest))


def cmd_set(st, args):
    if not args:
        raise SystemExit("Which loan? loan.py set car --due-day 5")
    lo = S.find(st, args.pop(0))
    if lo.get("kind") != "loan":
        raise SystemExit(f"{lo['name']} is a card, not a loan. Use statement.py for cards.")

    changed = []
    for flag, key, cast in (("--monthly", "monthly", S.parse_amount),
                            ("--due-day", "due_day", int),
                            ("--left", "payments_left", int),
                            ("--term", "term_months", int),
                            ("--made", "payments_made", int),
                            ("--lender", "lender", str),
                            ("--hotline", "hotline", str)):
        v = take(args, flag, cast)
        if v is not None:
            lo[key] = v
            changed.append(key.replace("_", " "))
    aliases = take(args, "--alias", str, many=True)
    if aliases:
        lo["aliases"] = aliases
        changed.append("aliases")
    if args:
        raise SystemExit(f"Unrecognised: {' '.join(args)}")
    if not changed:
        raise SystemExit("Nothing to change.")

    if lo.get("term_months") and lo.get("payments_left") is not None:
        lo["payments_made"] = lo["term_months"] - lo["payments_left"]
    if lo.get("payments_left") is not None:
        lo["remaining_total"] = round(lo["monthly"] * lo["payments_left"], 2)

    known = {"due day": lo.get("due_day"), "payments left": lo.get("payments_left"),
             "total term": lo.get("term_months"), "lender": lo.get("lender")}
    lo["unknowns"] = [k for k, v in known.items() if v is None] + \
                     [u for u in lo.get("unknowns", [])
                      if u in ("interest rate", "outstanding principal",
                               "disbursement date", "account number",
                               "early-settlement fee")]
    st["updated"] = dt.date.today().isoformat()
    S.save(st)
    print(f"Updated {lo['name']}: {', '.join(changed)}.")
    show(lo)


def cmd_remove(st, args):
    if not args:
        raise SystemExit("Which loan? loan.py remove car")
    lo = S.find(st, args[0])
    if lo.get("kind") != "loan":
        raise SystemExit(f"{lo['name']} is a card. This only removes loans.")
    st["loans"] = [x for x in st["loans"] if x["id"] != lo["id"]]
    S.envelope(st)["allocations"].pop(lo["id"], None)
    st["updated"] = dt.date.today().isoformat()
    S.save(st)
    print(f"Removed {lo['name']}. Its envelope allocation was released.")


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return
    st = S.load()
    cmd, rest = args[0], args[1:]
    if cmd == "list":
        cmd_list(st)
    elif cmd == "add":
        cmd_add(st, rest)
    elif cmd == "set":
        cmd_set(st, rest)
    elif cmd in ("remove", "rm", "delete"):
        cmd_remove(st, rest)
    else:
        raise SystemExit(f"Unknown command {cmd!r}. Try: add, set, list, remove")


if __name__ == "__main__":
    main()
