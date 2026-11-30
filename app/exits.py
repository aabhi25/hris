"""Workers who have stopped coming, and the EPFO bulk exit file.

A worker is "missing" when they were on the previous attendance sheet but are not on the
latest one, and have no date of leaving yet. Their last working day is the last day the
previous sheet shows them at work (P, HF or OD).

EPFO bulk exit upload (Member > Exit - Bulk on the unified portal): a text file with one
line per member, UAN#~#ExitDate#~#ExitReasonCode, the date as DD/MM/YYYY, no header line.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re

from .db import audit
from .util import days_in_month

# EPFO reason codes for leaving service. C is the usual one (resigned / left / short service).
EXIT_REASONS = [
    ("C", "Cessation: resigned or left (short service)"),
    ("S", "Superannuation"),
    ("R", "Retirement"),
    ("D", "Death in service"),
    ("P", "Permanent disablement"),
]
REASON_LABEL = dict(EXIT_REASONS)
REASON_SHORT = {"C": "Left", "S": "Superannuation", "R": "Retirement", "D": "Death", "P": "Disablement"}
WORKED = ("P", "HF", "OD")


def sheet_months(con, client_id=None):
    """(latest month with attendance, the month before it that has attendance)."""
    p = []
    sql = "SELECT DISTINCT a.month FROM attendance a JOIN workers w ON w.id = a.worker_id WHERE 1=1"
    if client_id:
        sql += " AND COALESCE(a.client_id, w.client_id) = ?"
        p = [client_id]
    months = [r[0] for r in con.execute(sql + " ORDER BY a.month DESC LIMIT 2", p)]
    latest = months[0] if months else None
    previous = months[1] if len(months) > 1 else None
    return latest, previous


def last_working_day(days: list, month: str):
    """Last day of the month the worker was at work; else the last day with any code other than A/WO."""
    y, m = int(month[:4]), int(month[5:7])
    days = (days or [])[:days_in_month(month)]        # ignore codes beyond the end of the month
    best = None
    for i, code in enumerate(days):
        c = (code or "").strip().upper()
        if c in WORKED:
            best = i
    if best is None:
        for i, code in enumerate(days):
            c = (code or "").strip().upper()
            if c and c not in ("A", "WO"):
                best = i
    if best is None:
        return None
    try:
        return dt.date(y, m, best + 1).isoformat()
    except ValueError:
        return None


def missing_workers(con, client_id=None) -> dict:
    latest, previous = sheet_months(con, client_id)
    out = dict(latest=latest, previous=previous, rows=[])
    if not latest or not previous:
        return out
    sql = ("SELECT w.*, c.name client_name, a.days prev_days, a.client_present prev_present FROM workers w "
           "JOIN attendance a ON a.worker_id = w.id AND a.month = ? "
           "LEFT JOIN clients c ON c.id = w.client_id "
           "WHERE (w.dol IS NULL OR w.dol = '') "
           "AND NOT EXISTS (SELECT 1 FROM attendance b WHERE b.worker_id = w.id AND b.month = ?)")
    p = [previous, latest]
    if client_id:
        sql += " AND COALESCE(a.client_id, w.client_id) = ?"
        p.append(client_id)
    for w in con.execute(sql + " ORDER BY w.name", p).fetchall():
        w = dict(w)
        days = json.loads(w.pop("prev_days") or "[]")
        out["rows"].append(dict(worker=w, last_day=last_working_day(days, previous),
                                worked_days=sum(1 for d in days if (d or "").upper() in WORKED)))
    return out


def mark_exit(con, wid: int, dol: str, code: str, reason: str | None = None) -> bool:
    if code not in REASON_LABEL:
        code = "C"
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w or not dol:
        return False
    text = reason or REASON_LABEL[code].split(":")[0]
    con.execute("UPDATE workers SET dol = ?, leaving_reason = ?, exit_reason_code = ?, epf_exit_uploaded_on = NULL, "
                "updated_at = datetime('now','localtime') WHERE id = ?", (dol, text, code, wid))
    audit(con, "worker", wid, "leave", {"dol": dol, "reason": text, "epfo_code": code})
    return True


# ---------------------------------------------------------------- EPFO bulk exit file

def _ddmmyyyy(iso):
    return dt.date.fromisoformat(iso).strftime("%d/%m/%Y")


def exit_file_rows(con, client_id=None) -> list[dict]:
    """Workers marked as left and not yet sent to EPFO."""
    sql = ("SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
           "WHERE w.dol IS NOT NULL AND w.dol <> '' AND w.pf_applicable = 1 "
           "AND (w.epf_exit_uploaded_on IS NULL OR w.epf_exit_uploaded_on = '')")
    p = []
    if client_id:
        sql += " AND w.client_id = ?"
        p.append(client_id)
    out = []
    for w in con.execute(sql + " ORDER BY w.dol, w.name", p).fetchall():
        w = dict(w)
        uan = re.sub(r"\D", "", w["uan"] or "")
        code = w["exit_reason_code"] or "C"
        problem = None if len(uan) == 12 else "no UAN: cannot be exited on EPFO"
        out.append(dict(worker=w, uan=uan, date=_ddmmyyyy(w["dol"]), code=code, ok=problem is None, problem=problem))
    return out


def exit_text(rows) -> bytes:
    return "\r\n".join(f"{r['uan']}#~#{r['date']}#~#{r['code']}" for r in rows if r["ok"]).encode("ascii")


def exit_xlsx(rows) -> bytes:
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("Exit-Bulk")
    txt = wb.add_format({"num_format": "@"})
    bold = wb.add_format({"bold": True})
    for j, h in enumerate(["UAN", "ExitDate", "ExitReasonCode"]):
        ws.write_string(0, j, h, bold)
    ws.set_column(0, 0, 16)
    ws.set_column(1, 1, 12)
    ws.set_column(2, 2, 16)
    i = 1
    for r in rows:
        if r["ok"]:
            ws.write_string(i, 0, r["uan"], txt)
            ws.write_string(i, 1, r["date"], txt)     # kept as text: DD/MM/YYYY exactly
            ws.write_string(i, 2, r["code"], txt)
            i += 1
    wb.close()
    return buf.getvalue()
