"""Bonus (Payment of Bonus Act): the yearly bonus register, bank advices and payments.

The calculation is the bonus sheet's, column for column:
    days for each month April..March -> TOTAL (Apr-Sep) + Total (Oct-Mar) = G.TOTAL
    WAGES  = ROUND(rate / 26 x G.TOTAL, 0)
    Bonus  = WAGES x 8.33%            (the bonus % is set per register)
    Paid   = the bonus rounded to the rupee
A worker with fewer days in the year than the register's minimum (30 by default) is not eligible.

Each worker's payment status follows from what has been recorded against the row:
    Pending   -> nothing paid yet, not in an open bank advice
    In advice -> sent to the bank in an advice that is not yet marked paid
    Part paid -> something paid, a balance is still due
    Paid      -> paid in full (any amount above the bonus shows as excess)
Only Pending and Part paid workers can be put in a new bank advice, so nobody is paid twice.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re

from .payouts import MODES, settle, sheet_name, advice_xlsx as _advice_xlsx  # noqa: F401
from .util import clean_code, fy_label, fy_months, inr, month_label, parse_date, xround

MONTHS = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar"]
BASIS_DAYS = 26
STATUSES = ["Pending", "In advice", "Part paid", "Paid", "Not eligible"]
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
MANUAL_MODES = ["Cheque", "Cash"]          # bank payments come from the bank confirmation upload


def month_index(d: dt.date) -> int:
    """0 = April ... 11 = March."""
    return (d.month - 4) % 12


def days_list(raw) -> list[float]:
    try:
        v = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except ValueError:
        v = []
    out = [float(x or 0) for x in v[:12]]
    return out + [0.0] * (12 - len(out))


def calc(row: dict, reg: dict) -> dict:
    """The sheet's columns for one row."""
    days = days_list(row.get("days"))
    h1, h2 = sum(days[:6]), sum(days[6:])
    total = h1 + h2
    rate = float(row.get("rate") or 0)
    wages = xround(rate / BASIS_DAYS * total)
    bonus = round(wages * float(reg["bonus_rate"]), 4)
    override = row.get("eligible")
    eligible = override == "yes" or (override != "no" and total >= float(reg["min_days"] or 0) and wages > 0)
    return dict(days=days, h1=h1, h2=h2, total_days=total, wages=wages, bonus=bonus,
                due=xround(bonus) if eligible else 0, eligible=eligible, eligible_by_hand=override in ("yes", "no"))


def effective_bank(row: dict) -> tuple[str, str]:
    """(account, IFSC): the row's own details if typed, else the worker's."""
    acc = (row.get("bank_account") or "").strip() or (row.get("w_account") or "").strip()
    ifsc = (row.get("ifsc") or "").strip().upper() or (row.get("w_ifsc") or "").strip().upper()
    return acc, ifsc


def get_register(con, rid: int):
    r = con.execute("SELECT b.*, c.name client_name FROM bonus_registers b LEFT JOIN clients c ON c.id = b.client_id "
                    "WHERE b.id = ?", (rid,)).fetchone()
    return dict(r) if r else None


def rows_with_status(con, reg: dict) -> list[dict]:
    """Every row of the register with its calculation, payments and status."""
    rows = [dict(r) for r in con.execute(
        "SELECT r.*, w.bank_account w_account, w.ifsc w_ifsc, w.emp_id w_emp_id, w.dol w_dol "
        "FROM bonus_rows r LEFT JOIN workers w ON w.id = r.worker_id WHERE r.register_id = ? "
        "ORDER BY r.sr, r.id", (reg["id"],))]
    paid = {}
    for p in con.execute("SELECT p.id, p.row_id, p.amount, p.paid_on, p.mode, p.note FROM bonus_payments p "
                         "JOIN bonus_rows r ON r.id = p.row_id WHERE r.register_id = ? ORDER BY p.paid_on, p.id",
                         (reg["id"],)):
        paid.setdefault(p["row_id"], []).append(dict(p))
    open_adv = {r["row_id"]: dict(r) for r in con.execute(
        "SELECT ar.row_id, ar.amount, a.id advice_id, a.pay_date FROM bonus_advice_rows ar "
        "JOIN bonus_advices a ON a.id = ar.advice_id WHERE a.register_id = ? AND a.status = 'Open' AND ar.outcome IS NULL",
        (reg["id"],))}
    for r in rows:
        r.update(calc(r, reg))
        r["payments"] = paid.get(r["id"], [])
        r["advice"] = open_adv.get(r["id"])
        r.update(settle(r["due"], r["payments"], r["advice"], r["eligible"]))
        r["account"], r["bank_ifsc"] = effective_bank(r)
        r["has_bank"] = bool(r["account"] and r["bank_ifsc"])
    return rows


def summary(rows: list[dict]) -> dict:
    el = [r for r in rows if r["eligible"]]
    s = dict(rows=len(rows), eligible=len(el), not_eligible=len(rows) - len(el),
             due=sum(r["due"] for r in el), paid=sum(min(r["paid"], r["due"]) for r in rows),
             excess=sum(r["excess"] for r in rows), excess_n=sum(1 for r in rows if r["excess"]),
             pending=sum(r["balance"] for r in rows if r["can_advise"]),
             pending_n=sum(1 for r in rows if r["can_advise"]),
             in_advice=sum(r["advice"]["amount"] for r in rows if r["advice"]),
             in_advice_n=sum(1 for r in rows if r["advice"]),
             paid_n=sum(1 for r in rows if r["status"] == "Paid"),
             no_bank_n=sum(1 for r in rows if r["can_advise"] and not r["has_bank"]))
    s["counts"] = {st: sum(1 for r in rows if r["status"] == st) for st in STATUSES}
    return s


# ---------------------------------------------------------------- filling a register

def from_payroll(con, fy: int, client_id: int | None) -> dict:
    """{worker_id: {code, name, ..., rate, days[12]}} from the app's own payroll for the year."""
    from .payroll import month_rows
    out: dict[int, dict] = {}
    for i, m in enumerate(fy_months(fy)):
        for p in month_rows(con, m, client_id):
            if not p.total_days:
                continue
            r = out.setdefault(p.worker_id, dict(days=[0.0] * 12))
            r["days"][i] += p.total_days
            r.update(worker_id=p.worker_id, code=p.code, name=p.sheet_name or p.name, father_name=p.father_name,
                     designation=p.designation, department=p.client_department or p.department,
                     rate=p.basic_rate or r.get("rate") or 0, sort=(p.register_sr, p.code))
    return out


def payroll_months(con, fy: int, client_id: int | None) -> list[int]:
    """Indexes (0 = April) of the months that have attendance in the app."""
    have = {r["month"] for r in con.execute(
        "SELECT DISTINCT a.month FROM attendance a JOIN workers w ON w.id = a.worker_id WHERE a.month BETWEEN ? AND ?"
        + (" AND COALESCE(a.client_id, w.client_id) = ?" if client_id else ""),
        [f"{fy}-04-01", f"{fy + 1}-03-01"] + ([client_id] if client_id else []))}
    return [i for i, m in enumerate(fy_months(fy)) if m in have]


def fill_from_payroll(con, reg: dict) -> dict:
    """Days for the months the app has payroll for (other months are left as they are); new workers added."""
    data = from_payroll(con, reg["fy"], reg["client_id"])
    months = payroll_months(con, reg["fy"], reg["client_id"])
    existing = {r["worker_id"]: dict(r) for r in con.execute(
        "SELECT * FROM bonus_rows WHERE register_id = ? AND worker_id IS NOT NULL", (reg["id"],))}
    next_sr = (con.execute("SELECT MAX(sr) FROM bonus_rows WHERE register_id = ?", (reg["id"],)).fetchone()[0] or 0)
    updated = added = 0
    for wid, r in existing.items():
        days = days_list(r["days"])
        new = data.get(wid, {}).get("days", [0.0] * 12)
        merged = [new[i] if i in months else days[i] for i in range(12)]
        if merged != days or (not r["rate"] and data.get(wid, {}).get("rate")):
            con.execute("UPDATE bonus_rows SET days = ?, rate = CASE WHEN rate > 0 THEN rate ELSE ? END WHERE id = ?",
                        (json.dumps(merged), data.get(wid, {}).get("rate") or 0, r["id"]))
            updated += 1
    for wid, r in sorted(data.items(), key=lambda kv: kv[1]["sort"]):
        if wid in existing:
            continue
        next_sr += 1
        con.execute("INSERT INTO bonus_rows(register_id, sr, worker_id, code, name, father_name, designation, "
                    "department, rate, days) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (reg["id"], next_sr, wid, r["code"], r["name"], r["father_name"] or None, r["designation"] or None,
                     r["department"] or None, r["rate"], json.dumps(r["days"])))
        added += 1
    return dict(months=[MONTHS[i] for i in months], updated=updated, added=added)


# ---------------------------------------------------------------- reading the bonus sheet

def _text(v) -> str:
    return str(v).replace("\xa0", " ").strip() if v is not None else ""


def _num(v) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def parse_workbook(data: bytes) -> list[dict]:
    """Every bonus sheet in the workbook: {sheet, name, fy, rows: [...], payments...}.

    A bonus sheet has a header row with "Employee's Code" (or "Code"), "Name" and month columns headed
    "Days" under a date in the row above (any day of the month). Columns to the right of the Bonus
    column headed by a date are payments made on that date; a column headed "Extra paid" is a payment
    with no date.
    """
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    out = []
    for ws in wb.worksheets:
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
        sheet = _parse_sheet(ws.title, grid)
        if sheet:
            out.append(sheet)
    return out


def _parse_sheet(title: str, grid: list[list]) -> dict | None:
    h = None
    for i, row in enumerate(grid[:15]):
        texts = [_text(v).lower() for v in row]
        if any("code" in t for t in texts) and "name" in texts and sum(1 for t in texts if t == "days") >= 3:
            h = i
            break
    if h is None:
        return None
    head = grid[h]
    above = grid[h - 1] if h > 0 else [None] * len(head)
    above = above + [None] * (len(head) - len(above))
    col = {}
    for j, v in enumerate(head):
        t = _text(v).lower()
        if not t:
            continue
        if "code" in t and "code" not in col:
            col["code"] = j
        elif t in ("si. no.", "sl. no.", "s. no.", "sr", "sr no", "sr. no.", "si no", "sl no", "s.no.") and "sr" not in col:
            col["sr"] = j
        elif t == "name" and "name" not in col:
            col["name"] = j
        elif "father" in t and "father" not in col:
            col["father"] = j
        elif t.startswith("designation") and "designation" not in col:
            col["designation"] = j
        elif t.startswith("department") and "department" not in col:
            col["department"] = j
        elif t == "rate" and "rate" not in col:
            col["rate"] = j
        elif "ifsc" in t and "ifsc" not in col:
            col["ifsc"] = j
        elif ("a/c" in t or "account" in t) and "account" not in col:
            col["account"] = j
    if "name" not in col:
        return None
    month_cols, dates = {}, []
    for j, v in enumerate(head):
        d = parse_date(above[j]) if isinstance(above[j], (dt.date, dt.datetime)) else None
        if _text(v).lower() == "days" and d:
            month_cols.setdefault(month_index(d), j)
            dates.append(d)
    if not month_cols:
        return None
    fy = min(dates).year if min(dates).month >= 4 else min(dates).year - 1
    bonus_col = next((j for j, v in enumerate(above) if "bonus" in _text(v).lower()), None)
    pay_cols = []
    if bonus_col is not None:
        for j in range(bonus_col + 1, len(head)):
            v = head[j]
            d = parse_date(v) if isinstance(v, (dt.date, dt.datetime)) else None
            if d:
                pay_cols.append((j, d.isoformat(), None))
            elif "extra" in _text(v).lower():
                pay_cols.append((j, None, "Extra paid (from the bonus sheet)"))
    elig_col = bonus_col + 1 if bonus_col is not None and bonus_col + 1 < len(head) and not _text(head[bonus_col + 1]) else None
    rows = []
    for r in grid[h + 1:]:
        r = r + [None] * (len(head) - len(r))
        name = _text(r[col["name"]])
        code = clean_code(r[col["code"]]) if "code" in col else ""
        if not name and not code:
            break
        if not name:
            continue
        days = [0.0] * 12
        for i, j in month_cols.items():
            days[i] = _num(r[j]) or 0.0
        el = _text(r[elig_col]).lower() if elig_col is not None else ""
        pays = []
        for j, when, note in pay_cols:
            amt = _num(r[j])
            if amt:
                pays.append(dict(amount=round(amt, 2), paid_on=when, note=note))
        def cell(key):
            return r[col[key]] if key in col else None
        rows.append(dict(
            sr=int(_num(cell("sr")) or 0) or None, code=code, name=name,
            father_name=_text(cell("father")) or None, designation=_text(cell("designation")) or None,
            department=_text(cell("department")) or None, rate=_num(cell("rate")) or 0, days=days,
            eligible="no" if "not" in el else None, ifsc=_text(cell("ifsc")).upper() or None,
            account=clean_code(cell("account")) or None, payments=pays))
    _guess_bank_columns(grid, h, head, col, rows)
    name = re.sub(r"\s*bonus\s*$", "", title, flags=re.I).strip() or title
    return dict(sheet=title, name=name, fy=fy, rows=rows, months=sorted(month_cols))


def _guess_bank_columns(grid, h, head, col, rows):
    """Unlabelled bank columns (e.g. looked up from another file): a column of IFSC codes and the one before it."""
    if "ifsc" in col or not rows:
        return
    used = set(col.values())
    for j in range(len(head)):
        if j in used or _text(head[j]):
            continue
        vals = [_text(r[j]).upper() for r in grid[h + 1:h + 1 + len(rows)] if j < len(r) and _text(r[j])]
        if len(vals) >= max(1, len(rows) // 3) and sum(1 for v in vals if IFSC_RE.match(v)) >= len(vals) * 0.6:
            for i, r in enumerate(grid[h + 1:h + 1 + len(rows)]):
                ifsc = _text(r[j]).upper() if j < len(r) else ""
                acc = clean_code(r[j - 1]) if j > 0 and j - 1 < len(r) else ""
                if IFSC_RE.match(ifsc) and acc.isdigit():
                    rows[i]["ifsc"], rows[i]["account"] = ifsc, acc
            return


def parse_bank_lines(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Pasted lines of Code, Bank A/c no., IFSC (any order after the code; header lines are skipped)."""
    from .parsers import rows_from_text
    out, bad = [], []
    for cells in rows_from_text(text):
        cells = [clean_code(c) for c in cells if clean_code(c)]
        if not cells:
            continue
        code, rest = cells[0], cells[1:]
        ifsc = next((c.upper() for c in rest if IFSC_RE.match(c.upper())), "")
        acc = next(("".join(c.split()) for c in rest if "".join(c.split()).isdigit()), "")
        if ifsc and acc:
            out.append((code, acc, ifsc))
        elif any(ch.isdigit() for ch in code):
            bad.append(" ".join(cells))
    return out, bad


def find_worker(con, code: str):
    if not code:
        return None
    return con.execute("SELECT * FROM workers WHERE code = ? OR emp_id = ? ORDER BY (code = ?) DESC LIMIT 1",
                       (code, code, code)).fetchone()


def import_sheet(con, reg_id: int, sheet: dict, user: str) -> dict:
    """Rows and the payments already made, from one parsed bonus sheet, into an empty register."""
    matched = 0
    pays = 0
    for i, r in enumerate(sheet["rows"], 1):
        w = find_worker(con, r["code"])
        matched += bool(w)
        acc, ifsc = r.get("account"), r.get("ifsc")
        if w and (w["bank_account"] or "").strip() == (acc or "") and (w["ifsc"] or "").upper() == (ifsc or ""):
            acc = ifsc = None                       # same as the worker's: keep following the worker
        cur = con.execute(
            "INSERT INTO bonus_rows(register_id, sr, worker_id, code, name, father_name, designation, department, "
            "rate, days, eligible, bank_account, ifsc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (reg_id, r["sr"] or i, w["id"] if w else None, r["code"] or None, r["name"], r["father_name"],
             r["designation"], r["department"], r["rate"], json.dumps(r["days"]), r["eligible"], acc, ifsc))
        for p in r["payments"]:
            con.execute("INSERT INTO bonus_payments(row_id, amount, paid_on, mode, note, created_by) "
                        "VALUES (?,?,?,?,?,?)", (cur.lastrowid, p["amount"], p["paid_on"], "Bank",
                                                 p["note"] or "From the bonus sheet", user))
            pays += 1
    return dict(rows=len(sheet["rows"]), matched=matched, payments=pays)


# ---------------------------------------------------------------- downloads

def register_xlsx(reg: dict, rows: list[dict]) -> bytes:
    """The bonus sheet, in the same layout and with the same formulas."""
    import xlsxwriter
    from xlsxwriter.utility import xl_rowcol_to_cell as rc, xl_col_to_name as cn
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(f"{reg['name']} Bonus"[:31])
    b = wb.add_format({"bold": True, "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True,
                       "bg_color": "#F3F4F8"})
    bd = wb.add_format({"bold": True, "border": 1, "align": "center", "num_format": "mmm-yy", "bg_color": "#F3F4F8"})
    c = wb.add_format({"border": 1})
    t = wb.add_format({"border": 1, "num_format": "@"})
    n = wb.add_format({"border": 1, "num_format": "0.##"})
    i0 = wb.add_format({"border": 1, "num_format": "0"})
    dd = wb.add_format({"border": 1, "num_format": "dd-mm-yyyy"})
    tot = wb.add_format({"bold": True, "border": 1, "num_format": "0", "bg_color": "#F3F4F8"})
    pct = reg["bonus_rate"] * 100
    months = fy_months(reg["fy"])
    # payment columns: one per date, then one for payments with no date
    dates = sorted({p["paid_on"] for r in rows for p in r["payments"] if p["paid_on"]})
    undated = any(not p["paid_on"] for r in rows for p in r["payments"])
    pay_heads = [parse_date(x) for x in dates] + (["Extra / no date"] if undated else [])
    # columns
    A_SR, A_CODE, A_NAME, A_FATHER, A_DESIG, A_DEPT, A_RATE = range(7)
    M1 = 7                    # H..M  Apr-Sep
    T1 = 13                   # N     TOTAL
    M2 = 14                   # O..T  Oct-Mar
    T2, GT, WG, BN, EL = 20, 21, 22, 23, 24
    P0 = 25
    TP = P0 + len(pay_heads)
    BAL, ST = TP + 1, TP + 2
    ws.write(1, A_RATE, "Wages", b)
    for k in range(6):
        ws.write_datetime(1, M1 + k, dt.datetime.fromisoformat(months[k]), bd)
        ws.write_datetime(1, M2 + k, dt.datetime.fromisoformat(months[6 + k]), bd)
    for col_, txt in ((T1, "TOTAL"), (T2, "Total"), (GT, "G.TOTAL"), (WG, "WAGES"), (BN, f"Bonus {pct:g}%"),
                      (TP, "Total Paid"), (BAL, "Balance"), (ST, "Status")):
        ws.write(1, col_, txt, b)
    if pay_heads:
        if len(pay_heads) > 1:
            ws.merge_range(1, P0, 1, TP - 1, "Paid On", b)
        else:
            ws.write(1, P0, "Paid On", b)
    heads = ["SI. No.", "Employee's Code", "Name", "Father Name", "Designation", "Department", "Rate"]
    for j, h in enumerate(heads):
        ws.write(2, j, h, b)
    for k in range(6):
        ws.write(2, M1 + k, "Days", b)
        ws.write(2, M2 + k, "Days", b)
    for col_, txt in ((T1, "DAYS"), (T2, "Days"), (GT, "DAYS"), (WG, "Amount"), (BN, "Amount"), (EL, "")):
        ws.write(2, col_, txt, b)
    for k, h in enumerate(pay_heads):
        if isinstance(h, dt.date):
            ws.write_datetime(2, P0 + k, dt.datetime.combine(h, dt.time()), wb.add_format(
                {"bold": True, "border": 1, "align": "center", "num_format": "dd-mm-yyyy", "bg_color": "#F3F4F8"}))
        else:
            ws.write(2, P0 + k, h, b)
    ws.write(2, TP, "", b)
    ws.write(2, BAL, "", b)
    ws.write(2, ST, "", b)
    first = 3
    for idx, r in enumerate(rows):
        x = first + idx
        ws.write(x, A_SR, r["sr"] or idx + 1, c)
        code = r["code"] or ""
        if code.isdigit() and len(code) < 15:
            ws.write_number(x, A_CODE, int(code), c)
        else:
            ws.write_string(x, A_CODE, code, t)
        ws.write(x, A_NAME, r["name"], c)
        ws.write(x, A_FATHER, r["father_name"] or "", c)
        ws.write(x, A_DESIG, r["designation"] or "", c)
        ws.write(x, A_DEPT, r["department"] or "", c)
        ws.write(x, A_RATE, r["rate"], n)
        for k in range(6):
            ws.write(x, M1 + k, r["days"][k], n)
            ws.write(x, M2 + k, r["days"][6 + k], n)
        ws.write_formula(x, T1, f"=SUM({rc(x, M1)}:{rc(x, M1 + 5)})", n, r["h1"])
        ws.write_formula(x, T2, f"=SUM({rc(x, M2)}:{rc(x, M2 + 5)})", n, r["h2"])
        ws.write_formula(x, GT, f"={rc(x, T1)}+{rc(x, T2)}", n, r["total_days"])
        ws.write_formula(x, WG, f"=ROUND({rc(x, A_RATE)}/{BASIS_DAYS}*{rc(x, GT)},0)", i0, r["wages"])
        ws.write_formula(x, BN, f"={rc(x, WG)}*{pct:g}%", i0, r["bonus"])
        ws.write(x, EL, "Eligible" if r["eligible"] else "Not eligible", c)
        by_head = {}
        for p in r["payments"]:
            key = parse_date(p["paid_on"]) if p["paid_on"] else "Extra / no date"
            by_head[key] = by_head.get(key, 0) + p["amount"]
        for k, h in enumerate(pay_heads):
            if h in by_head:
                ws.write(x, P0 + k, by_head[h], i0)
            else:
                ws.write_blank(x, P0 + k, None, c)
        if pay_heads:
            ws.write_formula(x, TP, f"=SUM({rc(x, P0)}:{rc(x, TP - 1)})", i0, r["paid"])
        else:
            ws.write(x, TP, r["paid"], i0)
        ws.write(x, BAL, r["balance"], i0)
        ws.write(x, ST, r["status"] + (f" (excess {r['excess']:g})" if r["excess"] else ""), c)
    last = first + len(rows) - 1
    tr = last + 1
    if rows:
        totals = {T1: sum(r["h1"] for r in rows), T2: sum(r["h2"] for r in rows),
                  GT: sum(r["total_days"] for r in rows), WG: sum(r["wages"] for r in rows),
                  BN: sum(r["bonus"] for r in rows), TP: sum(r["paid"] for r in rows),
                  BAL: sum(r["balance"] for r in rows)}
        for k, h in enumerate(pay_heads):
            totals[P0 + k] = sum(p["amount"] for r in rows for p in r["payments"]
                                 if (parse_date(p["paid_on"]) if p["paid_on"] else "Extra / no date") == h)
        for col_ in [T1, T2, GT, WG, BN] + list(range(P0, TP + 2)):
            ws.write_formula(tr, col_, f"=SUM({cn(col_)}{first + 1}:{cn(col_)}{last + 1})", tot, totals.get(col_, 0))
        ws.write(tr, A_NAME, "Total", tot)
    ws.set_column(A_SR, A_SR, 7)
    ws.set_column(A_CODE, A_CODE, 14)
    ws.set_column(A_NAME, A_FATHER, 20)
    ws.set_column(A_DESIG, A_DEPT, 15)
    ws.set_column(A_RATE, A_RATE, 9)
    ws.set_column(M1, GT, 7.5)
    ws.set_column(WG, BN, 10)
    ws.set_column(EL, EL, 12)
    ws.set_column(P0, BAL, 11)
    ws.set_column(ST, ST, 16)
    ws.freeze_panes(3, 3)
    wb.close()
    return buf.getvalue()


def advice_sheet_name(advice: dict, reg: dict) -> str:
    return sheet_name(advice["pay_date"], reg["name"])


def advice_xlsx(advice: dict, reg: dict, lines: list[dict], adv_type: str) -> bytes:
    """The bank's bonus upload format: one row per worker."""
    return _advice_xlsx(advice_sheet_name(advice, reg), advice, lines, adv_type, "BONUS")


def fy_choices(today: dt.date | None = None) -> list[int]:
    today = today or dt.date.today()
    cur = today.year if today.month >= 4 else today.year - 1
    return [cur - 1, cur, cur - 2, cur - 3]


__all__ = ["MONTHS", "MODES", "STATUSES", "calc", "rows_with_status", "summary", "fill_from_payroll",
           "parse_workbook", "import_sheet", "register_xlsx", "advice_xlsx", "fy_choices", "fy_label",
           "month_label"]


# ---------------------------------------------------------------- bank confirmation uploads

ERRORS = {
    "bad": "Not readable",
    "unmatched": "No matching worker",
    "ambiguous": "More than one worker",
    "conflict": "Code and account disagree",
    "account": "Account differs",
    "duplicate": "Duplicate in the sheet",
    "already_paid": "Already paid",
    "not_eligible": "Not eligible",
    "over": "More than the balance",
}


def check_upload(con, reg: dict, lines: list[dict]) -> dict:
    """Match each line of a confirmed bank sheet to a register row and check it, without changing anything.

    A line is matched by its employee code (if the sheet has one) or by the beneficiary account number,
    using SR NO and the name to tell apart two workers who share an account. Each line ends up:
        ok      -> will be marked paid
        warn    -> will be marked paid, but something is worth a look (IFSC, name, a part payment)
        error   -> left out: no worker, a duplicate, already paid, more than the balance ...
    Open bank advices that have workers confirmed here are closed; their workers not in the sheet go
    back to the pending list.
    """
    from . import bank_confirm as bc
    rows = rows_with_status(con, reg)
    by_acc, by_code, by_id = {}, {}, {r["id"]: r for r in rows}
    for r in rows:
        if r["account"]:
            by_acc.setdefault(bc.account_key(r["account"]), []).append(r)
        for c in {r["code"], r["w_emp_id"]} - {None, ""}:
            by_code.setdefault(str(c), []).append(r)
    out = []
    for ln in lines:
        x = dict(ln, row=None, level="ok", result="ok", notes=[])
        out.append(x)
        if ln.get("bad"):
            x.update(level="error", result="bad", notes=[ln["bad"]])
            continue
        acc_rows = by_acc.get(bc.account_key(ln["account"]), []) if ln["account"] else []
        code_rows = by_code.get(ln["code"], []) if ln["code"] else []
        if ln["code"] and code_rows:
            row = code_rows[0]
            if ln["account"] and row not in acc_rows:
                if acc_rows:
                    x.update(level="error", result="conflict", notes=[
                        f"Code {ln['code']} is {row['name']}, but account {ln['account']} is {acc_rows[0]['name']}'s."])
                else:
                    x.update(level="error", result="account", notes=[
                        f"Code {ln['code']} is {row['name']}, whose account in the app is "
                        f"{row['account'] or 'not recorded'}, not {ln['account']}. Correct the bank details, then upload again."])
                x["row"] = row
                continue
        elif acc_rows:
            cands = acc_rows
            if len(cands) > 1 and ln["sr"]:
                cands = [r for r in cands if str(r["sr"] or "") == ln["sr"]] or cands
            if len(cands) > 1:
                cands = [r for r in cands if bc.names_agree(r["name"], ln["name"])] or cands
            if len(cands) > 1:
                x.update(level="error", result="ambiguous", notes=[
                    f"Account {ln['account']} belongs to {', '.join(r['name'] for r in cands)} in this register."])
                continue
            row = cands[0]
        else:
            x.update(level="error", result="unmatched")
            what = f"employee code {ln['code']}" if ln["code"] and not ln["account"] else f"account {ln['account']}"
            other = None
            if ln["account"]:
                for o in con.execute(
                        "SELECT g.name, g.fy FROM bonus_rows r JOIN bonus_registers g ON g.id = r.register_id "
                        "LEFT JOIN workers w ON w.id = r.worker_id WHERE g.id <> ? AND "
                        "ltrim(coalesce(nullif(r.bank_account, ''), w.bank_account, ''), '0') = ? LIMIT 1",
                        (reg["id"], bc.account_key(ln["account"]))):
                    other = f"{o['name']} FY {fy_label(o['fy'])}"
            x["notes"].append(f"No worker in this register has {what}."
                              + (f" It is in the register {other}: upload the sheet there." if other else ""))
            key = bc.name_key(ln["name"])
            alike = [r for r in rows if not r["account"] and key and bc.name_key(r["name"]) == key]
            if not other and len(alike) == 1:
                a = alike[0]
                x["notes"].append(f"{a['name']} (SI {a['sr']}) has no bank account recorded: if this is the same "
                                  "person, add the bank details to the register, then upload the sheet again.")
            continue
        x["row"] = row
        if ln["ifsc"] and row["bank_ifsc"] and ln["ifsc"] != row["bank_ifsc"]:
            x["notes"].append(f"IFSC in the sheet is {ln['ifsc']}; the app has {row['bank_ifsc']}.")
        if not bc.names_agree(row["name"], ln["name"]):
            x["notes"].append(f"Name in the sheet is \"{ln['name']}\"; the register has \"{row['name']}\".")
        if x["notes"]:
            x.update(level="warn", result="warn")
    # the same worker (or the same account) twice in the sheet
    seen = {}
    for x in out:
        if x["result"] == "bad":
            continue
        keys = {("row", x["row"]["id"])} if x["row"] else set()
        if x["account"]:
            keys.add(("acc", bc.account_key(x["account"])))
        for k in keys:
            seen.setdefault(k, []).append(x)
    for k, xs in seen.items():
        if len(xs) > 1:
            where = ", ".join(str(y["line_no"]) for y in xs)
            for y in xs:
                if y["result"] != "duplicate":
                    y.update(level="error", result="duplicate",
                             notes=[f"The same {'worker' if k[0] == 'row' else 'account'} is on rows {where} of the sheet. "
                                    "Correct the sheet and upload it again."])
    # what the payment does to each matched worker
    for x in out:
        if x["level"] == "error":
            continue
        r = x["row"]
        if not r["eligible"]:
            x.update(level="error", result="not_eligible", notes=[f"{r['name']} is not eligible for bonus this year."])
        elif r["status"] == "Paid" or r["balance"] <= 0:
            last = r["payments"][-1]["paid_on"] if r["payments"] else None
            x.update(level="error", result="already_paid",
                     notes=[f"Already paid ₹{_inr(r['paid'])}" + (f" on {parse_date(last):%d-%m-%Y}" if last else "")
                            + ". Not counted again."])
        elif x["amount"] > r["balance"] + 1:
            x.update(level="error", result="over",
                     notes=[f"₹{_inr(x['amount'])} is more than the ₹{_inr(r['balance'])} still due."])
        else:
            if x["amount"] < r["balance"] - 1:
                x["notes"].append(f"Part payment: ₹{_inr(r['balance'] - x['amount'])} will still be due.")
            if r["advice"] and abs(r["advice"]["amount"] - x["amount"]) >= 1:
                x["notes"].append(f"The bank advice of {parse_date(r['advice']['pay_date']):%d-%m-%Y} had "
                                  f"₹{_inr(r['advice']['amount'])}.")
            if x["notes"]:
                x.update(level="warn", result="warn")
    ready = [x for x in out if x["level"] != "error"]
    # open advices this sheet confirms: workers not in it go back to pending (the bank did not pay them);
    # workers in it with a problem stay in the advice until a corrected sheet comes, so they cannot be paid twice
    touched = {}
    for x in ready:
        if x["row"]["advice"]:
            touched.setdefault(x["row"]["advice"]["advice_id"], set()).add(x["row"]["id"])
    in_sheet = {x["row"]["id"] for x in out if x["row"] and x["level"] == "error"}
    advices = []
    for aid, confirmed in touched.items():
        a = dict(con.execute("SELECT * FROM bonus_advices WHERE id = ?", (aid,)).fetchone())
        rest = [dict(r) for r in con.execute("SELECT * FROM bonus_advice_rows WHERE advice_id = ? AND outcome IS NULL",
                                             (aid,)) if r["row_id"] not in confirmed]
        held = [r for r in rest if r["row_id"] in in_sheet]
        back = [r for r in rest if r["row_id"] not in in_sheet]
        advices.append(dict(a, confirmed=len(confirmed), returned=[by_id.get(r["row_id"], r) for r in back],
                            returned_amount=sum(r["amount"] for r in back),
                            held=[by_id.get(r["row_id"], r) for r in held], returned_ids=[r["id"] for r in back]))
    errors = [x for x in out if x["level"] == "error"]
    return dict(lines=out, ready=ready, errors=errors, warnings=[x for x in ready if x["level"] == "warn"],
                ready_amount=sum(x["amount"] for x in ready), error_amount=sum(x["amount"] or 0 for x in errors),
                total=sum(x["amount"] or 0 for x in out), advices=advices,
                counts={k: sum(1 for x in errors if x["result"] == k) for k in ERRORS})


def _inr(v) -> str:
    return inr(xround(v))


def upload_lines(con, uid: int) -> list[dict]:
    return [dict(x) for x in con.execute("SELECT * FROM bonus_upload_lines WHERE upload_id = ? ORDER BY id", (uid,))]


def apply_upload(con, reg: dict, up: dict, paid_on: str, user: str) -> dict:
    """Mark paid every line that passes the checks (run again now), close the advices it confirms."""
    chk = check_upload(con, reg, [dict(x, bad=x["message"] if x["result"] == "bad" else None)
                                  for x in upload_lines(con, up["id"])])
    note = f"Bank confirmation: {up['filename'] or 'upload'}"
    for x in chk["lines"]:
        pid = None
        if x["level"] != "error":
            r = x["row"]
            aid = r["advice"]["advice_id"] if r["advice"] else None
            pid = con.execute("INSERT INTO bonus_payments(row_id, amount, paid_on, mode, advice_id, upload_id, note, "
                              "created_by) VALUES (?,?,?,?,?,?,?,?)",
                              (r["id"], x["amount"], paid_on, "Bank", aid, up["id"], note, user)).lastrowid
            if aid:
                con.execute("UPDATE bonus_advice_rows SET outcome = 'paid' WHERE advice_id = ? AND row_id = ?",
                            (aid, r["id"]))
        con.execute("UPDATE bonus_upload_lines SET row_id = ?, result = ?, message = ?, payment_id = ? WHERE id = ?",
                    (x["row"]["id"] if x["row"] else None, "paid" if pid else x["result"],
                     " ".join(x["notes"]) or None, pid, x["id"]))
    returned = 0
    for a in chk["advices"]:
        returned += len(a["returned_ids"])
        for ar in a["returned_ids"]:
            con.execute("UPDATE bonus_advice_rows SET outcome = 'returned' WHERE id = ?", (ar,))
        if not a["held"]:
            con.execute("UPDATE bonus_advices SET status = 'Paid', closed_at = datetime('now'), closed_by = ? "
                        "WHERE id = ?", (user, a["id"]))
    res = dict(paid_n=len(chk["ready"]), paid_amount=round(chk["ready_amount"], 2), problems_n=len(chk["errors"]),
               warnings_n=len(chk["warnings"]), returned_n=returned)
    con.execute("UPDATE bonus_uploads SET status = 'Applied', paid_on = ?, paid_n = ?, paid_amount = ?, problems_n = ?, "
                "warnings_n = ?, returned_n = ?, closed_at = datetime('now'), closed_by = ? WHERE id = ?",
                (paid_on, *res.values(), user, up["id"]))
    return dict(res, advices=[a["id"] for a in chk["advices"]], held_n=sum(len(a["held"]) for a in chk["advices"]))


def upload_report_xlsx(reg: dict, up: dict, lines: list[dict]) -> bytes:
    """The review report: every line of the sheet with what happened to it."""
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("Review")
    b = wb.add_format({"bold": True})
    t = wb.add_format({"num_format": "@"})
    money = wb.add_format({"num_format": "#,##0.00"})
    ws.write(0, 0, f"Bonus {reg['name']} FY {fy_label(reg['fy'])} · bank confirmation {up['filename'] or ''} · "
                   f"uploaded {up['uploaded_at'][:16]} by {up['uploaded_by'] or ''} · {up['status']}", b)
    heads = ["Sheet row", "AMOUNT", "IFSC CODE", "BANK A/C NO", "NAME IN SHEET", "SR NO", "CODE IN SHEET",
             "Matched worker", "Code", "Result", "Details"]
    for j, h in enumerate(heads):
        ws.write(2, j, h, b)
    for i, x in enumerate(lines, 3):
        ws.write(i, 0, x["line_no"])
        if x["amount"] is not None:
            ws.write_number(i, 1, x["amount"], money)
        for j, k in ((2, "ifsc"), (3, "account"), (4, "name"), (5, "sr"), (6, "code")):
            ws.write_string(i, j, str(x.get(k) or ""), t)
        ws.write_string(i, 7, x.get("row_name") or "")
        ws.write_string(i, 8, x.get("row_code") or "", t)
        ws.write_string(i, 9, x.get("label") or "")
        ws.write_string(i, 10, x.get("text") or "")
    for j, w in enumerate([9, 12, 13, 18, 26, 7, 12, 26, 12, 22, 70]):
        ws.set_column(j, j, w)
    wb.close()
    return buf.getvalue()
