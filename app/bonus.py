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

from .util import clean_code, fy_label, fy_months, month_label, parse_date, xround

MONTHS = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar"]
BASIS_DAYS = 26
MODES = ["Bank", "Cheque", "Cash"]
STATUSES = ["Pending", "In advice", "Part paid", "Paid", "Not eligible"]
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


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
        "JOIN bonus_advices a ON a.id = ar.advice_id WHERE a.register_id = ? AND a.status = 'Open'", (reg["id"],))}
    for r in rows:
        r.update(calc(r, reg))
        r["payments"] = paid.get(r["id"], [])
        r["paid"] = round(sum(p["amount"] for p in r["payments"]), 2)
        gap = round(r["due"] - r["paid"], 2)
        r["balance"] = gap if gap >= 1 else 0          # paise left by an unrounded payment count as paid
        r["excess"] = -gap if gap <= -1 else 0
        r["advice"] = open_adv.get(r["id"])
        r["account"], r["bank_ifsc"] = effective_bank(r)
        r["has_bank"] = bool(r["account"] and r["bank_ifsc"])
        if not r["eligible"]:
            r["status"] = "Not eligible"
        elif r["advice"]:
            r["status"] = "In advice"
        elif r["due"] and r["balance"] == 0:
            r["status"] = "Paid"
        elif r["paid"] > 0:
            r["status"] = "Part paid"
        else:
            r["status"] = "Pending"
        r["can_advise"] = r["status"] in ("Pending", "Part paid") and r["balance"] > 0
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


ADVICE_HEADS = ["AMOUNT", "DEBIT A/C", "IFSC CODE", "BENIFICIARY BANK A/C NO", "TYPE", "NAME OF THE BENEFICIARIES",
                "PLACE", "SCHEME", "SR NO"]


def advice_sheet_name(advice: dict, reg: dict) -> str:
    d = parse_date(advice["pay_date"])
    return (f"{d.day} {d:%b %y}".upper() + f"({reg['name']})")[:31] if d else reg["name"][:31]


def advice_xlsx(advice: dict, reg: dict, lines: list[dict], adv_type: str) -> bytes:
    """The bank's bonus upload format: one row per worker."""
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(advice_sheet_name(advice, reg))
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
        ws.write_string(i, 7, "BONUS", t)
        ws.write_number(i, 8, ln["sr"] or i)
    for j, w in enumerate([10, 18, 15, 22, 6, 28, 12, 9, 7]):
        ws.set_column(j, j, w)
    wb.close()
    return buf.getvalue()


def fy_choices(today: dt.date | None = None) -> list[int]:
    today = today or dt.date.today()
    cur = today.year if today.month >= 4 else today.year - 1
    return [cur - 1, cur, cur - 2, cur - 3]


__all__ = ["MONTHS", "MODES", "STATUSES", "calc", "rows_with_status", "summary", "fill_from_payroll",
           "parse_workbook", "import_sheet", "register_xlsx", "advice_xlsx", "fy_choices", "fy_label",
           "month_label"]
