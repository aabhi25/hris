"""Monthly salary payments: who has been paid their net pay for a month, and bank advices for the rest.

The amount owed is the worker's net pay for the month from the payroll. A bank advice can only take
workers of a locked month (the frozen figures), and only those still to be paid: Pending or Part paid.
See payouts.py for the statuses.
"""
from __future__ import annotations

from .payouts import settle, sheet_name, advice_xlsx as _advice_xlsx
from .payroll import lock_info, month_rows
from .util import parse_date

STATUSES = ["Pending", "In advice", "Part paid", "Paid", "Nothing to pay"]


def rows(con, month: str, client_id: int | None) -> list[dict]:
    """Every worker in the month's payroll with what is owed, what has been paid and their status."""
    prs = month_rows(con, month, client_id)
    locked = {cid: bool(lock_info(con, month, cid)) for cid in {p.client_id for p in prs} if cid}
    ids = [p.worker_id for p in prs]
    pays, advice, bank = {}, {}, {}
    if ids:
        q = ",".join("?" * len(ids))
        for p in con.execute(f"SELECT * FROM salary_payments WHERE month = ? AND worker_id IN ({q}) "
                             "ORDER BY paid_on, id", [month, *ids]):
            pays.setdefault(p["worker_id"], []).append(dict(p))
        for a in con.execute(f"SELECT ar.worker_id, ar.amount, a.id advice_id, a.pay_date FROM salary_advice_rows ar "
                             f"JOIN salary_advices a ON a.id = ar.advice_id WHERE a.status = 'Open' AND ar.month = ? "
                             f"AND ar.worker_id IN ({q})", [month, *ids]):
            advice[a["worker_id"]] = dict(a)
        for w in con.execute(f"SELECT id, bank_account, ifsc, dol FROM workers WHERE id IN ({q})", ids):
            bank[w["id"]] = w
    out = []
    for i, p in enumerate(prs, 1):
        due = p.net if p.net and p.net > 0 else 0
        w = bank.get(p.worker_id)
        r = dict(sr=i, worker_id=p.worker_id, code=p.code, name=p.sheet_name or p.name, client_id=p.client_id,
                 client_name=p.client_name, days=p.total_days, gross=p.gross, deductions=p.total_deduction,
                 net=p.net, due=due, payments=pays.get(p.worker_id, []), advice=advice.get(p.worker_id),
                 locked=locked.get(p.client_id, False),
                 account=((w["bank_account"] if w else "") or "").strip(),
                 bank_ifsc=((w["ifsc"] if w else "") or "").strip().upper(), left=w["dol"] if w else None)
        r.update(settle(due, r["payments"], r["advice"], payable=due > 0, not_payable="Nothing to pay"))
        r["has_bank"] = bool(r["account"] and r["bank_ifsc"])
        r["to_pay"] = r["can_advise"]                       # still owed
        r["can_advise"] = r["can_advise"] and r["locked"]   # only frozen figures go to the bank
        out.append(r)
    return out


def summary(rows_: list[dict]) -> dict:
    owed = [r for r in rows_ if r["due"]]
    s = dict(workers=len(rows_), owed_n=len(owed), due=sum(r["due"] for r in owed),
             paid=sum(min(r["paid"], r["due"]) for r in rows_), paid_n=sum(1 for r in rows_ if r["status"] == "Paid"),
             pending=sum(r["balance"] for r in rows_ if r["to_pay"]), pending_n=sum(1 for r in rows_ if r["to_pay"]),
             in_advice=sum(r["advice"]["amount"] for r in rows_ if r["advice"]),
             in_advice_n=sum(1 for r in rows_ if r["advice"]),
             excess=sum(r["excess"] for r in rows_), excess_n=sum(1 for r in rows_ if r["excess"]),
             unlocked_n=sum(1 for r in rows_ if r["to_pay"] and not r["locked"]),
             no_bank_n=sum(1 for r in rows_ if r["can_advise"] and not r["has_bank"]))
    s["counts"] = {st: sum(1 for r in rows_ if r["status"] == st) for st in STATUSES}
    return s


def advice_label(month: str) -> str:
    d = parse_date(month)
    return f"{d:%b-%y} SAL".upper() if d else "SALARY"


def advice_xlsx(advice: dict, lines: list[dict], adv_type: str, scheme: str) -> bytes:
    return _advice_xlsx(sheet_name(advice["pay_date"], advice_label(advice["month"])), advice, lines, adv_type,
                        scheme)
