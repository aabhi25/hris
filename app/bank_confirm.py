"""Reading a bank advice sheet sent back after the bank has paid (the payment confirmation upload).

The bank's format is the one the app writes (see payouts.ADVICE_HEADS):
    AMOUNT | DEBIT A/C | IFSC CODE | BENIFICIARY BANK A/C NO | TYPE | NAME OF THE BENEFICIARIES | PLACE | SCHEME | SR NO
Columns are found by their headings, in any order, so a sheet made by hand also reads. AMOUNT and the
beneficiary account are needed; an employee code column (EMP CODE, EMPLOYEE ID, CODE ...) is used for
matching when present, so a line with a code and no account still matches. A row with an
amount but no account, name or code (the SUM row at the bottom) is the total and is skipped.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import re

from .util import clean_code

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
_DATE_RE = re.compile(r"(\d{1,2})\s*[-./ ]?\s*([A-Za-z]{3,9})\s*[-./ ]?\s*(\d{2,4})")


class BadSheet(ValueError):
    """The file is not a bank advice sheet; the message says why."""


def _head(v) -> str:
    return re.sub(r"\s+", " ", str(v or "").replace("\xa0", " ")).strip().upper()


def _column(head: str) -> str | None:
    h = head.replace(".", "").replace("_", " ")
    if not h:
        return None
    if "DEBIT" in h:
        return "debit"
    if "IFSC" in h:
        return "ifsc"
    if h.startswith("AMOUNT") or h in ("AMT", "NET AMOUNT", "BONUS AMOUNT"):
        return "amount"
    if "A/C" in h or "ACCOUNT" in h or "ACC NO" in h or h in ("AC NO", "BANK AC NO"):
        return "account"
    if "NAME" in h:
        return "name"
    if h in ("SR NO", "SR", "S NO", "SL NO", "SI NO", "SNO", "SRNO", "SERIAL NO"):
        return "sr"
    if h in ("CODE", "EMP CODE", "EMPLOYEE CODE", "EMPLOYEE'S CODE", "EMP ID", "EMPLOYEE ID", "EMPID", "EMPCODE",
             "WORKER CODE", "KJS ID", "ID"):
        return "code"
    if h == "SCHEME":
        return "scheme"
    return None


def account_text(v) -> str:
    """Account numbers as text: '0012345678901' stays as it is; a number cell 12345678901.0 -> '12345678901'."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"[\s'\-]", "", str(v)).upper()


def account_key(acc: str) -> str:
    """For matching: Excel drops leading zeros from an account typed as a number, so ignore them."""
    return (acc or "").lstrip("0")


def _amount(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return None


def sheet_date(title: str) -> str | None:
    """'10 DEc 26' -> '2026-12-10'."""
    m = _DATE_RE.search(title or "")
    if not m:
        return None
    mon = MONTHS.get(m.group(2)[:3].lower())
    if not mon:
        return None
    y = int(m.group(3))
    y = y + 2000 if y < 100 else y
    try:
        return dt.date(y, mon, int(m.group(1))).isoformat()
    except ValueError:
        return None


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse(data: bytes) -> dict:
    """{sheets: [...], date, lines: [{sheet, line_no, amount, ifsc, account, name, sr, code, bad}]}.

    Raises BadSheet when no sheet has an AMOUNT column and a beneficiary account column.
    """
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:                     # noqa: BLE001 - any unreadable file
        raise BadSheet("That file could not be read as an Excel workbook (.xlsx).") from e
    lines, sheets = [], []
    for ws in wb.worksheets:
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
        cols, h = None, None
        for i, row in enumerate(grid[:15]):
            found = {}
            for j, v in enumerate(row):
                k = _column(_head(v))
                if k and k not in found:
                    found[k] = j
            if "amount" in found and "account" in found:
                cols, h = found, i
                break
        if cols is None:
            continue
        sheets.append(ws.title)

        def cell(row, k):
            j = cols.get(k)
            return row[j] if j is not None and j < len(row) else None

        for i, row in enumerate(grid[h + 1:], start=h + 2):
            amount_raw = cell(row, "amount")
            acc = account_text(cell(row, "account"))
            name = re.sub(r"\s+", " ", str(cell(row, "name") or "")).strip()
            code = clean_code(cell(row, "code"))
            if not acc and not name and not code:
                continue                       # blank row, or the SUM row at the bottom
            sr = cell(row, "sr")
            sr = str(int(sr)) if isinstance(sr, float) and sr.is_integer() else str(sr or "").strip()
            amount = _amount(amount_raw)
            bad = None
            if amount is None or amount <= 0:
                bad = "No amount, or the amount is not a number."
            elif not acc and not code:
                bad = "No bank account number."
            elif acc and not acc.isdigit():
                bad = f"The account number \"{acc}\" is not all digits."
            lines.append(dict(sheet=ws.title, line_no=i, amount=amount, ifsc=str(cell(row, "ifsc") or "").strip().upper(),
                              account=acc, name=name, sr=sr, code=code, bad=bad))
    wb.close()
    if not sheets:
        raise BadSheet("No bank advice sheet found in that file. It needs a heading row with AMOUNT and "
                       "BENIFICIARY BANK A/C NO, like the advice sent to the bank.")
    if not lines:
        raise BadSheet("The bank advice sheet has headings but no workers under them.")
    return dict(sheets=sheets, date=next((d for d in map(sheet_date, sheets) if d), None), lines=lines)


def name_key(name: str) -> set:
    return {w for w in re.sub(r"[^A-Z ]", " ", (name or "").upper()).split() if len(w) > 1}


def names_agree(a: str, b: str) -> bool:
    """Loose: the bank sheet may shorten or re-spell a name; any shared word counts."""
    ka, kb = name_key(a), name_key(b)
    return not ka or not kb or bool(ka & kb)
