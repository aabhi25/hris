"""Report builders. Each returns a Table that renders to screen, Excel and PDF."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field

from .db import get_settings, rates_for
from .payroll import month_rows, totals, PayRow, FORM_REF
from .util import month_label, month_end, fmt_date, days_in_month, parse_date, worker_code


@dataclass
class Col:
    key: str
    label: str
    kind: str = "text"     # text | code | int | num | days | date | hours
    width: float = 1.0     # relative width for PDF
    total: bool = False


@dataclass
class Group:
    title: str
    rows: list
    total: dict | None = None


@dataclass
class Table:
    key: str
    title: str
    form_ref: str
    columns: list
    groups: list
    grand_total: dict | None = None
    header_lines: list = field(default_factory=list)   # [(label, value)]
    footer: str = ""
    landscape: bool = True
    page: str = "A4"
    font_size: float = 7
    signature_line: bool = False

    @property
    def row_count(self):
        return sum(len(g.rows) for g in self.groups)


def _sum(rows, cols):
    t = {}
    for c in cols:
        if c.total:
            t[c.key] = sum((r.get(c.key) or 0) for r in rows if isinstance(r.get(c.key), (int, float)))
    return t


def _header(con, client_id, month):
    s = get_settings(con)
    lines = [("Name and address of contractor", f"{s.get('company_name', '')}, {s.get('company_address', '')}")]
    if client_id:
        c = con.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        if c:
            lines.append(("Principal employer / establishment", c["principal_employer"] or c["name"]))
            lines.append(("Nature and location of work", f"{c['service_description'] or ''}, {c['location'] or ''}"))
    lines.append(("Wage period", f"{fmt_date(month)} to {fmt_date(month_end(month))} ({s.get('wage_period') or 'Monthly'})"))
    return lines


def _group_by(rows: list[PayRow], keyfn):
    groups = OrderedDict()
    for p in rows:
        groups.setdefault(keyfn(p), []).append(p)
    return groups


# ---------------------------------------------------------------- Form XVII

WAGES_COLS = [
    Col("sr", "S.No", "int", 0.5), Col("code", "Code", "code", 1.2), Col("name", "Name of workman", "text", 2.2),
    Col("father_name", "Father's / husband's name", "text", 2), Col("doj", "Date of joining", "date", 1.1),
    Col("mobile", "Mobile", "code", 1.2), Col("aadhaar", "Aadhaar", "code", 1.4),
    Col("bank_account", "Bank A/c", "code", 1.5), Col("ifsc", "IFSC", "code", 1.2),
    Col("esic_ip", "ESIC No", "code", 1.2), Col("uan", "UAN", "code", 1.4),
    Col("working_days", "Working days", "days", 0.7, True), Col("leave_days", "Leave", "days", 0.6, True),
    Col("total_days", "Total days", "days", 0.7, True),
    Col("basic_rate", "Rate: Basic", "num", 0.9), Col("vda_rate", "Rate: VDA", "num", 0.8),
    Col("total_rate", "Rate: Total", "num", 0.9),
    Col("basic_earned", "Earned: Basic", "num", 1, True), Col("vda_earned", "Earned: VDA", "num", 0.9, True),
    Col("pf_wages", "PF wages", "num", 1, True), Col("ot_actual", "OT hours", "hours", 0.7, True),
    Col("ot_paid_hours", "Prod. Ins. hrs (paid)", "hours", 0.8, True), Col("ot_amount", "Prod. Ins. amount", "num", 0.9, True),
    Col("gross", "Gross amount", "num", 1, True), Col("pf", "PF 12%", "num", 0.8, True),
    Col("esi", "ESI 0.75%", "num", 0.8, True), Col("other_ded", "Bus / adv. / fine", "num", 0.9, True),
    Col("total_deduction", "Total deduction", "num", 0.9, True), Col("net", "Net amount paid", "num", 1, True),
    Col("sign", "Signature / thumb", "text", 1.3),
]


def _wage_dict(p: PayRow, sr: int) -> dict:
    d = p.to_dict() if hasattr(p, "to_dict") else dict(p)
    d["sr"] = sr
    d["other_ded"] = p.bus + p.advance_recovery + p.other_deduction
    d["sign"] = ""
    return d


def form_xvii(con, month, client_id):
    rows = month_rows(con, month, client_id)
    groups = []
    sr = 0
    all_rows = []
    by = _group_by(rows, lambda p: (p.client_name, p.department or "-"))
    for (cname, dept), ps in by.items():
        drows = []
        for p in ps:
            sr += 1
            drows.append(_wage_dict(p, sr))
        all_rows += drows
        title = f"Department: {dept}" + ("" if client_id else f"   ({cname})")
        groups.append(Group(title, drows, _sum(drows, WAGES_COLS)))
    return Table("wages", "Register of Wages", "Form XVII (CLRA) / Form IV (Code on Wages) / Form XV (OSH)",
                 WAGES_COLS, groups, _sum(all_rows, WAGES_COLS), _header(con, client_id, month),
                 page="A3", font_size=6.2, signature_line=True,
                 footer="Certified that the amounts shown were paid to the workmen in my presence.")


# ---------------------------------------------------------------- Muster roll

def muster(con, month, client_id):
    rows = month_rows(con, month, client_id)
    dim = days_in_month(month)
    cols = [Col("sr", "Sr", "int", 0.5), Col("code", "Code", "code", 1.3), Col("name", "Name", "text", 2.4)]
    cols += [Col(f"d{i}", f"{i:02d}", "text", 0.42) for i in range(1, dim + 1)]
    cols += [Col("present", "Present", "days", 0.7, True), Col("leave_days", "PL", "days", 0.5, True),
             Col("ot_actual", "OT", "hours", 0.5, True)]
    groups, all_rows = [], []
    by = _group_by(sorted(rows, key=lambda p: (p.client_name, p.client_department, p.register_sr)),
                   lambda p: (p.client_name, p.client_department or "-"))
    for (cname, dept), ps in by.items():
        g = []
        for i, p in enumerate(ps, 1):
            d = {"sr": i, "code": p.code, "name": getattr(p, "sheet_name", "") or p.name, "present": p.working_days, "leave_days": p.leave_days,
                 "ot_actual": p.ot_actual}
            for n in range(1, dim + 1):
                d[f"d{n}"] = (p.days[n - 1] if n - 1 < len(p.days) else "") or ""
            g.append(d)
        all_rows += g
        groups.append(Group(f"Department: {dept}" + ("" if client_id else f"   ({cname})"), g, _sum(g, cols)))
    return Table("muster", "Muster Roll", "Form XVI (CLRA) / Form IX (Code on Wages) / Form XIV (OSH)",
                 cols, groups, _sum(all_rows, cols), _header(con, client_id, month), font_size=6)


# ---------------------------------------------------------------- Overtime

def overtime(con, month, client_id):
    rows = [p for p in month_rows(con, month, client_id) if p.ot_actual]
    r = rates_for(con, month)
    cols = [Col("sr", "Sr", "int", 0.5), Col("code", "Code", "code", 1.2), Col("name", "Name", "text", 2.4),
            Col("designation", "Designation", "text", 1.5), Col("department", "Department", "text", 1.5),
            Col("total_rate", "Monthly rate", "num", 1), Col("ot_actual", "Actual OT hours", "hours", 1, True),
            Col("ot_paid_hours", "Paid hours", "hours", 1, True), Col("rate_hr", "Rate per paid hour", "num", 1),
            Col("ot_amount", "OT amount", "num", 1, True)]
    out = []
    for i, p in enumerate(rows, 1):
        d = p.to_dict()
        d["sr"] = i
        d["rate_hr"] = round(p.total_rate / r["basis_days"] / (8 / r["ot_multiple"]), 2)
        out.append(d)
    return Table("overtime", "Register of Overtime", "Form XXIII (CLRA) / Form IV (Code on Wages) / Form XV (OSH)",
                 cols, [Group("", out)], _sum(out, cols), _header(con, client_id, month), landscape=False,
                 footer=(f"Paid hours = actual OT hours / {r['ot_divisor']:g}, rounded up to {r['ot_step']:g} hour; "
                         f"rate per paid hour = monthly rate / {r['basis_days']:g} / {8 / r['ot_multiple']:g}."))


# ---------------------------------------------------------------- Advances

def advances(con, month, client_id):
    rows = [p for p in month_rows(con, month, client_id)
            if p.advance_opening or p.advance_given or p.advance_recovery or p.bus or p.other_deduction]
    cols = [Col("sr", "Sr", "int", 0.5), Col("code", "Code", "code", 1.2), Col("name", "Name", "text", 2.4),
            Col("designation", "Designation", "text", 1.4), Col("advance_opening", "Opening balance", "num", 1, True),
            Col("advance_given", "Advance given", "num", 1, True),
            Col("advance_recovery", "Recovered this month", "num", 1, True),
            Col("advance_closing", "Closing balance", "num", 1, True), Col("bus", "Bus deduction", "num", 1, True),
            Col("other_deduction", "Fine / damage / other", "num", 1, True)]
    out = []
    for i, p in enumerate(rows, 1):
        d = p.to_dict()
        d["sr"] = i
        out.append(d)
    return Table("advances", "Register of Advances and Deductions", "Form XXII (CLRA) / Form IV (Code on Wages)",
                 cols, [Group("", out)], _sum(out, cols), _header(con, client_id, month))


# ---------------------------------------------------------------- Register of fines/deductions/advances/OT (entries)

def entries(con, month, client_id):
    params = [month]
    sql = ("SELECT l.*, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.name, w.designation FROM ledger l JOIN workers w ON w.id = l.worker_id "
           "WHERE l.wage_month = ?")
    if client_id:
        sql += " AND w.client_id = ?"
        params.append(client_id)
    out = []
    for r in con.execute(sql + " ORDER BY l.entry_date, w.name", params):
        out.append(dict(date=r["entry_date"], code=r["code"], name=r["name"], designation=r["designation"],
                        type=r["entry_type"], form=FORM_REF.get(r["entry_type"], ""), particulars=r["particulars"],
                        show_cause=r["show_cause"], explanation=r["explanation_date"], hours=None, amount=r["amount"],
                        approved_by=r["approved_by"]))
    for p in month_rows(con, month, client_id):
        if p.ot_actual:
            out.append(dict(date=month_end(month), code=p.code, name=p.name, designation=p.designation,
                            type="Overtime", form=FORM_REF["Overtime"], particulars="OT as per client OT report",
                            show_cause="", explanation=None, hours=p.ot_actual, amount=p.ot_amount, approved_by=""))
    if not out:
        out.append(dict(date=None, code="", name="NIL", designation="", type="", form="", particulars="No entries this month",
                        show_cause="", explanation=None, hours=None, amount=None, approved_by=""))
    for i, d in enumerate(out, 1):
        d["sr"] = i
    cols = [Col("sr", "Sl", "int", 0.4), Col("date", "Date", "date", 0.9), Col("code", "Code", "code", 1.1),
            Col("name", "Name", "text", 2), Col("designation", "Designation", "text", 1.2),
            Col("type", "Type", "text", 1.4), Col("form", "Form (CLRA | Code)", "text", 0.9),
            Col("particulars", "Particulars", "text", 2.4), Col("show_cause", "Show-cause given", "text", 0.8),
            Col("explanation", "Explanation heard on", "date", 0.9), Col("hours", "OT hours", "hours", 0.6, True),
            Col("amount", "Amount", "num", 0.9, True), Col("approved_by", "Approved by", "text", 1)]
    return Table("entries", "Register of Fines, Deductions, Advances and Overtime",
                 "Forms XX, XXI, XXII, XXIII (CLRA) / Form IV (Code on Wages)", cols, [Group("", out)],
                 _sum(out, cols), _header(con, client_id, month))


# ---------------------------------------------------------------- Bank advice

def bank_advice(con, month, client_id):
    rows = [p for p in month_rows(con, month, client_id) if p.net > 0]
    cols = [Col("sr", "Sr", "int", 0.5), Col("code", "Employee code", "code", 1.2), Col("name", "Name", "text", 2.5),
            Col("bank_account", "Bank A/c no.", "code", 1.8), Col("ifsc", "IFSC", "code", 1.3),
            Col("net", "Net amount (Rs)", "num", 1.2, True), Col("client_name", "Company", "text", 1.5)]
    out = []
    for i, p in enumerate(rows, 1):
        d = p.to_dict()
        d["sr"] = i
        out.append(d)
    s = get_settings(con)
    hdr = [("From", s.get("company_name", "")), ("Bank", f"{s.get('bank_name') or ''} {s.get('bank_branch') or ''}".strip()),
           ("Debit account", s.get("bank_account") or ""), ("Salary for", month_label(month, True))]
    return Table("bank", "Bank Advice: Salary Transfer", "", cols, [Group("", out)], _sum(out, cols), hdr,
                 landscape=False, font_size=8,
                 footer="Please transfer the amounts above to the accounts listed and debit our account.")


# ---------------------------------------------------------------- EPFO ECR / ESIC

def ecr(con, month, client_id):
    rows = [p for p in month_rows(con, month, client_id) if p.pf_applicable and p.total_days > 0]
    cols = [Col("uan", "UAN", "code", 1.4), Col("name", "Member name", "text", 2.2), Col("gross", "Gross wages", "int", 1),
            Col("ecr_epf_wages", "EPF wages", "int", 1), Col("ecr_eps_wages", "EPS wages", "int", 1),
            Col("ecr_edli_wages", "EDLI wages", "int", 1), Col("pf", "EE share", "int", 0.9, True),
            Col("eps", "EPS contribution", "int", 0.9, True), Col("er_epf", "ER share", "int", 0.9, True),
            Col("ncp_days", "NCP days", "days", 0.7), Col("refund", "Refund of advances", "int", 0.8),
            Col("code", "Employee code", "code", 1.2)]
    out = []
    for p in rows:
        d = p.to_dict()
        d["refund"] = 0
        out.append(d)
    return Table("ecr", "EPFO ECR Upload", "Electronic Challan cum Return", cols, [Group("", out)], _sum(out, cols),
                 [("Establishment code", get_settings(con).get("epf_code", "")), ("Wage month", month_label(month, True))],
                 footer="Check the file against the current EPFO ECR format before uploading.")


def ecr_text(table: Table) -> str:
    lines = []
    for g in table.groups:
        for r in g.rows:
            vals = [r["uan"], r["name"], r["gross"], r["ecr_epf_wages"], r["ecr_eps_wages"], r["ecr_edli_wages"],
                    r["pf"], r["eps"], r["er_epf"], r["ncp_days"], r["refund"]]
            lines.append("#~#".join(_ecr_val(v) for v in vals))
    return "\n".join(lines) + "\n"


def _ecr_val(v):
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else f"{v:g}"
    return str(v if v is not None else "")


def esic(con, month, client_id):
    rows = [p for p in month_rows(con, month, client_id) if p.esi_applicable]
    cols = [Col("esic_ip", "IP Number", "code", 1.3), Col("name", "IP Name", "text", 2.2),
            Col("total_days", "No. of days", "days", 0.8), Col("gross", "Total monthly wages", "int", 1, True),
            Col("reason", "Reason code", "text", 0.8), Col("lwd", "Last working day", "date", 1),
            Col("esi", "Employee contribution", "int", 1, True), Col("er_esi", "Employer contribution", "int", 1, True),
            Col("code", "Employee code", "code", 1.2)]
    out = []
    for p in rows:
        d = p.to_dict()
        w = con.execute("SELECT dol FROM workers WHERE id = ?", (p.worker_id,)).fetchone()
        left = w and w["dol"] and w["dol"][:7] == month[:7]
        d["reason"] = 2 if left else (1 if p.total_days == 0 else 0)
        d["lwd"] = w["dol"] if left else None
        out.append(d)
    return Table("esic", "ESIC Monthly Contribution Upload", "", cols, [Group("", out)], _sum(out, cols),
                 [("ESIC code", get_settings(con).get("esic_code", "")), ("Wage month", month_label(month, True))],
                 footer="Reason codes: 0 = working, 1 = no work this month, 2 = left service. "
                        "Check against the current ESIC template before uploading.")


# ---------------------------------------------------------------- Workmen register

def workmen(con, month, client_id):
    sql = "SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id WHERE 1=1"
    p = []
    if client_id:
        sql += " AND w.client_id = ?"
        p.append(client_id)
    out = []
    for i, w in enumerate(con.execute(sql + " ORDER BY COALESCE(w.register_sr, 99999), w.id", p), 1):
        d = dict(w)
        d["code"] = worker_code(d)
        dob = parse_date(w["dob"])
        d["age"] = (parse_date(month_end(month)).year - dob.year) if dob else ""
        r = con.execute("SELECT basic + vda t FROM wage_rates WHERE worker_id = ? AND effective_from <= ? "
                        "ORDER BY effective_from DESC LIMIT 1", (w["id"], month)).fetchone()
        d["rate"] = r["t"] if r else None
        d["sr"] = i
        d["sign"] = ""
        out.append(d)
    cols = [Col("sr", "Sl", "int", 0.4), Col("code", "Code", "code", 1.1), Col("name", "Name of workman", "text", 1.8),
            Col("father_name", "Father's / husband's name", "text", 1.6), Col("gender", "Sex", "text", 0.6),
            Col("dob", "Date of birth", "date", 0.9), Col("age", "Age", "int", 0.4),
            Col("designation", "Designation", "text", 1.1), Col("client_name", "Principal employer / site", "text", 1.3),
            Col("permanent_address", "Permanent address", "text", 1.8), Col("local_address", "Local address", "text", 1.4),
            Col("doj", "Date of commencement", "date", 0.9), Col("dol", "Date of termination", "date", 0.9),
            Col("leaving_reason", "Reason", "text", 1), Col("rate", "Rate of wages", "num", 0.8),
            Col("uan", "UAN", "code", 1.2), Col("esic_ip", "ESIC IP", "code", 1.1), Col("aadhaar", "Aadhaar", "code", 1.2),
            Col("sign", "Signature", "text", 1)]
    return Table("workmen", "Register of Workmen", "Form XIII (CLRA) / Form I (Code on Wages) / Form XIII (OSH)",
                 cols, [Group("", out)], None, _header(con, client_id, month)[:2], page="A3", font_size=6.2)


REPORTS = OrderedDict([
    ("wages", dict(title="Register of Wages", form="Form XVII / IV / XV", fn=form_xvii, group="Registers",
                   desc="Every worker's days, rates, earnings, deductions and net pay, by department.")),
    ("muster", dict(title="Muster Roll", form="Form XVI / IX / XIV", fn=muster, group="Registers",
                    desc="Day-by-day attendance in the client's report layout.")),
    ("overtime", dict(title="Register of Overtime", form="Form XXIII / IV / XV", fn=overtime, group="Registers",
                      desc="Actual and paid OT hours with amounts.")),
    ("advances", dict(title="Register of Advances", form="Form XXII / IV", fn=advances, group="Registers",
                      desc="Opening balance, given, recovered and closing balance per worker.")),
    ("entries", dict(title="Register of Fines, Deductions, Advances and OT", form="Forms XX-XXIII", fn=entries,
                     group="Registers", desc="Every entry of the month, with a NIL entry when there are none.")),
    ("workmen", dict(title="Register of Workmen", form="Form XIII / I", fn=workmen, group="Registers",
                     desc="One line per worker with personal and employment details.")),
    ("bank", dict(title="Bank Advice", form="", fn=bank_advice, group="Payments and uploads",
                  desc="Everyone's net pay in one letter. To pay only those not yet paid, and keep track, use Salary payments.")),
    ("ecr", dict(title="EPFO ECR Upload", form="ECR text file", fn=ecr, group="Payments and uploads",
                 desc="PF contributions in the #~# text format for the EPFO portal.")),
    ("esic", dict(title="ESIC Upload", form="Monthly contribution", fn=esic, group="Payments and uploads",
                  desc="IP number, days and wages for the ESIC portal.")),
])
