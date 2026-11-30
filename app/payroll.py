"""Payroll engine.

Reproduces the calculation of the KJS FY 2026-27 workbook ('Payroll Data' sheet):

  paid days     = client's "Present" total if given, else P/HL/HF/OD credits;  + PL as leave
  basic earned  = ROUND(basic / basis_days * paid days)        (same for VDA)
  OT paid hours = CEILING(actual OT hours / ot_divisor, ot_step)
  OT amount     = ROUND((basic + vda) / basis_days / (8 / ot_multiple) * OT paid hours)
  gross         = basic earned + VDA earned + OT amount
  PF            = ROUND(min(PF wages, cap if cap > 0) * EPF rate)
  ESI           = ROUNDUP(gross * ESI rate)
  net           = gross - PF - ESI - bus - advance recovery - fine/other

A locked month is read back from its frozen snapshot instead of being recalculated.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field, asdict

from .db import rates_for, get_settings, audit
from .util import xround, xroundup, xceiling, days_in_month, month_label

LEDGER_TYPES = [
    "Advance Given",
    "Advance Recovery",
    "Advance Opening Balance",
    "Bus Deduction",
    "Fine",
    "Damage/Loss Deduction",
    "Other Deduction",
]
ADVANCE_PLUS = ("Advance Given", "Advance Opening Balance")
OTHER_DEDUCTIONS = ("Fine", "Damage/Loss Deduction", "Other Deduction")

FORM_REF = {
    "Fine": "XXI | IV",
    "Damage/Loss Deduction": "XX | IV",
    "Advance Given": "XXII | IV",
    "Advance Recovery": "XXII | IV",
    "Advance Opening Balance": "XXII | IV",
    "Bus Deduction": "XVII | IV",
    "Other Deduction": "XVII | IV",
    "Overtime": "XXIII | IV",
}

DAY_CODES = {
    "P": "Present",
    "A": "Absent",
    "WO": "Weekly off",
    "HL": "Holiday (paid)",
    "HF": "Half day",
    "PL": "Paid leave",
    "OD": "On duty",
    "EL": "Earned leave (not paid unless in the client's Present total)",
}


def classify_ledger_type(text: str) -> str:
    """Same keyword rules as the workbook's Advances Paste sheet."""
    t = (text or "").lower()
    if t in [x.lower() for x in LEDGER_TYPES]:
        return next(x for x in LEDGER_TYPES if x.lower() == t)
    if "recover" in t:
        return "Advance Recovery"
    if "opening" in t:
        return "Advance Opening Balance"
    if "advance" in t:
        return "Advance Given"
    if "bus" in t:
        return "Bus Deduction"
    if "damage" in t:
        return "Damage/Loss Deduction"
    if "fine" in t:
        return "Fine"
    return "Other Deduction"


def day_credits(days: list[str], month: str, r: dict) -> tuple[float, float, dict]:
    """(working days, paid leave, counts) from day codes."""
    dim = days_in_month(month)
    counts = defaultdict(int)
    for code in days[:dim]:
        c = (code or "").strip().upper()
        if c:
            counts[c] += 1
    working = (counts["P"] * r["credit_p"] + counts["HL"] * r["credit_hl"]
               + counts["HF"] * r["credit_hf"] + counts["OD"] * r["credit_od"])
    leave = counts["PL"] * r["credit_pl"]
    return working, leave, {k: v for k, v in counts.items() if v}


@dataclass
class PayRow:
    month: str
    worker_id: int
    code: str
    name: str
    emp_id: str = ""
    client_emp_code: str = ""
    sheet_name: str = ""
    father_name: str = ""
    designation: str = ""
    client_id: int | None = None
    client_code: str = ""
    client_name: str = ""
    department: str = ""
    client_department: str = ""
    register_sr: int = 9000
    doj: str = ""
    mobile: str = ""
    aadhaar: str = ""
    pan: str = ""
    bank_account: str = ""
    ifsc: str = ""
    uan: str = ""
    esic_ip: str = ""
    pf_applicable: bool = True
    esi_applicable: bool = True
    days: list = field(default_factory=list)
    day_counts: dict = field(default_factory=dict)
    client_present: float | None = None
    calc_working: float = 0
    working_days: float = 0
    leave_days: float = 0
    total_days: float = 0
    days_in_month: int = 30
    rate_from: str = ""
    basic_rate: float = 0
    vda_rate: float = 0
    total_rate: float = 0
    basic_earned: float = 0
    vda_earned: float = 0
    pf_wages: float = 0
    ot_actual: float = 0
    ot_paid_hours: float = 0
    ot_amount: float = 0
    gross: float = 0
    pf: float = 0
    esi: float = 0
    bus: float = 0
    advance_recovery: float = 0
    other_deduction: float = 0
    total_deduction: float = 0
    net: float = 0
    eps_wages: float = 0
    eps: float = 0
    er_epf: float = 0
    er_esi: float = 0
    advance_opening: float = 0
    advance_given: float = 0
    advance_closing: float = 0
    ncp_days: float = 0
    ecr_epf_wages: float = 0
    ecr_eps_wages: float = 0
    ecr_edli_wages: float = 0
    locked: bool = False

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------- loading

def _ledger_sums(con, month: str):
    """Per worker: this month's sums by type, plus advance balance before the month."""
    this = defaultdict(lambda: defaultdict(float))
    for r in con.execute("SELECT worker_id, entry_type, SUM(amount) s FROM ledger "
                         "WHERE wage_month = ? GROUP BY worker_id, entry_type", (month,)):
        this[r["worker_id"]][r["entry_type"]] = r["s"] or 0
    before = defaultdict(float)
    for r in con.execute("SELECT worker_id, entry_type, SUM(amount) s FROM ledger "
                         "WHERE wage_month < ? GROUP BY worker_id, entry_type", (month,)):
        if r["entry_type"] in ADVANCE_PLUS:
            before[r["worker_id"]] += r["s"] or 0
        elif r["entry_type"] == "Advance Recovery":
            before[r["worker_id"]] -= r["s"] or 0
    return this, before


def _rate_on(con, worker_id: int, month: str):
    return con.execute("SELECT effective_from, basic, vda FROM wage_rates WHERE worker_id = ? "
                       "AND effective_from <= ? ORDER BY effective_from DESC LIMIT 1",
                       (worker_id, month)).fetchone()


def calculate(con, month: str, client_id: int | None = None, worker_id: int | None = None) -> list[PayRow]:
    """Live calculation (ignores locks) for one month, optionally one client or worker."""
    r = rates_for(con, month)
    bd = r["basis_days"]
    dim = days_in_month(month)
    sql = ("SELECT a.*, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.emp_id, w.code client_emp_code, w.name, w.client_name_alias, w.father_name, w.designation, w.department w_dept, "
           "w.client_dept_name, w.register_sr, w.doj, w.mobile, w.aadhaar, w.pan, w.bank_account, w.ifsc, "
           "w.uan, w.esic_ip, w.pf_applicable, w.esi_applicable, w.client_id w_client, "
           "c.code c_code, c.name c_name, c.sort c_sort "
           "FROM attendance a JOIN workers w ON w.id = a.worker_id "
           "LEFT JOIN clients c ON c.id = COALESCE(a.client_id, w.client_id) WHERE a.month = ?")
    params = [month]
    if client_id:
        sql += " AND COALESCE(a.client_id, w.client_id) = ?"
        params.append(client_id)
    if worker_id:
        sql += " AND a.worker_id = ?"
        params.append(worker_id)
    att = con.execute(sql + " ORDER BY c.sort, c.id, COALESCE(w.register_sr, 9000), a.id", params).fetchall()

    ot = {row["worker_id"]: row["h"] for row in con.execute(
        "SELECT worker_id, SUM(actual_hours) h FROM overtime WHERE month = ? GROUP BY worker_id", (month,))}
    ledger, adv_before = _ledger_sums(con, month)

    rows = []
    for a in att:
        days = json.loads(a["days"] or "[]")
        working_calc, leave, counts = day_credits(days, month, r)
        working = a["client_present"] if a["client_present"] is not None else working_calc
        total = working + leave
        rate = _rate_on(con, a["worker_id"], month)
        basic, vda = (rate["basic"], rate["vda"]) if rate else (0.0, 0.0)
        p = PayRow(
            month=month, worker_id=a["worker_id"], code=a["code"] or "", name=a["name"],
            emp_id=a["emp_id"] or "", client_emp_code=a["client_emp_code"] or "",
            sheet_name=a["client_name_alias"] or a["name"],
            father_name=a["father_name"] or "", designation=a["designation"] or "",
            client_id=a["client_id"] or a["w_client"], client_code=a["c_code"] or "", client_name=a["c_name"] or "",
            department=a["department"] or a["w_dept"] or "",
            register_sr=a["register_sr"] if a["register_sr"] is not None else 9000,
            doj=a["doj"] or "", mobile=a["mobile"] or "", aadhaar=a["aadhaar"] or "", pan=a["pan"] or "",
            bank_account=a["bank_account"] or "", ifsc=a["ifsc"] or "", uan=a["uan"] or "",
            esic_ip=a["esic_ip"] or "", pf_applicable=bool(a["pf_applicable"]),
            esi_applicable=bool(a["esi_applicable"]),
            days=days[:dim] + [""] * max(0, dim - len(days)), day_counts=counts,
            client_present=a["client_present"], calc_working=working_calc,
            working_days=working, leave_days=leave, total_days=total, days_in_month=dim,
            rate_from=rate["effective_from"] if rate else "", basic_rate=basic, vda_rate=vda,
        )
        p.client_department = a["client_dept_name"] or p.department
        p.total_rate = basic + vda
        p.basic_earned = xround(basic / bd * total)
        p.vda_earned = xround(vda / bd * total)
        p.pf_wages = p.basic_earned + p.vda_earned
        p.ot_actual = ot.get(a["worker_id"], 0) or 0
        p.ot_paid_hours = xceiling(p.ot_actual / r["ot_divisor"], r["ot_step"]) if p.ot_actual else 0
        p.ot_amount = xround(p.total_rate / bd / (8 / r["ot_multiple"]) * p.ot_paid_hours)
        p.gross = p.pf_wages + p.ot_amount
        pf_base = min(p.pf_wages, r["pf_cap"]) if r["pf_cap"] > 0 else p.pf_wages
        p.pf = xround(pf_base * r["epf_rate"]) if p.pf_applicable else 0
        p.esi = xroundup(p.gross * r["esi_ee_rate"]) if p.esi_applicable else 0
        led = ledger.get(a["worker_id"], {})
        p.bus = led.get("Bus Deduction", 0)
        p.advance_recovery = led.get("Advance Recovery", 0)
        p.other_deduction = sum(led.get(t, 0) for t in OTHER_DEDUCTIONS)
        p.total_deduction = p.pf + p.esi + p.bus + p.advance_recovery + p.other_deduction
        p.net = p.gross - p.total_deduction
        p.eps_wages = min(p.pf_wages, r["eps_ceiling"])
        p.eps = xround(p.eps_wages * r["eps_rate"]) if p.pf_applicable else 0
        p.er_epf = p.pf - p.eps if p.pf_applicable else 0
        p.er_esi = xroundup(p.gross * r["esi_er_rate"]) if p.esi_applicable else 0
        p.advance_opening = adv_before.get(a["worker_id"], 0)
        p.advance_given = sum(led.get(t, 0) for t in ADVANCE_PLUS)
        p.advance_closing = p.advance_opening + p.advance_given - p.advance_recovery
        p.ncp_days = max(0, dim - total)
        p.ecr_epf_wages = min(p.pf_wages, r["pf_ceiling"])
        p.ecr_eps_wages = min(p.ecr_epf_wages, r["eps_ceiling"])
        p.ecr_edli_wages = min(p.ecr_epf_wages, r["pf_ceiling"])
        rows.append(p)
    rows.sort(key=lambda x: (_client_sort(con, x.client_id), x.register_sr, x.code))
    return rows


def _client_sort(con, client_id):
    if client_id is None:
        return (999999, 0)
    row = con.execute("SELECT sort, id FROM clients WHERE id = ?", (client_id,)).fetchone()
    return (row["sort"], row["id"]) if row else (999999, 0)


# ---------------------------------------------------------------- locks

def lock_info(con, month: str, client_id: int):
    return con.execute("SELECT id, locked_at, locked_by FROM payroll_locks WHERE month = ? AND client_id = ?",
                       (month, client_id)).fetchone()


def is_locked(con, month: str, client_id: int | None) -> bool:
    if not client_id:
        return False
    return lock_info(con, month, client_id) is not None


def worker_month_locked(con, worker_id: int, month: str) -> bool:
    """True if the worker's attendance for the month belongs to a locked client-month."""
    row = con.execute("SELECT COALESCE(a.client_id, w.client_id) cid FROM workers w "
                      "LEFT JOIN attendance a ON a.worker_id = w.id AND a.month = ? WHERE w.id = ?",
                      (month, worker_id)).fetchone()
    return bool(row and row["cid"] and is_locked(con, month, row["cid"]))


def month_rows(con, month: str, client_id: int | None = None) -> list[PayRow]:
    """Rows for reports: frozen snapshot for locked client-months, live otherwise."""
    if not month:
        return []
    locks = {r["client_id"]: r["snapshot"] for r in con.execute(
        "SELECT client_id, snapshot FROM payroll_locks WHERE month = ?" + (" AND client_id = ?" if client_id else ""),
        (month, client_id) if client_id else (month,))}
    if not locks:
        return calculate(con, month, client_id)
    rows = []
    if client_id:
        if client_id in locks:
            return [_from_snapshot(d) for d in json.loads(locks[client_id])]
        return calculate(con, month, client_id)
    live = [p for p in calculate(con, month) if p.client_id not in locks]
    frozen = [_from_snapshot(d) for snap in locks.values() for d in json.loads(snap)]
    rows = live + frozen
    rows.sort(key=lambda x: (_client_sort(con, x.client_id), x.register_sr, x.code))
    return rows


def worker_history(con, worker_id: int) -> list[PayRow]:
    """Every month the worker was paid, newest first (snapshot rows for locked months)."""
    out = []
    for a in con.execute("SELECT a.month, COALESCE(a.client_id, w.client_id) cid FROM attendance a "
                         "JOIN workers w ON w.id = a.worker_id WHERE a.worker_id = ? ORDER BY a.month DESC",
                         (worker_id,)):
        snap = con.execute("SELECT snapshot FROM payroll_locks WHERE month = ? AND client_id = ?",
                           (a["month"], a["cid"])).fetchone()
        if snap:
            out += [_from_snapshot(d) for d in json.loads(snap["snapshot"]) if d["worker_id"] == worker_id]
        else:
            out += calculate(con, a["month"], worker_id=worker_id)
    return out


def _from_snapshot(d: dict) -> PayRow:
    known = PayRow.__dataclass_fields__.keys()
    p = PayRow(**{k: v for k, v in d.items() if k in known})
    p.locked = True
    return p


def lock_month(con, month: str, client_id: int) -> int:
    rows = calculate(con, month, client_id)
    snap = json.dumps([p.to_dict() for p in rows], ensure_ascii=False)
    con.execute("INSERT INTO payroll_locks(client_id, month, locked_by, snapshot) VALUES (?,?,?,?)",
                (client_id, month, _user(), snap))
    audit(con, "payroll", f"{client_id}|{month}", "lock",
          {"workers": len(rows), "gross": sum(p.gross for p in rows), "net": sum(p.net for p in rows)})
    return len(rows)


def unlock_month(con, month: str, client_id: int, reason: str) -> None:
    con.execute("DELETE FROM payroll_locks WHERE month = ? AND client_id = ?", (month, client_id))
    audit(con, "payroll", f"{client_id}|{month}", "reopen", {"reason": reason})


def _user():
    from .db import current_user
    return current_user()


# ---------------------------------------------------------------- totals & billing

TOTAL_FIELDS = ["working_days", "leave_days", "total_days", "basic_earned", "vda_earned", "pf_wages",
                "ot_actual", "ot_paid_hours", "ot_amount", "gross", "pf", "esi", "bus", "advance_recovery",
                "other_deduction", "total_deduction", "net", "eps", "er_epf", "er_esi"]


def totals(rows: list[PayRow]) -> dict:
    t = {f: 0 for f in TOTAL_FIELDS}
    for p in rows:
        for f in TOTAL_FIELDS:
            t[f] += getattr(p, f) or 0
    t["count"] = len(rows)
    return t


def bill_for(con, client: dict, month: str, rows: list[PayRow] | None = None) -> dict:
    """Client invoice amounts (same rules as the workbook's Client Billing sheet)."""
    if rows is None:
        rows = month_rows(con, month, client["id"])
    rates = rates_for(con, month)
    settings = get_settings(con)
    bd = rates["basis_days"]
    qty = sum(1 for p in rows if p.total_days > 0)
    mandays = sum(p.total_days for p in rows)
    basic = sum(p.basic_earned for p in rows)
    vda = sum(p.vda_earned for p in rows)
    ot_amt = sum(p.ot_amount for p in rows)
    ot_hours = sum(p.ot_paid_hours for p in rows)
    wages = basic + vda + ot_amt
    epf_rate = client["epf_bill_rate"] or 0
    esic_rate = client["esic_bill_rate"] or 0
    sc_rate = client["service_charge"] or 0
    epf = xround((basic + vda) * epf_rate)
    esic = xroundup(wages * esic_rate)
    service = xround((mandays / bd + ot_hours / bd / 4) * sc_rate)
    taxable = wages + epf + esic + service
    gst_rate = client["gst_rate"] if client["gst_rate"] is not None else rates["default_gst"]
    same_state = str(client["state_code"] or "").strip() == str(settings.get("state_code") or "").strip()
    cgst = sgst = igst = 0.0
    if same_state:
        cgst = sgst = taxable * gst_rate / 2
    else:
        igst = taxable * gst_rate
    total = xround(taxable + cgst + sgst + igst)
    return dict(qty=qty, mandays=mandays, basic=basic, vda=vda, ot_amount=ot_amt, ot_hours=ot_hours,
                wages=wages, epf_rate=epf_rate, epf=epf, esic_rate=esic_rate, esic=esic,
                service_rate=sc_rate, service=service, taxable=taxable, gst_rate=gst_rate,
                same_state=same_state, cgst=cgst, sgst=sgst, igst=igst, gst=cgst + sgst + igst,
                total_unrounded=taxable + cgst + sgst + igst, total=total,
                month_label=month_label(month))


# ---------------------------------------------------------------- checks

def run_checks(con, month: str, client_id: int | None = None) -> list[dict]:
    """Data checks for a month. level: error (blocks locking) | warning | info."""
    from .validation import worker_problems

    rows = month_rows(con, month, client_id)
    rates = rates_for(con, month)
    out = []

    def add(level, title, items, hint):
        out.append(dict(level=level if items else "ok", title=title, count=len(items),
                        items=items[:200], hint=hint))

    add("error", "Paid days but no wage rate",
        [p for p in rows if p.total_days > 0 and p.total_rate == 0],
        "Add a wage rate effective on or before this month on the worker's profile.")
    add("error", "Paid days more than days in the month",
        [p for p in rows if p.total_days > p.days_in_month],
        "Correct the attendance for these workers.")
    add("error", "Negative net wages",
        [p for p in rows if p.net < 0],
        "Recoveries exceed earnings: reduce the advance recovery or deductions.")
    add("error", "PF applicable but no UAN",
        [p for p in rows if p.pf_applicable and not p.uan and p.total_days > 0],
        "Enter the UAN on the worker's profile, or mark PF as not applicable.")
    add("error", "ESI applicable but no ESIC IP number",
        [p for p in rows if p.esi_applicable and not p.esic_ip and p.total_days > 0],
        "Enter the ESIC IP number on the worker's profile.")
    add("error", "Net pay but no bank account or IFSC",
        [p for p in rows if p.net > 0 and (not p.bank_account or not p.ifsc)],
        "Enter bank details on the worker's profile.")
    add("warning", "ESI applicable but gross above the ESI ceiling",
        [p for p in rows if p.esi_applicable and p.gross > rates["esi_ceiling"]],
        "ESI normally does not apply above the ceiling; confirm and mark ESI as not applicable if so.")

    # OT / ledger entries for workers without an attendance row this month
    params = [month]
    extra = ""
    if client_id:
        extra = " AND w.client_id = ?"
        params.append(client_id)
    orphan_ot = con.execute(
        "SELECT w.id worker_id, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.name, o.actual_hours FROM overtime o JOIN workers w ON w.id = o.worker_id "
        "WHERE o.month = ? AND NOT EXISTS (SELECT 1 FROM attendance a WHERE a.worker_id = o.worker_id "
        "AND a.month = o.month)" + extra, params).fetchall()
    add("error", "Overtime entered for workers with no attendance this month", [dict(r) for r in orphan_ot],
        "Import the worker's attendance for the month, or remove the OT entry.")
    orphan_led = con.execute(
        "SELECT w.id worker_id, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.name, l.entry_type, l.amount FROM ledger l JOIN workers w ON w.id = l.worker_id "
        "WHERE l.wage_month = ? AND l.entry_type NOT IN ('Advance Given','Advance Opening Balance') "
        "AND NOT EXISTS (SELECT 1 FROM attendance a WHERE a.worker_id = l.worker_id AND a.month = l.wage_month)"
        + extra, params).fetchall()
    add("warning", "Deductions for workers with no attendance this month (will not be deducted)",
        [dict(r) for r in orphan_led], "Move the deduction to a month the worker was paid, or remove it.")

    # incomplete worker details among this month's workers
    ids = [p.worker_id for p in rows]
    bad = []
    if ids:
        for w in con.execute(f"SELECT * FROM workers WHERE id IN ({','.join('?' * len(ids))})", ids):
            probs = worker_problems(con, dict(w))["fix"]
            if probs:
                bad.append(dict(worker_id=w["id"], code=w["code"] or w["emp_id"], name=w["name"], detail="; ".join(probs)))
    add("warning", "Workers with incomplete or invalid details", bad, "Open the worker's profile to fix them.")

    add("info", "Client's Present total differs from the day codes",
        [p for p in rows if p.client_present is not None and abs(p.client_present - p.calc_working) > 0.001],
        "For review only: the client's total is what gets paid.")

    # active workers with no attendance
    me = f"{month[:7]}-{days_in_month(month):02d}"
    sql = ("SELECT w.id worker_id, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.name FROM workers w WHERE (w.doj IS NULL OR w.doj <= ?) "
           "AND (w.dol IS NULL OR w.dol = '' OR w.dol >= ?) AND NOT EXISTS "
           "(SELECT 1 FROM attendance a WHERE a.worker_id = w.id AND a.month = ?)")
    p2 = [me, month, month]
    if client_id:
        sql += " AND w.client_id = ?"
        p2.append(client_id)
    missing = [dict(r) for r in con.execute(sql + " ORDER BY w.name", p2)]
    add("info", "Working (not left) but missing from this month's attendance", missing,
        "Absent for the whole month, or missing from the client's sheet?")
    return out


def blocking_count(checks: list[dict]) -> int:
    return sum(c["count"] for c in checks if c["level"] == "error")
