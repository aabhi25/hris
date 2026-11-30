"""EPFO bulk member (UAN) registration file and ESIC pending registrations.

The EPFO file is the portal's bulk registration upload: one line per member, 30 fields
separated by "#~#", dates as dd/mm/yyyy, Windows line endings, no line break after the
last line (same as the file KJS uploads, e.g. oct26.txt).
"""
from __future__ import annotations

import datetime as dt
import io
import re

from .util import days_in_month, parse_date

EPFO_HEADERS = [
    "UAN Number", "Prv MemberId", "Member Name", "Date of Birth", "DOJ", "Gender", "Father's/ Husband Name",
    "Relationship", "mobilenumber", "email id", "Nationality", "Wages", "Qualification", "Marital  Status",
    "Is international worker", "country of origin", "passport number", "Passport valid from ",
    "passport valid till", "Is physical handicap", "locomotive", "hearing ", "visual", "Bank Account Number",
    "IFSC Code", "Member Name", "PAN", "name as per PAN", "Aadhaar Number", "Name as on Aadhaar",
]
# Columns written as text in the Excel version (so leading zeros and long numbers survive).
EPFO_TEXT_COLS = {0, 8, 23, 24, 26, 28}
EPFO_DATE_COLS = {3, 4}

GENDER = {"male": "M", "m": "M", "female": "F", "f": "F", "other": "T", "transgender": "T", "t": "T"}
DIGITS = re.compile(r"\D")
IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


def _d(v) -> str:
    d = parse_date(v)
    return d.strftime("%d/%m/%Y") if d else ""


def _digits(v) -> str:
    return DIGITS.sub("", str(v or ""))


def _clean(v) -> str:
    """No field may contain the separator or a line break."""
    return re.sub(r"\s+", " ", str(v or "").replace("#~#", " ")).strip()


def _wage_at_joining(con, w) -> int:
    doj = w["doj"] or ""
    month = doj[:7] + "-01" if doj else None
    row = None
    if month:
        row = con.execute("SELECT basic, vda FROM wage_rates WHERE worker_id = ? AND effective_from <= ? "
                          "ORDER BY effective_from DESC LIMIT 1", (w["id"], month)).fetchone()
    if row is None:
        row = con.execute("SELECT basic, vda FROM wage_rates WHERE worker_id = ? ORDER BY effective_from LIMIT 1",
                          (w["id"],)).fetchone()
    return int(round((row["basic"] or 0) + (row["vda"] or 0))) if row else 0


def _scope_sql(scope: str, month: str, client_id, number_col: str, applicable_col: str):
    """scope 'missing': still working and without the number (any joining month);
    scope 'month': everyone who joined in the month, with or without the number."""
    sql = (f"SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
           f"WHERE w.{applicable_col} = 1")
    p = []
    if scope == "month":
        sql += " AND w.doj >= ? AND w.doj <= ?"
        p += [month, f"{month[:7]}-{days_in_month(month):02d}"]
    else:
        sql += f" AND (w.{number_col} IS NULL OR w.{number_col} = '') AND (w.dol IS NULL OR w.dol = '')"
    if client_id:
        sql += " AND w.client_id = ?"
        p.append(client_id)
    return sql + " ORDER BY w.doj, COALESCE(w.register_sr, 99999), w.id", p


# ---------------------------------------------------------------- EPFO

def epfo_rows(con, month: str, client_id=None, scope: str = "missing") -> list[dict]:
    sql, p = _scope_sql(scope, month, client_id, "uan", "pf_applicable")
    out = []
    for w in con.execute(sql, p).fetchall():
        w = dict(w)
        name = _clean(w["name"])
        uan = _digits(w["uan"])
        bank, ifsc = _digits(w["bank_account"]), _clean(w["ifsc"]).upper()
        aadhaar = _digits(w["aadhaar"])
        fields = [
            uan, "", name, _d(w["dob"]), _d(w["doj"]), GENDER.get((w["gender"] or "").strip().lower(), ""),
            _clean(w["father_name"]), (w["relation"] or "F").upper()[:1], _digits(w["mobile"]),
            _clean(w["email"]), "INDIAN", str(_wage_at_joining(con, w)), _clean(w["qualification"]),
            (w["marital_status"] or "U").upper()[:1], "N", "", "", "", "", "N", "", "", "",
            # PAN is left blank, as in KJS's own uploads: a PAN whose name differs from Aadhaar gets rejected.
            bank, ifsc, name if bank else "", "", "", aadhaar, name if aadhaar else "",
        ]
        block, warn = [], []
        if not name:
            block.append("name")
        if not fields[3]:
            block.append("date of birth")
        if not fields[4]:
            block.append("date of joining")
        if not fields[5]:
            block.append("gender")
        if not fields[6]:
            block.append("father / husband name")
        if len(aadhaar) != 12:
            block.append("Aadhaar (12 digits)")
        if uan and len(uan) != 12:
            block.append("UAN must be 12 digits")
        if fields[11] == "0":
            block.append("wage rate")
        if not (9 <= len(bank) <= 18):
            warn.append("bank account")
        if not IFSC.match(ifsc):
            warn.append("IFSC")
        if len(fields[8]) != 10:
            warn.append("mobile")
        out.append(dict(worker=w, fields=fields, block=block, warn=warn, ok=not block))
    return out


def epfo_text(rows: list[dict]) -> bytes:
    lines = ["#~#".join(r["fields"]) for r in rows if r["ok"]]
    return "\r\n".join(lines).encode("utf-8")


def epfo_xlsx(rows: list[dict]) -> bytes:
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("UAN-Bulk-Registration-File")
    txt = wb.add_format({"num_format": "@"})
    dfmt = wb.add_format({"num_format": "dd/mm/yyyy"})
    for j, h in enumerate(EPFO_HEADERS):
        ws.write_string(0, j, h)
        ws.set_column(j, j, max(10, min(26, len(h) + 2)))
    i = 1
    for r in rows:
        if not r["ok"]:
            continue
        for j, v in enumerate(r["fields"]):
            if v == "":
                continue
            if j in EPFO_DATE_COLS:
                d = dt.datetime.strptime(v, "%d/%m/%Y")
                ws.write_datetime(i, j, d, dfmt)
            elif j == 11:
                ws.write_number(i, j, int(v))
            elif j in EPFO_TEXT_COLS:
                ws.write_string(i, j, v, txt)
            else:
                ws.write_string(i, j, v)
        i += 1
    wb.close()
    return buf.getvalue()


# ---------------------------------------------------------------- ESIC

ESIC_HEADERS = ["Employee ID", "Client code", "Name (as on Aadhaar)", "Father / Husband name", "Relation",
                "Date of birth", "Gender", "Marital status", "Date of joining", "Mobile", "Aadhaar",
                "Bank account", "IFSC", "Monthly wages", "Permanent address", "Local address", "Company"]


def esic_rows(con, month: str, client_id=None, scope: str = "missing") -> list[dict]:
    sql, p = _scope_sql(scope, month, client_id, "esic_ip", "esi_applicable")
    out = []
    for w in con.execute(sql, p).fetchall():
        w = dict(w)
        rel = {"F": "Father", "H": "Husband"}.get((w["relation"] or "F").upper(), "Father")
        mar = {"U": "Unmarried", "M": "Married", "W": "Widowed", "D": "Divorced"}.get(
            (w["marital_status"] or "U").upper(), "Unmarried")
        values = [w["emp_id"] or "", w["code"] or "", w["name"] or "", w["father_name"] or "", rel,
                  _d(w["dob"]), w["gender"] or "", mar, _d(w["doj"]), _digits(w["mobile"]), _digits(w["aadhaar"]),
                  _digits(w["bank_account"]), (w["ifsc"] or "").upper(), _wage_at_joining(con, w),
                  w["permanent_address"] or "", w["local_address"] or "", w["client_name"] or ""]
        missing = [lbl for lbl, v in (("date of birth", values[5]), ("Aadhaar", values[10]),
                                      ("father / husband name", values[3]), ("mobile", values[9])) if not v]
        out.append(dict(worker=w, values=values, missing=missing))
    return out


def esic_xlsx(rows: list[dict]) -> bytes:
    from .output import rows_xlsx
    return rows_xlsx("ESIC registration", ESIC_HEADERS, [r["values"] for r in rows])
