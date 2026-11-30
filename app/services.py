"""Saving imported attendance / OT / ledger records, and worker helpers."""
from __future__ import annotations

import json
from collections import defaultdict

from .db import audit, current_user
from .payroll import worker_month_locked


def worker_by_code(con, code: str):
    """Find a worker by the client's code or by our employee ID (e.g. KJS00012)."""
    c = str(code or "").strip()
    if not c:
        return None
    return con.execute("SELECT * FROM workers WHERE code = ? OR UPPER(emp_id) = UPPER(?) "
                       "ORDER BY (code = ?) DESC LIMIT 1", (c, c, c)).fetchone()


def new_import(con, kind: str, source: str, summary: dict) -> int:
    cur = con.execute("INSERT INTO imports(kind, source_name, summary, created_by) VALUES (?,?,?,?)",
                      (kind, source, json.dumps(summary, default=str), current_user()))
    return cur.lastrowid


def preview_matches(con, records: list[dict]) -> dict:
    """Split parsed records into known / unknown / locked before saving."""
    known, unknown, locked = [], [], []
    for r in records:
        w = worker_by_code(con, r["code"])
        if not w:
            unknown.append(r)
        elif worker_month_locked(con, w["id"], r["month"] if "month" in r else r["wage_month"]):
            locked.append(r)
        else:
            known.append({**r, "worker_id": w["id"], "worker_name": w["name"]})
    return dict(known=known, unknown=unknown, locked=locked)


def save_attendance(con, records: list[dict], source: str = "") -> dict:
    m = preview_matches(con, records)
    import_id = new_import(con, "attendance", source,
                           {"rows": len(m["known"]), "unknown": len(m["unknown"]), "locked": len(m["locked"])})
    saved = 0
    for r in m["known"]:
        w = con.execute("SELECT client_id, department, client_name_alias FROM workers WHERE id = ?",
                        (r["worker_id"],)).fetchone()
        sheet_name = " ".join((r.get("name") or "").split())
        if sheet_name and sheet_name != (w["client_name_alias"] or ""):
            con.execute("UPDATE workers SET client_name_alias = ? WHERE id = ?", (sheet_name, r["worker_id"]))
            audit(con, "worker", r["worker_id"], "update",
                  {"client_name_alias": [w["client_name_alias"], sheet_name], "source": "attendance sheet"})
        con.execute(
            "INSERT INTO attendance(worker_id, month, client_id, department, days, client_present, import_id) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(worker_id, month) DO UPDATE SET "
            "client_id = excluded.client_id, department = excluded.department, days = excluded.days, "
            "client_present = excluded.client_present, import_id = excluded.import_id",
            (r["worker_id"], r["month"], w["client_id"], w["department"], json.dumps(r["days"]),
             r.get("present"), import_id))
        saved += 1
    audit(con, "attendance", import_id, "import", {"source": source, "saved": saved,
                                                    "months": sorted({r["month"] for r in m["known"]})})
    return dict(import_id=import_id, saved=saved, unknown=m["unknown"], locked=m["locked"])


def save_overtime(con, records: list[dict], source: str = "") -> dict:
    m = preview_matches(con, records)
    import_id = new_import(con, "overtime", source,
                           {"rows": len(m["known"]), "unknown": len(m["unknown"]), "locked": len(m["locked"])})
    hours = defaultdict(float)
    for r in m["known"]:
        hours[(r["worker_id"], r["month"])] += r["hours"]
    for (wid, month), h in hours.items():
        con.execute("INSERT INTO overtime(worker_id, month, actual_hours, import_id) VALUES (?,?,?,?) "
                    "ON CONFLICT(worker_id, month) DO UPDATE SET actual_hours = excluded.actual_hours, "
                    "import_id = excluded.import_id", (wid, month, h, import_id))
    audit(con, "overtime", import_id, "import", {"source": source, "saved": len(hours)})
    return dict(import_id=import_id, saved=len(hours), unknown=m["unknown"], locked=m["locked"])


def save_ledger(con, records: list[dict], source: str = "") -> dict:
    m = preview_matches(con, records)
    import_id = new_import(con, "ledger", source,
                           {"rows": len(m["known"]), "unknown": len(m["unknown"]), "locked": len(m["locked"])})
    for r in m["known"]:
        con.execute("INSERT INTO ledger(worker_id, entry_date, wage_month, entry_type, amount, particulars, "
                    "show_cause, explanation_date, approved_by, import_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (r["worker_id"], r.get("entry_date"), r["wage_month"], r["entry_type"], r["amount"],
                     r.get("particulars"), r.get("show_cause"), r.get("explanation_date"),
                     r.get("approved_by"), import_id))
    audit(con, "ledger", import_id, "import", {"source": source, "saved": len(m["known"])})
    return dict(import_id=import_id, saved=len(m["known"]), unknown=m["unknown"], locked=m["locked"])


def current_rate(con, worker_id: int, month: str | None = None):
    sql = "SELECT * FROM wage_rates WHERE worker_id = ?"
    p = [worker_id]
    if month:
        sql += " AND effective_from <= ?"
        p.append(month)
    return con.execute(sql + " ORDER BY effective_from DESC LIMIT 1", p).fetchone()


def advance_balance(con, worker_id: int) -> float:
    row = con.execute(
        "SELECT COALESCE(SUM(CASE WHEN entry_type IN ('Advance Given','Advance Opening Balance') THEN amount "
        "WHEN entry_type = 'Advance Recovery' THEN -amount ELSE 0 END), 0) b FROM ledger WHERE worker_id = ?",
        (worker_id,)).fetchone()
    return row["b"] or 0
