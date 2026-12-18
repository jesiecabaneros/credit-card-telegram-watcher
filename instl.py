#!/usr/bin/env python3
"""Installment maths shared by statement.py and pay.py.

Three plan types behave differently and must never be mixed up:

  amortising  level payment, interest on a declining balance. UnionBank prints a
              principal and an interest line per plan, which is enough to recover
              the whole loan.
  add_on      flat interest on the original principal every month. Security Bank
              Ready Cash "1% 12 MOS". Remaining PRINCIPAL is less than the
              remaining BILLED amount, and the difference is rebatable.
  zero_pct    no interest; the monthly amount is pure principal. RCBC UnliPay.
  unknown     monthly amortisation visible, composition not printed. EastWest.
"""
import math


def solve_rate(interest, payment, k):
    """Monthly rate implied by one period's interest/payment split.

    From I/P = 1 - (1+r)^-k, where k is payments remaining INCLUDING this one.
    """
    if k <= 1 or payment <= 0 or interest <= 0:
        return 0.0
    ratio = interest / payment
    if ratio >= 1.0:
        return 0.0
    return math.expm1(-math.log(1.0 - ratio) / k)


def amortising(principal, interest, stage, of):
    """Balance after this period's payment, from a printed principal/interest split."""
    payment = principal + interest
    k = of - stage + 1                      # payments left including this one
    r = solve_rate(interest, payment, k)
    if r <= 0:
        return {"rate_pct": 0.0, "remaining": round(max(0.0, payment * (of - stage)), 2),
                "payments_left": of - stage, "monthly": round(payment, 2)}
    before = interest / r
    return {
        "rate_pct": round(r * 100, 4),
        "remaining": round(max(0.0, before - principal), 2),
        "payments_left": of - stage,
        "monthly": round(payment, 2),
    }


def advance(plan, principal=None, interest=None):
    """Roll a plan forward one statement. Re-derives from a fresh split if given."""
    p = dict(plan)
    p["stage"] = min(p["stage"] + 1, p["of"])
    left = p["of"] - p["stage"]
    kind = p.get("type", "amortising")

    if kind == "amortising":
        if principal is not None and interest is not None:
            p["principal"], p["interest"] = principal, interest
            p.update(amortising(principal, interest, p["stage"], p["of"]))
        else:
            # no fresh split: step the balance down by one period at the known rate
            r = p.get("rate_pct", 0.0) / 100.0
            m = p.get("monthly", 0.0)
            bal = p.get("remaining", 0.0)
            paid_principal = m - bal * r
            p["remaining"] = round(max(0.0, bal - paid_principal), 2)
            p["payments_left"] = left
    elif kind == "add_on":
        p["principal_left"] = round(max(0.0, p.get("principal_left", 0) - p.get("principal_pm", 0)), 2)
        p["billed_left"] = round(max(0.0, p.get("billed_left", 0) - p.get("monthly", 0)), 2)
        p["payments_left"] = left
    elif kind == "zero_pct":
        p["remaining"] = round(max(0.0, p.get("monthly", 0) * left), 2)
        p["payments_left"] = left
    else:                                    # unknown
        p["payments_left"] = left
    return p


def card_unbilled(card):
    """Total still owed behind a card, outside its billed balance."""
    total = 0.0
    for p in card.get("installments", []):
        k = p.get("type", "amortising")
        if k == "add_on":
            total += p.get("billed_left", 0.0)
        elif k == "unknown":
            total += p.get("remaining", 0.0)
        else:
            total += p.get("remaining", 0.0)
    return round(total, 2)


def card_rebatable(card):
    """Unearned interest an add-on plan may rebate on pre-termination."""
    return round(sum(p.get("billed_left", 0.0) - p.get("principal_left", 0.0)
                     for p in card.get("installments", [])
                     if p.get("type") == "add_on"), 2)
