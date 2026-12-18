#!/usr/bin/env python3
"""Weekly salary briefing: what to pay now, what to set aside for what's coming.

    python3 week.py salary set --amount 20000 --day fri
    python3 week.py salary-in                 pay landed, brief me
    python3 week.py salary-in 18000           a short week
    python3 week.py --status                  envelope without recording anything
    python3 week.py salary-in --dry-run       print, do not touch state or send
    python3 week.py salary-in --send          push the brief to Telegram

The envelope is a sinking fund. Every bill due in the next 35 days is divided by
the number of paydays left before it falls due, so the 1st of the month is
funded across the four weeks in front of it rather than out of one packet.

Cards are funded at the MINIMUM, never the full billed balance - settlement rule
one is never miss a minimum, and weekly cash cannot clear billed. Surplus is
pointed at the lowest pay_order card instead, which is where it earns most.
"""
import datetime as dt
import sys

import state as S

LOOKAHEAD_DAYS = 35


def paydays_from(today, weekday, count=8):
    """The payday on/after today, then weekly. today counts when it is payday."""
    if weekday is None:
        return [today + dt.timedelta(days=7 * i) for i in range(count)]
    shift = (weekday - today.weekday()) % 7
    first = today + dt.timedelta(days=shift)
    return [first + dt.timedelta(days=7 * i) for i in range(count)]


def obligations(st, today):
    """Everything payable with a date: cards at minimum, loans in full."""
    out = []
    for c in st["cards"]:
        paid = round(c.get("paid_this_cycle", 0), 2)
        amt = round(max(0.0, c["minimum"] - paid), 2)
        billed = round(max(0.0, c["billed_due"] - paid), 2)
        settled = None
        if paid > 0.005 and c["minimum"] > 0.005 and amt <= 0.005:
            settled = S.next_due(c.get("due_day"), today)
        out.append({"id": c["id"], "name": c["name"], "kind": "card",
                    "amount": amt, "billed": billed, "paid": paid,
                    "settled_due": settled,
                    "due": S.next_due(c.get("due_day"), today),
                    "pay_order": c.get("pay_order", 99)})
    for lo in S.live_loans(st):
        paid = round(lo.get("paid_this_cycle", 0), 2)
        amt = round(max(0.0, lo["monthly"] - paid), 2)
        through = lo.get("paid_through")
        out.append({"id": lo["id"], "name": lo["name"], "kind": "loan",
                    "amount": amt, "billed": amt,
                    "paid": round(lo["monthly"], 2) if through else paid,
                    "settled_due": dt.date.fromisoformat(through) if through else None,
                    "due": S.next_unpaid_due(lo, today),
                    "pay_order": 0})
    return out


def plan(st, today):
    """Split obligations into pay-now and save-for, and size each weekly slice."""
    inc = S.income(st)
    alloc = S.envelope(st).get("allocations", {})
    pds = paydays_from(today, inc.get("payday_weekday"))
    next_payday = next((p for p in pds if p > today), today + dt.timedelta(days=7))
    horizon = today + dt.timedelta(days=LOOKAHEAD_DAYS)

    pay_now, save_for, undated, settled = [], [], [], []
    week_start = next_payday - dt.timedelta(days=7)
    for ob in obligations(st, today):
        # A cycle settled inside this pay week is shown as paid rather than
        # silently vanishing off the list.
        sd = ob.get("settled_due")
        if sd and week_start <= sd < next_payday:
            settled.append(ob)
        if ob["amount"] <= 0.005:
            continue
        if ob["due"] is None:
            undated.append(ob)
        elif ob["due"] < next_payday:
            ob["held"] = round(min(alloc.get(ob["id"], 0.0), ob["amount"]), 2)
            ob["from_pay"] = round(ob["amount"] - ob["held"], 2)
            pay_now.append(ob)
        elif ob["due"] <= horizon:
            held = round(alloc.get(ob["id"], 0.0), 2)
            need = round(max(0.0, ob["amount"] - held), 2)
            avail = [p for p in pds if p < ob["due"]]
            n = max(1, len(avail))
            ob["held"] = held
            ob["paydays_left"] = n
            ob["slice"] = round(need / n, 2)
            ob["funded"] = need <= 0.005
            save_for.append(ob)

    pay_now.sort(key=lambda o: o["due"])
    save_for.sort(key=lambda o: o["due"])
    settled.sort(key=lambda o: o["settled_due"])
    return {"pay_now": pay_now, "save_for": save_for, "undated": undated,
            "settled": settled, "next_payday": next_payday, "today": today}


def totals(p, amount):
    pay_total = round(sum(o["from_pay"] for o in p["pay_now"]), 2)
    set_aside = round(sum(o["slice"] for o in p["save_for"] if not o["funded"]), 2)
    return pay_total, set_aside, round(amount - pay_total - set_aside, 2)


def brief(st, p, amount, html=False):
    env = S.envelope(st)
    bold = (lambda s: "<b>%s</b>" % s) if html else (lambda s: s)
    ital = (lambda s: "<i>%s</i>" % s) if html else (lambda s: s)

    pay_total, set_aside, free = totals(p, amount)
    today_s = format(p["today"], "%a %-d %b")
    next_s = format(p["next_payday"], "%a %-d %b")

    L = [bold("💰 Salary in") + "  " + ital(today_s),
         ital("%s · next pay %s" % (S.peso(amount), next_s))]

    last = S.income(st).get("last_confirmed")
    if last:
        gap = (p["today"] - dt.date.fromisoformat(last)).days
        if gap > 8:
            L.append(ital("⏳ %d days since the last one — %d days late"
                          % (gap, gap - 7)))
        elif gap < 6:
            L.append(ital("⏳ only %d days since the last one" % gap))

    if p["pay_now"]:
        L.append("")
        L.append(bold("🔴 PAY NOW — before " + format(p["next_payday"], "%-d %b")))
        for o in p["pay_now"]:
            due_s = format(o["due"], "%a %-d %b")
            L.append("")
            L.append(o["name"])
            L.append("  " + bold(S.peso(o["amount"])) + "  " + ital(due_s))
            if o["held"] > 0.005:
                L.append("  " + ital(S.peso(o["held"]) + " already in the envelope"))
        L.append("")
        L.append("  " + bold("from this pay: " + S.peso(pay_total)))

    if p.get("settled"):
        L.append("")
        L.append(bold("✅ ALREADY PAID — nothing to do"))
        for o in p["settled"]:
            due_s = format(o["settled_due"], "%a %-d %b")
            L.append("  " + o["name"] + " — "
                     + ital(S.peso(o["paid"]) + " paid, was due " + due_s))

    if p["save_for"]:
        L.append("")
        L.append(bold("🏦 SET ASIDE " + S.peso(set_aside)))
        for o in p["save_for"]:
            due_s = format(o["due"], "%-d %b")
            if o["funded"]:
                L.append("  ✅ " + o["name"] + " — "
                         + ital("fully funded, due " + due_s))
            else:
                n = o["paydays_left"]
                detail = "%s due %s · over %d pay%s" % (
                    S.peso(o["amount"]), due_s, n, "" if n == 1 else "s")
                L.append("  " + S.peso(o["slice"]) + "  " + o["name"])
                L.append("     " + ital(detail))

    L.append("")
    L.append("──────────────────")
    released = round(sum(o["held"] for o in p["pay_now"]), 2)
    after = round(env.get("balance", 0.0) + set_aside - released, 2)
    L.append("Envelope after this week  " + bold(S.peso(after)))
    if free >= 0:
        L.append("Free to spend  " + bold(S.peso(free)))
    else:
        L.append(bold("⚠️ SHORT BY " + S.peso(abs(free))))
        L.append(ital("This pay cannot cover both. Something has to give."))

    if p["undated"]:
        names = ", ".join(o["name"] for o in p["undated"])
        L.append("")
        L.append(ital("📅 no due date on file: " + names))

    if free > 0:
        live = [o for o in obligations(st, p["today"])
                if o["kind"] == "card" and o["billed"] > 0.005]
        if live:
            t = sorted(live, key=lambda o: o["pay_order"])[0]
            L.append("")
            L.append(ital("Spare cash? %s is first in the payoff order (%s billed)."
                          % (t["name"], S.peso(t["billed"]))))
    return "\n".join(L)


def cmd_salary_set(st, args):
    inc = S.income(st)
    if "--amount" in args:
        inc["weekly_amount"] = S.parse_amount(args[args.index("--amount") + 1])
    if "--day" in args:
        inc["payday_weekday"] = S.parse_weekday(args[args.index("--day") + 1])
    S.save(st)
    wd = inc.get("payday_weekday")
    amt = S.peso(inc["weekly_amount"]) if inc.get("weekly_amount") else "unset"
    day = S.weekday_name(wd) if wd is not None else "unset"
    print("Weekly pay: %s every %s" % (amt, day))


def record(st, p, amount, today):
    """Move this week's slices into the envelope and release what was spent."""
    env = S.envelope(st)
    inc = S.income(st)
    for o in p["save_for"]:
        if not o["funded"]:
            env["allocations"][o["id"]] = round(
                env["allocations"].get(o["id"], 0.0) + o["slice"], 2)
    for o in p["pay_now"]:
        if o["held"] > 0.005:
            left = round(env["allocations"].get(o["id"], 0.0) - o["held"], 2)
            if left > 0.005:
                env["allocations"][o["id"]] = left
            else:
                env["allocations"].pop(o["id"], None)
    env["balance"] = round(sum(env["allocations"].values()), 2)
    env["updated"] = today.isoformat()
    inc["last_confirmed"] = today.isoformat()
    inc.setdefault("history", []).append(
        {"date": today.isoformat(), "amount": amount})
    st["updated"] = today.isoformat()
    S.save(st)


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    send_it = "--send" in argv
    argv = [a for a in argv if a not in ("--dry-run", "--send")]

    today = dt.date.today()
    if "--date" in argv:
        i = argv.index("--date")
        today = dt.date.fromisoformat(argv[i + 1])
        del argv[i:i + 2]

    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return

    st = S.load()
    if argv[:2] == ["salary", "set"]:
        return cmd_salary_set(st, argv[2:])

    if argv[0] not in ("salary-in", "--status", "status"):
        raise SystemExit("Unknown command %r. Try: salary-in, --status, salary set"
                         % argv[0])

    inc = S.income(st)
    amount = inc.get("weekly_amount")
    if len(argv) > 1 and not argv[1].startswith("--"):
        amount = S.parse_amount(argv[1])
    if amount is None:
        raise SystemExit("No weekly pay on file. Run:\n"
                         "  python3 week.py salary set --amount 20000 --day fri")

    p = plan(st, today)
    msg = brief(st, p, amount, html=send_it)

    if argv[0] in ("--status", "status") or dry:
        print(msg)
        return

    record(st, p, amount, today)
    print(msg)
    if send_it:
        import due_check
        due_check.send(msg, st["telegram_chat_id"])
        print("\n[sent to Telegram]")


if __name__ == "__main__":
    main()
