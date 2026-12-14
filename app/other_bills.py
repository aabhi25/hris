"""Bills made by hand, not from payroll (one-off services, fees, supplies).

They share the invoice number series with the payroll invoices (prefix/FY/number), so GST
invoice numbers stay continuous and unique across both kinds.
"""
from __future__ import annotations

import re

from .util import fy_label, fy_of, parse_date, xround

GST_RATES = [0.18, 0.12, 0.05, 0.28, 0.0]


def state_code_of(gstin: str | None, given: str | None = None) -> str:
    """The bill-to state code: as typed, else the first two digits of the GSTIN."""
    s = str(given or "").strip()
    if s:
        return s.lstrip("0") or "0"
    g = (gstin or "").strip()
    return g[:2].lstrip("0") if len(g) >= 2 and g[:2].isdigit() else ""


def num(v):
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return None


def clean_lines(descs, sacs, qtys, units, rates, amounts) -> tuple[list[dict], list[str]]:
    """Line items from the form's parallel lists. amount = qty x rate when both are given."""
    lines, problems = [], []
    for i, desc in enumerate(descs):
        desc = " ".join((desc or "").split())
        qty, rate, amount = num(_at(qtys, i)), num(_at(rates, i)), num(_at(amounts, i))
        if not desc and qty is None and rate is None and amount is None:
            continue                                   # empty row
        if qty is not None and rate is not None:
            amount = xround(qty * rate, 2)
        if not desc:
            problems.append(f"Line {len(lines) + 1}: write what the charge is for.")
        if amount is None:
            problems.append(f"Line {len(lines) + 1}: enter an amount, or a quantity and rate.")
            amount = 0
        lines.append(dict(description=desc, sac=(_at(sacs, i) or "").strip() or None, qty=qty,
                          unit=(_at(units, i) or "").strip() or None, rate=rate, amount=amount))
    if not lines:
        problems.append("Add at least one line.")
    return lines, problems


def _at(seq, i):
    return seq[i] if i < len(seq) else None


def totals(bill: dict, lines: list, settings: dict) -> dict:
    taxable = xround(sum(float(ln["amount"] or 0) for ln in lines), 2)
    rate = float(bill.get("gst_rate") or 0)
    ours = str(settings.get("state_code") or "").strip().lstrip("0")
    theirs = state_code_of(bill.get("bill_to_gstin"), bill.get("bill_to_state_code"))
    same_state = not theirs or theirs == ours          # no state given: treated as within the state
    cgst = sgst = igst = 0.0
    if same_state:
        cgst = sgst = xround(taxable * rate / 2, 2)
    else:
        igst = xround(taxable * rate, 2)
    gst = cgst + sgst + igst
    total = xround(taxable + gst)
    return dict(taxable=taxable, gst_rate=rate, same_state=same_state, cgst=cgst, sgst=sgst, igst=igst, gst=gst,
                total=total, round_off=xround(total - taxable - gst, 2), state_code=theirs)


def next_invoice_no(con, settings: dict, when: str) -> str:
    """Next number in the shared series for the financial year of `when` (a date or month)."""
    d = parse_date(when)
    fy = fy_label(fy_of(d.isoformat() if d else when))
    prefix = f"{settings.get('invoice_prefix') or 'INV'}/{fy}/"
    n = 0
    for table in ("invoices", "other_bills"):
        for r in con.execute(f"SELECT invoice_no FROM {table} WHERE invoice_no LIKE ?", (prefix + "%",)):
            tail = r["invoice_no"][len(prefix):]
            if tail.isdigit():
                n = max(n, int(tail))
    return f"{prefix}{n + 1}"


def number_taken(con, invoice_no: str, other_bill_id: int | None = None, payroll_key=None) -> bool:
    """True if the number is already on another invoice of either kind."""
    if not invoice_no:
        return False
    q = "SELECT 1 FROM invoices WHERE invoice_no = ?"
    p = [invoice_no]
    if payroll_key:
        q += " AND NOT (client_id = ? AND month = ?)"
        p += list(payroll_key)
    if con.execute(q, p).fetchone():
        return True
    q = "SELECT 1 FROM other_bills WHERE invoice_no = ?"
    p = [invoice_no]
    if other_bill_id:
        q += " AND id <> ?"
        p.append(other_bill_id)
    return con.execute(q, p).fetchone() is not None


def load(con, bid: int):
    b = con.execute("SELECT b.*, c.name client_name FROM other_bills b LEFT JOIN clients c ON c.id = b.client_id "
                    "WHERE b.id = ?", (bid,)).fetchone()
    if not b:
        return None, []
    lines = [dict(r) for r in con.execute("SELECT * FROM other_bill_lines WHERE bill_id = ? ORDER BY sort, id", (bid,))]
    return dict(b), lines


def fy_list(con, fy: int, client_id=None, settings=None) -> list[dict]:
    """Bills dated in the financial year (undated drafts are listed too), with their totals."""
    start, end = f"{fy}-04-01", f"{fy + 1}-03-31"
    sql = ("SELECT b.*, c.name client_name FROM other_bills b LEFT JOIN clients c ON c.id = b.client_id "
           "WHERE ((b.invoice_date BETWEEN ? AND ?) OR b.invoice_date IS NULL OR b.invoice_date = '')")
    p = [start, end]
    if client_id:
        sql += " AND (b.client_id = ? OR b.client_id IS NULL)"
        p.append(client_id)
    out = []
    for b in con.execute(sql + " ORDER BY COALESCE(b.invoice_date, '9999'), b.id", p).fetchall():
        b = dict(b)
        lines = [dict(r) for r in con.execute("SELECT amount FROM other_bill_lines WHERE bill_id = ?", (b["id"],))]
        b["t"] = totals(b, lines, settings or {})
        b["outstanding"] = (b["t"]["total"] - (b["tds"] or 0) - (b["amount_received"] or 0)) if b["invoice_no"] else None
        out.append(b)
    return out


def valid_gstin(g: str) -> bool:
    return bool(re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]", (g or "").strip().upper()))
