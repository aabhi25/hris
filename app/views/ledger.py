"""Advances, recoveries, bus deduction, fines and other deductions."""
from __future__ import annotations

import datetime as dt

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..db import get_db, audit
from ..parsers import parse_ledger, rows_from_text, rows_from_file, LEDGER_COLUMNS
from ..payroll import LEDGER_TYPES, FORM_REF, worker_month_locked
from ..services import save_ledger, worker_by_code, preview_matches
from ..util import iso, month_start
from . import require, selected, stage, unstage, form_float, form_value

bp = Blueprint("ledger", __name__, url_prefix="/advances")


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    scope = request.args.get("scope", "month")
    sql = ("SELECT l.*, COALESCE(NULLIF(w.code, ''), w.emp_id) code, w.name, w.designation FROM ledger l JOIN workers w ON w.id = l.worker_id WHERE 1=1")
    p = []
    if scope == "month":
        sql += " AND l.wage_month = ?"
        p.append(month)
    if cid:
        sql += " AND w.client_id = ?"
        p.append(cid)
    rows = con.execute(sql + " ORDER BY l.wage_month DESC, w.name, l.id", p).fetchall()
    sums = {}
    for r in rows:
        sums[r["entry_type"]] = sums.get(r["entry_type"], 0) + r["amount"]
    return render_template("ledger/index.html", rows=rows, sums=sums, scope=scope, types=LEDGER_TYPES,
                           form_ref=FORM_REF, today=dt.date.today().isoformat(), columns=LEDGER_COLUMNS)


@bp.route("/add", methods=["POST"])
@require("operator")
def add():
    con = get_db()
    month, _ = selected()
    w = worker_by_code(con, form_value("code") or "")
    amount = form_float("amount")
    etype = form_value("entry_type")
    wage_month = month_start(form_value("wage_month") or month)
    if not w:
        flash("No worker with that employee ID or client code.", "error")
    elif not amount:
        flash("Enter the amount.", "error")
    elif etype not in LEDGER_TYPES:
        flash("Choose the type.", "error")
    elif worker_month_locked(con, w["id"], wage_month):
        flash("That month is locked for this worker's company. Reopen it first.", "error")
    else:
        cur = con.execute(
            "INSERT INTO ledger(worker_id, entry_date, wage_month, entry_type, amount, particulars, show_cause, "
            "explanation_date, approved_by) VALUES (?,?,?,?,?,?,?,?,?)",
            (w["id"], iso(form_value("entry_date")), wage_month, etype, amount, form_value("particulars"),
             form_value("show_cause"), iso(form_value("explanation_date")), form_value("approved_by")))
        audit(con, "ledger", cur.lastrowid, "create", {"worker": w["code"], "type": etype, "amount": amount,
                                                      "month": wage_month})
        audit(con, "worker", w["id"], "ledger", {"type": etype, "amount": amount, "month": wage_month})
        con.commit()
        flash(f"{etype} of Rs {amount:g} saved for {w['name']}.", "ok")
    nxt = request.form.get("next") or url_for("ledger.index")
    return redirect(nxt if nxt.startswith("/") else url_for("ledger.index"))


@bp.route("/<int:lid>/delete", methods=["POST"])
@require("operator")
def delete(lid):
    con = get_db()
    r = con.execute("SELECT * FROM ledger WHERE id = ?", (lid,)).fetchone()
    if r:
        if worker_month_locked(con, r["worker_id"], r["wage_month"]):
            flash("That month is locked. Reopen it first.", "error")
        else:
            con.execute("DELETE FROM ledger WHERE id = ?", (lid,))
            audit(con, "ledger", lid, "delete", dict(r))
            con.commit()
            flash("Entry removed.", "ok")
    nxt = request.form.get("next") or url_for("ledger.index")
    return redirect(nxt if nxt.startswith("/") else url_for("ledger.index"))


@bp.route("/import", methods=["GET", "POST"])
@require("operator")
def import_page():
    con = get_db()
    if request.method == "POST":
        if request.form.get("token"):
            data = unstage(request.form["token"], delete=True)
            if data:
                res = save_ledger(con, data["records"], data["source"])
                con.commit()
                flash(f"{res['saved']} entr{'y' if res['saved'] == 1 else 'ies'} saved."
                      + (f" {len(res['unknown'])} unknown code(s) skipped." if res["unknown"] else "")
                      + (f" {len(res['locked'])} in locked months skipped." if res["locked"] else ""), "ok")
            return redirect(url_for("ledger.index"))
        f = request.files.get("file")
        try:
            rows = rows_from_file(f.filename, f.read()) if f and f.filename else rows_from_text(request.form.get("text") or "")
        except Exception as exc:
            flash(f"Could not read that file: {exc}", "error")
            return redirect(request.url)
        parsed = parse_ledger(rows)
        m = preview_matches(con, parsed["records"])
        token = stage({"records": parsed["records"], "source": f.filename if f and f.filename else "Pasted"})
        return render_template("ledger/preview.html", token=token, m=m, ignored=parsed["ignored"])
    return render_template("ledger/import.html", columns=LEDGER_COLUMNS, types=LEDGER_TYPES)
