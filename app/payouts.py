"""Shared payment tracking for bank advices (bonus and monthly salary).

Each amount owed moves through:
    Pending   -> nothing paid yet, not in an open bank advice
    In advice -> sent to the bank in an advice that is not yet marked paid
    Part paid -> something paid, a balance is still due
    Paid      -> paid in full (any amount above what was owed shows as excess)
Only Pending and Part paid amounts can go into a new bank advice, so nobody is paid twice.
"""
from __future__ import annotations

import io

from .util import parse_date

MODES = ["Bank", "Cheque", "Cash"]
ADVICE_HEADS = ["AMOUNT", "DEBIT A/C", "IFSC CODE", "BENIFICIARY BANK A/C NO", "TYPE", "NAME OF THE BENEFICIARIES",
                "PLACE", "SCHEME", "SR NO"]


def settle(due: float, payments: list[dict], advice: dict | None, payable: bool = True,
           not_payable: str = "Not eligible") -> dict:
    """paid, balance, excess, status and can_advise for one amount owed."""
    paid = round(sum(p["amount"] for p in payments), 2)
    gap = round((due if payable else 0) - paid, 2)
    balance = gap if gap >= 1 else 0          # paise left by an unrounded payment count as paid
    excess = -gap if gap <= -1 else 0
    if not payable:
        status = not_payable
    elif advice:
        status = "In advice"
    elif due and balance == 0:
        status = "Paid"
    elif paid > 0:
        status = "Part paid"
    else:
        status = "Pending"
    return dict(paid=paid, balance=balance, excess=excess, status=status,
                can_advise=status in ("Pending", "Part paid") and balance > 0)


def sheet_name(pay_date: str, label: str) -> str:
    """Like the bank files: '4 NOV 26(ASS)'."""
    d = parse_date(pay_date)
    return (f"{d.day} {d:%b %y}".upper() + f"({label})")[:31] if d else (label or "Advice")[:31]


def advice_xlsx(sheet: str, advice: dict, lines: list[dict], adv_type: str, scheme: str) -> bytes:
    """The bank's upload format: one row per worker."""
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(sheet)
    b = wb.add_format({"bold": True})
    t = wb.add_format({"num_format": "@"})
    for j, h in enumerate(ADVICE_HEADS):
        ws.write(0, j, h, b)
    for i, ln in enumerate(lines, 1):
        ws.write_number(i, 0, ln["amount"])
        ws.write_string(i, 1, advice.get("debit_account") or "", t)
        ws.write_string(i, 2, ln["ifsc"] or "", t)
        ws.write_string(i, 3, ln["bank_account"] or "", t)
        ws.write_string(i, 4, adv_type or "", t)
        ws.write_string(i, 5, (ln["name"] or "").upper(), t)
        ws.write_string(i, 6, advice.get("place") or "", t)
        ws.write_string(i, 7, scheme or "", t)
        ws.write_number(i, 8, ln["sr"] or i)
    for j, w in enumerate([10, 18, 15, 22, 6, 28, 12, 9, 7]):
        ws.set_column(j, j, w)
    wb.close()
    return buf.getvalue()
