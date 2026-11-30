"""Attendance and overtime: import (paste / upload) with preview, monthly grid, edits."""
from __future__ import annotations

import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..db import get_db, audit
from ..parsers import parse_attendance, parse_overtime, rows_from_text, rows_from_file
from ..payroll import DAY_CODES, worker_month_locked, calculate, month_rows
from ..services import save_attendance, save_overtime, worker_by_code
from ..util import days_in_month, month_label, month_start, parse_date
from . import require, selected, stage, unstage, form_float, form_value

bp = Blueprint("attendance", __name__, url_prefix="/attendance")

KINDS = {"attendance": "Attendance", "overtime": "Overtime"}


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    rows = month_rows(con, month, cid)
    return render_template("attendance/index.html", rows=rows, dim=days_in_month(month), day_codes=DAY_CODES)


@bp.route("/import/<kind>", methods=["GET", "POST"])
@require("operator")
def import_page(kind):
    if kind not in KINDS:
        abort(404)
    month, _ = selected()
    if request.method == "POST":
        default_month = form_value("month")
        default_month = month_start(default_month) if default_month else None
        f = request.files.get("file")
        try:
            if f and f.filename:
                rows = rows_from_file(f.filename, f.read())
                source = f.filename
            else:
                text = request.form.get("text") or ""
                if not text.strip():
                    flash("Paste the client's sheet or choose a file.", "error")
                    return redirect(request.url)
                rows = rows_from_text(text)
                source = "Pasted"
        except Exception as exc:
            flash(f"Could not read that file: {exc}", "error")
            return redirect(request.url)
        parsed = (parse_attendance if kind == "attendance" else parse_overtime)(rows, default_month)
        if not parsed["records"]:
            flash("No worker rows were found. The title line (\"Monthly ... Report from : 1st Sep 2026 ...\") "
                  "must be included, or choose the month below.", "error")
            return render_template("attendance/import.html", kind=kind, kinds=KINDS, ignored=parsed["ignored"],
                                   text=request.form.get("text") or "")
        token = stage({"kind": kind, "source": source, "parsed": parsed})
        return redirect(url_for("attendance.preview", token=token))
    return render_template("attendance/import.html", kind=kind, kinds=KINDS, ignored=[], text="")


@bp.route("/preview/<token>", methods=["GET", "POST"])
@require("operator")
def preview(token):
    con = get_db()
    data = unstage(token)
    if data is None:
        return redirect(url_for("attendance.index"))
    kind, parsed = data["kind"], data["parsed"]
    if request.method == "POST":
        unstage(token, delete=True)
        fn = save_attendance if kind == "attendance" else save_overtime
        res = fn(con, parsed["records"], data["source"])
        con.commit()
        msg = f"{res['saved']} {KINDS[kind].lower()} row(s) saved."
        if res["unknown"]:
            msg += f" {len(res['unknown'])} code(s) not found were skipped."
        if res["locked"]:
            msg += f" {len(res['locked'])} row(s) in locked months were skipped."
        flash(msg, "ok" if not (res["unknown"] or res["locked"]) else "warn")
        months = sorted(parsed["months"])
        if months:
            from flask import session
            session["month"] = months[-1]
        return redirect(url_for("attendance.index"))

    known, unknown, locked = [], [], []
    replacing = 0
    table = "attendance" if kind == "attendance" else "overtime"
    for r in parsed["records"]:
        w = worker_by_code(con, r["code"])
        if not w:
            unknown.append(r)
            continue
        if worker_month_locked(con, w["id"], r["month"]):
            locked.append({**r, "worker_name": w["name"]})
            continue
        if con.execute(f"SELECT 1 FROM {table} WHERE worker_id = ? AND month = ?", (w["id"], r["month"])).fetchone():
            replacing += 1
        known.append({**r, "worker_id": w["id"], "worker_name": w["name"]})
    return render_template("attendance/preview.html", kind=kind, kinds=KINDS, token=token, source=data["source"],
                           months=parsed["months"], known=known, unknown=unknown, locked=locked,
                           ignored=parsed["ignored"], replacing=replacing)


@bp.route("/edit/<int:wid>/<month>", methods=["GET", "POST"])
def edit(wid, month):
    con = get_db()
    month = month_start(month)
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w:
        abort(404)
    a = con.execute("SELECT * FROM attendance WHERE worker_id = ? AND month = ?", (wid, month)).fetchone()
    ot = con.execute("SELECT * FROM overtime WHERE worker_id = ? AND month = ?", (wid, month)).fetchone()
    locked = worker_month_locked(con, wid, month)
    dim = days_in_month(month)
    if request.method == "POST":
        from . import can
        if not can("operator"):
            abort(403)
        if locked:
            flash("This month is locked. Reopen it on the Payroll page to make changes.", "error")
            return redirect(request.url)
        if request.form.get("delete"):
            con.execute("DELETE FROM attendance WHERE worker_id = ? AND month = ?", (wid, month))
            con.execute("DELETE FROM overtime WHERE worker_id = ? AND month = ?", (wid, month))
            audit(con, "attendance", f"{wid}|{month}", "delete")
            con.commit()
            flash("Attendance removed for this month.", "ok")
            return redirect(url_for("attendance.index"))
        days = [(request.form.get(f"d{i}") or "").strip().upper() for i in range(1, 32)]
        present = form_float("client_present")
        hours = form_float("ot_hours", 0) or 0
        old = dict(a) if a else {}
        con.execute(
            "INSERT INTO attendance(worker_id, month, client_id, department, days, client_present) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(worker_id, month) DO UPDATE SET days = excluded.days, client_present = excluded.client_present",
            (wid, month, w["client_id"], w["department"], json.dumps(days), present))
        if hours > 0:
            con.execute("INSERT INTO overtime(worker_id, month, actual_hours) VALUES (?,?,?) ON CONFLICT(worker_id, month) "
                        "DO UPDATE SET actual_hours = excluded.actual_hours", (wid, month, hours))
        else:
            con.execute("DELETE FROM overtime WHERE worker_id = ? AND month = ?", (wid, month))
        audit(con, "attendance", f"{wid}|{month}", "edit",
              {"days": [json.loads(old.get("days") or "[]"), days] if old else days,
               "client_present": [old.get("client_present"), present], "ot_hours": hours})
        con.commit()
        flash("Attendance saved.", "ok")
        return redirect(url_for("attendance.index"))
    days = json.loads(a["days"]) if a else [""] * 31
    days += [""] * (31 - len(days))
    calc = calculate(con, month, worker_id=wid)
    return render_template("attendance/edit.html", w=w, a=a, ot=ot, days=days, dim=dim, month=month,
                           locked=locked, day_codes=DAY_CODES, p=calc[0] if calc else None)


@bp.route("/add", methods=["POST"])
@require("operator")
def add():
    con = get_db()
    month, _ = selected()
    w = worker_by_code(con, form_value("code") or "")
    if not w:
        flash("No worker with that employee ID or client code.", "error")
        return redirect(url_for("attendance.index"))
    return redirect(url_for("attendance.edit", wid=w["id"], month=month))
