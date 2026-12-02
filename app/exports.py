"""Downloads (Excel / PDF) of the Workers list and the Payroll wage sheet with the columns ("heads")
the user picks. Both reuse the report table renderers in output.py."""
from __future__ import annotations

from .reports import Col, Group, Table
from .util import fmt_date, worker_code, worker_name

# (key, label, kind, width, ticked by default)
WORKER_HEADS = [
    ("sr", "Sr", "int", 0.5, True),
    ("code", "Code", "code", 1.1, True),
    ("emp_id", "KJS ID", "code", 1.0, False),
    ("name", "Name (client's sheet)", "text", 2.0, True),
    ("own_name", "Name (own / Aadhaar)", "text", 2.0, False),
    ("father_name", "Father / husband", "text", 1.8, False),
    ("gender", "Gender", "text", 0.8, False),
    ("dob", "Date of birth", "date", 1.0, False),
    ("doj", "Date of joining", "date", 1.0, True),
    ("client_name", "Company", "text", 1.5, True),
    ("department", "Department", "text", 1.4, True),
    ("designation", "Designation", "text", 1.2, True),
    ("rate", "Rate / month", "num", 1.0, True),
    ("mobile", "Mobile", "code", 1.1, False),
    ("aadhaar", "Aadhaar", "code", 1.3, False),
    ("pan", "PAN", "code", 1.1, False),
    ("uan", "UAN", "code", 1.3, True),
    ("pf_member_id", "PF Member ID", "code", 2.0, False),
    ("esic_ip", "ESIC IP", "code", 1.2, False),
    ("bank_account", "Bank A/c", "code", 1.5, False),
    ("ifsc", "IFSC", "code", 1.1, False),
    ("blood_group", "Blood group", "text", 0.8, False),
    ("permanent_address", "Permanent address", "text", 2.5, False),
    ("dol", "Date of leaving", "date", 1.0, False),
    ("status", "Status", "text", 1.2, True),
]

PAYROLL_HEADS = [
    ("sr", "Sr", "int", 0.5, True),
    ("code", "Code", "code", 1.1, True),
    ("name", "Name", "text", 2.0, True),
    ("department", "Department", "text", 1.3, True),
    ("designation", "Designation", "text", 1.1, False),
    ("working_days", "Working days", "days", 0.8, False),
    ("leave_days", "Leave", "days", 0.6, False),
    ("total_days", "Paid days", "days", 0.8, True),
    ("basic_rate", "Rate: Basic", "num", 0.9, False),
    ("vda_rate", "Rate: VDA", "num", 0.8, False),
    ("total_rate", "Rate: Total", "num", 0.9, True),
    ("basic_earned", "Basic", "num", 0.9, True),
    ("vda_earned", "VDA", "num", 0.8, True),
    ("pf_wages", "PF wages", "num", 0.9, False),
    ("ot_actual", "OT hours", "hours", 0.7, True),
    ("ot_paid_hours", "OT hours paid", "hours", 0.7, False),
    ("ot_amount", "OT amount", "num", 0.9, True),
    ("gross", "Gross", "num", 1.0, True),
    ("pf", "PF", "num", 0.8, True),
    ("esi", "ESI", "num", 0.8, True),
    ("bus", "Bus deduction", "num", 0.8, False),
    ("advance_recovery", "Advance recovery", "num", 0.9, False),
    ("other_deduction", "Fine / other", "num", 0.8, False),
    ("total_deduction", "Total deduction", "num", 0.9, True),
    ("net", "Net pay", "num", 1.0, True),
    ("eps", "Employer EPS", "num", 0.8, False),
    ("er_epf", "Employer EPF", "num", 0.8, False),
    ("er_esi", "Employer ESI", "num", 0.8, False),
    ("uan", "UAN", "code", 1.3, False),
    ("esic_ip", "ESIC IP", "code", 1.2, False),
    ("bank_account", "Bank A/c", "code", 1.5, False),
    ("ifsc", "IFSC", "code", 1.1, False),
]
PAYROLL_TOTALS = {"working_days", "leave_days", "total_days", "basic_earned", "vda_earned", "pf_wages", "ot_actual",
                  "ot_paid_hours", "ot_amount", "gross", "pf", "esi", "bus", "advance_recovery", "other_deduction",
                  "total_deduction", "net", "eps", "er_epf", "er_esi"}


def chosen(heads, picked: list[str]):
    keys = [h[0] for h in heads]
    picked = [k for k in picked if k in keys]
    if not picked:
        picked = [h[0] for h in heads if h[4]]
    by_key = {h[0]: h for h in heads}
    return [by_key[k] for k in keys if k in picked]          # keep the catalogue order


def _status(w):
    if w.get("dol"):
        return f"Left {fmt_date(w['dol'])}"
    return "Needs fixing" if w.get("fix") else "Complete"


def workers_table(rows, picked, header_lines) -> Table:
    heads = chosen(WORKER_HEADS, picked)
    data = []
    for i, w in enumerate(rows, 1):
        d = dict(w)
        d.update(sr=i, code=worker_code(w), name=worker_name(w), own_name=w.get("name"), status=_status(w))
        data.append(d)
    cols = [Col(k, label, kind, width) for k, label, kind, width, _ in heads]
    many = len(cols) > 9
    return Table("workers", "Workers", "", cols, [Group("", data)], None, header_lines,
                 landscape=True, page="A3" if len(cols) > 14 else "A4", font_size=6.5 if many else 8)


def payroll_table(rows, picked, header_lines) -> Table:
    heads = chosen(PAYROLL_HEADS, picked)
    data = []
    for i, p in enumerate(rows, 1):
        d = p.to_dict()
        d["sr"] = i
        d["name"] = p.sheet_name or p.name
        data.append(d)
    cols = [Col(k, label, kind, width, k in PAYROLL_TOTALS) for k, label, kind, width, _ in heads]
    total = {c.key: sum((r.get(c.key) or 0) for r in data) for c in cols if c.total}
    many = len(cols) > 10
    return Table("payroll", "Payroll", "", cols, [Group("", data)], total, header_lines,
                 landscape=True, page="A3" if len(cols) > 16 else "A4", font_size=6.5 if many else 8)
