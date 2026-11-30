"""One-time import of the KJS Excel payroll workbook into the database.

Reads only the sheets people typed or pasted into (Settings, Client Master,
Employee Form, Rate Changes, Attendance / OT / Advances Paste, and the invoice
columns of Client Billing). Everything the workbook calculated is recalculated
by the app, so it can be compared against the workbook.
"""
from __future__ import annotations

import datetime as dt

import openpyxl

from .db import set_setting, audit, next_emp_id
from .parsers import parse_attendance, parse_overtime, parse_ledger
from .services import save_attendance, save_overtime, save_ledger
from .util import clean_code, iso, month_start, num

PLACEHOLDER = "ENTER "


class _Cells:
    """All values of a small sheet, addressable like ws["B3"] (read-only mode has no random access)."""

    def __init__(self, ws, max_row=100, max_col=10):
        from openpyxl.utils import get_column_letter
        self.v = {}
        for r, row in enumerate(ws.iter_rows(min_row=1, max_row=max_row, max_col=max_col, values_only=True), 1):
            for c, val in enumerate(row, 1):
                if val is not None:
                    self.v[f"{get_column_letter(c)}{r}"] = val

    def get(self, ref):
        return self.v.get(ref)


def _v(cells, ref):
    v = cells.get(ref)
    if isinstance(v, str):
        v = v.strip()
        if v.upper().startswith(PLACEHOLDER):
            return ""
    return v


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.date().isoformat() if isinstance(v, dt.datetime) else v.isoformat()
    s = str(v).strip()
    return "" if s.upper().startswith(PLACEHOLDER) else s


def _rows(ws, first_row, last_row, last_col):
    return [list(r) for r in ws.iter_rows(min_row=first_row, max_row=last_row, max_col=last_col, values_only=True)]


# Share of the total time each step takes (measured), used for the progress bar.
STEPS = [("Opening the workbook", 0.05), ("Settings and clients", 0.05), ("Workers and wage rates", 0.25),
         ("Rate changes", 0.05), ("Attendance", 0.30), ("Overtime", 0.10), ("Advances and deductions", 0.05),
         ("Invoices", 0.05), ("Saving", 0.10)]


def _progress_fn(progress):
    starts, acc = {}, 0.0
    for name, w in STEPS:
        starts[name] = (acc, w)
        acc += w

    def step(name, within=0.0):
        if progress:
            a, w = starts[name]
            progress(name, min(0.99, a + w * max(0.0, min(1.0, within))))
    return step


def import_workbook(con, path: str, log=print, progress=None) -> dict:
    """progress(step_name, fraction_done) is called as the import advances."""
    step = _progress_fn(progress)
    step("Opening the workbook")
    # Read-only streaming: a fraction of the time and memory of a full load.
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    report = {}

    # ---- settings
    step("Settings and clients")
    s = _Cells(wb["Settings"], max_row=80, max_col=3)
    for key, ref in [("company_name", "B3"), ("company_address", "B4"), ("gstin", "B5"), ("licence_no", "B20"),
                     ("licence_valid_till", "B21"), ("lin", "B22"), ("pan", "B23"), ("tan", "B24"),
                     ("epf_code", "B25"), ("esic_code", "B26"), ("signatory", "B27"), ("wage_period", "B28"),
                     ("email", "B43"), ("mobile", "B44"), ("sac_code", "B45"), ("state_code", "B46"),
                     ("bank_name", "B47"), ("bank_account", "B48"), ("bank_ifsc", "B49"), ("bank_branch", "B50"),
                     ("invoice_prefix", "B51"), ("state_of_work", "B74")]:
        set_setting(con, key, _txt(_v(s, ref)))
    rates = dict(
        effective_from="2000-01-01",
        epf_rate=num(_v(s, "B6")), pf_cap=num(_v(s, "B7")), eps_rate=num(_v(s, "B8")), edli_rate=num(_v(s, "B9")),
        esi_ee_rate=num(_v(s, "B10")), esi_er_rate=num(_v(s, "B11")), default_gst=num(_v(s, "B12")),
        basis_days=num(_v(s, "B13"), 26), pf_ceiling=num(_v(s, "B14")), esi_ceiling=num(_v(s, "B15")),
        eps_ceiling=num(_v(s, "B16")), ot_multiple=num(_v(s, "B31"), 2), credit_p=num(_v(s, "B32")),
        credit_hl=num(_v(s, "B33")), credit_hf=num(_v(s, "B34")), credit_od=num(_v(s, "B35")),
        credit_pl=num(_v(s, "B36")), ot_divisor=num(_v(s, "B53"), 1) or 1, ot_step=num(_v(s, "B54"), 0.5),
    )
    con.execute("DELETE FROM statutory_rates")
    con.execute(f"INSERT INTO statutory_rates({','.join(rates)}) VALUES ({','.join('?' * len(rates))})",
                list(rates.values()))
    fy_start = int(num(_v(s, "B38"), 2026))
    fy_start_date = dt.date(fy_start, 4, 1)
    for i, r in enumerate(range(58, 73)):
        for kind, col in (("designation", "A"), ("department", "B")):
            v = _txt(s.get(f"{col}{r}"))
            if v:
                con.execute("INSERT OR IGNORE INTO lookups(kind, name, sort) VALUES (?,?,?)", (kind, v, i))

    # ---- clients
    cm = wb["Client Master"]
    clients = {}
    for i, r in enumerate(_rows(cm, 4, 53, 20)):
        code, name = _txt(r[0]), _txt(r[1])
        if not code or not name:
            continue
        cur = con.execute(
            "INSERT INTO clients(code, name, location, gstin, principal_employer, payment_terms_days, "
            "service_description, gst_rate, epf_bill_rate, active, esic_bill_rate, service_charge, bill_to_name, "
            "bill_to_line1, bill_to_line2, bill_to_line3, state_code, default_po, report_contractor, "
            "report_company_name, sort) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, name, _txt(r[2]), _txt(r[3]), _txt(r[4]), int(num(r[5], 30)), _txt(r[6]),
             num(r[7], None) if r[7] not in (None, "") else None, num(r[8]),
             0 if _txt(r[9]).lower() == "no" else 1, num(r[10]), num(r[11]), _txt(r[12]), _txt(r[13]),
             _txt(r[14]), _txt(r[15]), int(num(r[16])) if r[16] not in (None, "") else None, _txt(r[17]),
             _txt(r[18]), _txt(r[19]), i))
        clients[name] = cur.lastrowid
    report["clients"] = len(clients)
    first_client = next(iter(clients.values()), None)

    # ---- workers (+ initial wage rate)
    step("Workers and wage rates")
    ef_rows = _rows(wb["Employee Form"], 5, 502, 28)
    n = 0
    for pos, r in enumerate(ef_rows, 1):
        if pos % 25 == 0:
            step("Workers and wage rates", pos / len(ef_rows))
        code = clean_code(r[0])
        if not code:
            continue
        dob, doj = iso(r[4]), iso(r[5])
        client_id = clients.get(_txt(r[7]), first_client) if _txt(r[7]) else first_client
        reg_sr = int(r[25]) if isinstance(r[25], (int, float)) else pos
        cur = con.execute(
            "INSERT INTO workers(emp_id, code, name, father_name, gender, dob, doj, designation, client_id, department, "
            "pf_applicable, esi_applicable, uan, esic_ip, bank_account, ifsc, pan, aadhaar, mobile, "
            "permanent_address, local_address, client_name_alias, client_dept_name, register_sr, dol, "
            "leaving_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (next_emp_id(con), code, _txt(r[1]), _txt(r[2]), _txt(r[3]), dob, doj, _txt(r[6]), client_id, _txt(r[8]),
             0 if _txt(r[12]) == "No" else 1, 0 if _txt(r[13]) == "No" else 1, _txt(r[14]), _txt(r[15]),
             _txt(r[16]), _txt(r[17]).upper(), _txt(r[18]).upper(), _txt(r[19]), _txt(r[20]), _txt(r[21]),
             _txt(r[22]), _txt(r[23]), _txt(r[24]), reg_sr, iso(r[26]), _txt(r[27])))
        wid = cur.lastrowid
        if isinstance(r[11], (dt.date, dt.datetime)):
            eff = iso(r[11])
        elif doj:
            d = dt.date.fromisoformat(doj)
            eff = max(fy_start_date, dt.date(d.year, d.month, 1)).isoformat()
        else:
            eff = fy_start_date.isoformat()
        con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda, remarks) VALUES (?,?,?,?,?)",
                    (wid, eff, num(r[9]), num(r[10]), "Initial rate"))
        n += 1
    report["workers"] = n

    # ---- rate changes
    step("Rate changes")
    rc = wb["Rate Changes"]
    n = 0
    skipped = []
    for r in _rows(rc, 5, 1006, 6):
        code = clean_code(r[0])
        if not code:
            continue
        w = con.execute("SELECT id FROM workers WHERE code = ? OR emp_id = ?", (code, code)).fetchone()
        eff = iso(r[4])
        if not w or not eff or num(r[2]) <= 0:
            skipped.append(code)
            continue
        con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda, remarks) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(worker_id, effective_from) DO UPDATE SET basic = excluded.basic, "
                    "vda = excluded.vda, remarks = excluded.remarks",
                    (w["id"], eff, num(r[2]), num(r[3]), _txt(r[5]) or "Rate change"))
        n += 1
    report["rate_changes"] = n
    report["rate_changes_skipped"] = skipped

    # ---- attendance / OT / ledger, through the same readers the app uses every month
    step("Attendance")
    att = parse_attendance(_rows(wb["Attendance Paste"], 6, 3005, 39))
    step("Attendance", 0.4)
    res = save_attendance(con, att["records"], "Workbook: Attendance Paste")
    report["attendance"] = dict(months=att["months"], saved=res["saved"],
                                unknown=[r["code"] for r in res["unknown"]], ignored=att["ignored"])
    step("Overtime")
    ot = parse_overtime(_rows(wb["OT Paste"], 6, 3005, 10))
    res = save_overtime(con, ot["records"], "Workbook: OT Paste")
    report["overtime"] = dict(months=ot["months"], saved=res["saved"],
                              unknown=[r["code"] for r in res["unknown"]], ignored=ot["ignored"])
    step("Advances and deductions")
    led = parse_ledger(_rows(wb["Advances Paste"], 6, 1005, 10))
    res = save_ledger(con, led["records"], "Workbook: Advances Paste")
    report["ledger"] = dict(saved=res["saved"], unknown=[r["code"] for r in res["unknown"]],
                            ignored=led["ignored"])

    # ---- invoices (only the typed columns; amounts are recalculated)
    step("Invoices")
    cb = wb["Client Billing"]
    code_to_id = {r["code"]: r["id"] for r in con.execute("SELECT id, code FROM clients")}
    n = 0
    for r in _rows(cb, 5, 604, 30):
        cid = code_to_id.get(_txt(r[0]))
        month = month_start(r[2]) if isinstance(r[2], (dt.date, dt.datetime)) else ""
        inv_no = _txt(r[18])
        if not cid or not month or not (inv_no or r[19] or r[25]):
            continue
        con.execute("INSERT INTO invoices(client_id, month, invoice_no, invoice_date, po_no, tds, payment_date, "
                    "amount_received, status, po_date) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (cid, month, inv_no, iso(r[19]), _txt(r[20]), num(r[21]), iso(r[24]), num(r[25]),
                     _txt(r[27]) or ("Sent" if inv_no else "Draft"), iso(r[29])))
        n += 1
    report["invoices"] = n
    step("Saving")
    wb.close()
    audit(con, "system", None, "import_workbook", {"file": str(path), **{k: v for k, v in report.items()
                                                                       if isinstance(v, int)}})
    con.commit()
    return report
