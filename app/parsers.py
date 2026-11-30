"""Readers for the client's attendance / overtime reports and advance lists.

Input is a list of rows (lists of cell values) taken from a pasted block of
Excel cells (tab separated), a CSV, or an uploaded .xlsx / .xls file.
The reports look like:

    Monthly Attendance Report from : 1st Sep 2026 : To : 30th Sep 2026
    Location : Haridwar
    Sr.No | Code | Name | 01 | 02 | ... | 30 | Present | OT
    Department : Materials
    1 | 690000001 | WORKER NAME | P | HL | ... | 26 | 0
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re

from .util import parse_date, month_start

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_TITLE_WORDS = re.compile(r"from\s*:?\s*(\d{1,2})(?:st|nd|rd|th)?[\s\-/.]+([A-Za-z]{3,9}|\d{1,2})[\s\-/.,]+(\d{4})",
                          re.IGNORECASE)


# ---------------------------------------------------------------- reading input

def rows_from_text(text: str) -> list[list]:
    """Pasted cells from Excel arrive tab-separated; fall back to CSV."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if "\t" in text:
        return [line.split("\t") for line in text.split("\n")]
    return [r for r in csv.reader(io.StringIO(text))]


def rows_from_file(filename: str, data: bytes) -> list[list]:
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    if name.endswith(".xls"):
        try:
            import xlrd
        except ImportError as e:  # pragma: no cover
            raise ValueError("Old .xls files need the 'xlrd' package; save the file as .xlsx instead.") from e
        book = xlrd.open_workbook(file_contents=data)
        sh = book.sheet_by_index(0)
        out = []
        for i in range(sh.nrows):
            row = []
            for j, c in enumerate(sh.row(i)):
                if c.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate.xldate_as_datetime(c.value, book.datemode))
                else:
                    row.append(c.value)
            out.append(row)
        return out
    return rows_from_text(data.decode("utf-8-sig", errors="replace"))


# ---------------------------------------------------------------- helpers

def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().replace(",", ""))
    except ValueError:
        return None


def _cell(row, i):
    return row[i] if i < len(row) else None


def _code(v) -> str:
    s = _s(v)
    if re.match(r"^\d+\.0+$", s):
        s = s.split(".")[0]
    return s


EMP_ID = re.compile(r"^[A-Za-z]{1,8}\d{3,}$")


def _is_worker_ref(v) -> bool:
    """A client code (6+ digit number) or one of our employee IDs (e.g. KJS00012)."""
    return _is_code(v) or bool(EMP_ID.match(_s(v)))


def _is_code(v) -> bool:
    n = _num(v)
    return n is not None and n > 100000


def title_month(text: str) -> str | None:
    """'Monthly Attendance Report from : 1st Sep 2026 : To : ...' -> '2026-09-01'."""
    m = _TITLE_WORDS.search(text or "")
    if not m:
        return None
    mon = m.group(2)
    if mon.isdigit():
        mi = int(mon)
    else:
        mi = MONTHS.get(mon[:3].lower())
    if not mi or not 1 <= mi <= 12:
        return None
    return f"{int(m.group(3)):04d}-{mi:02d}-01"


def _row_text(row) -> str:
    return " ".join(_s(c) for c in row if _s(c))


# ---------------------------------------------------------------- attendance

def parse_attendance(rows: list[list], default_month: str | None = None) -> dict:
    """Returns {'months': {...}, 'records': [...], 'ignored': [...]}.

    record = {month, code, name, days: [31 codes], present: float|None, line}
    """
    month = month_start(default_month) if default_month else None
    present_idx = None
    dept = ""
    records, ignored = [], []
    for ln, row in enumerate(rows, 1):
        row = list(row or [])
        first = _s(_cell(row, 0))
        text = _row_text(row)
        if not text:
            continue
        if "attendance report" in text.lower() or ("from" in first.lower() and title_month(first)):
            m = title_month(text)
            if m:
                month = m
                present_idx = None
                dept = ""
            continue
        if _s(_cell(row, 1)).upper() == "CODE":
            present_idx = None
            for i in range(3, min(len(row), 39)):
                if _s(row[i]).lower().startswith("present"):
                    present_idx = i
                    break
            continue
        if first.upper().startswith("DEPARTMENT"):
            dept = re.split(r"[:\-]", first, maxsplit=1)[-1].strip()
            continue
        if month and _is_code(_cell(row, 1)):
            days = []
            for d in range(31):
                days.append(_s(_cell(row, 3 + d)).upper())
            present = _num(_cell(row, present_idx)) if present_idx is not None else None
            records.append(dict(month=month, code=_code(row[1]),
                                name=_s(_cell(row, 2)), days=days, present=present, client_department=dept, line=ln))
            continue
        if _num(_cell(row, 0)) is not None and _s(_cell(row, 1)):
            ignored.append(dict(line=ln, text=text[:120],
                                reason="No month found above this row" if not month else "Code not understood"))
    months = {}
    for r in records:
        months[r["month"]] = months.get(r["month"], 0) + 1
    return dict(months=months, records=records, ignored=ignored)


# ---------------------------------------------------------------- overtime

def parse_overtime(rows: list[list], default_month: str | None = None) -> dict:
    """record = {month, code, name, designation, hours, line}. Rows with 0 hours are skipped."""
    month = month_start(default_month) if default_month else None
    ot_idx = 4
    records, ignored = [], []
    for ln, row in enumerate(rows, 1):
        row = list(row or [])
        first = _s(_cell(row, 0))
        text = _row_text(row)
        if not text:
            continue
        if "overtime report" in text.lower() or ("from" in first.lower() and title_month(first)):
            m = title_month(text)
            if m:
                month = m
                ot_idx = 4
            continue
        if _s(_cell(row, 1)).upper() == "CODE":
            ot_idx = 4
            for i in range(3, min(len(row), 8)):
                if _s(row[i]).upper().startswith("OT"):
                    ot_idx = i
                    break
            continue
        if month and _is_code(_cell(row, 1)):
            hours = _num(_cell(row, ot_idx)) or 0
            if hours > 0:
                records.append(dict(month=month, code=_code(row[1]),
                                    name=_s(_cell(row, 2)), designation=_s(_cell(row, 3)), hours=hours, line=ln))
            continue
        if _num(_cell(row, 0)) is not None and _s(_cell(row, 1)):
            ignored.append(dict(line=ln, text=text[:120],
                                reason="No month found above this row" if not month else "Code not understood"))
    months = {}
    for r in records:
        months[r["month"]] = months.get(r["month"], 0) + 1
    return dict(months=months, records=records, ignored=ignored)


# ---------------------------------------------------------------- advances / deductions

LEDGER_COLUMNS = ["Date", "Employee Code", "Name", "Type", "Amount", "Particulars", "Wage month",
                  "Show-cause given?", "Explanation heard on", "Approved by"]


def parse_ledger(rows: list[list]) -> dict:
    from .payroll import classify_ledger_type
    records, ignored = [], []
    for ln, row in enumerate(rows, 1):
        row = list(row or []) + [None] * 10
        if not _row_text(row):
            continue
        code_cell = row[1]
        if "code" in _s(code_cell).lower():
            continue
        amount = _num(row[4])
        if not _is_worker_ref(code_cell) or amount is None or amount == 0:
            ignored.append(dict(line=ln, text=_row_text(row)[:120],
                                reason="Code must be an employee ID (e.g. KJS00012) or the client's code, and Amount a number"))
            continue
        d = parse_date(row[0]) if not isinstance(row[0], (dt.date, dt.datetime)) else (
            row[0].date() if isinstance(row[0], dt.datetime) else row[0])
        wm = parse_date(row[6]) if not isinstance(row[6], (dt.date, dt.datetime)) else row[6]
        wage_month = month_start(wm) if wm else (month_start(d) if d else "")
        if not wage_month:
            ignored.append(dict(line=ln, text=_row_text(row)[:120], reason="Date or wage month missing"))
            continue
        ed = row[8]
        ed = ed.date() if isinstance(ed, dt.datetime) else (ed if isinstance(ed, dt.date) else parse_date(ed))
        records.append(dict(
            entry_date=d.isoformat() if d else None, code=_code(code_cell),
            name=_s(row[2]), entry_type=classify_ledger_type(_s(row[3])), amount=amount,
            particulars=_s(row[5]), wage_month=wage_month, show_cause=_s(row[7]),
            explanation_date=ed.isoformat() if ed else None, approved_by=_s(row[9]), line=ln))
    return dict(records=records, ignored=ignored)
