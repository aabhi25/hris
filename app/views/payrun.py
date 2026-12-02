"""Payroll run: the month's wage sheet, checks, worker breakdown, lock / reopen."""
from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..db import get_db, rates_for, audit
from ..payroll import (month_rows, totals, run_checks, blocking_count, lock_info, lock_month, unlock_month,
                       worker_history)
from ..util import month_start
from . import require, selected, can

bp = Blueprint("payrun", __name__, url_prefix="/payroll")


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    rows = month_rows(con, month, cid)
    checks = run_checks(con, month, cid)
    lock = lock_info(con, month, cid) if cid else None
    client_locks = []
    if not cid:
        client_locks = con.execute(
            "SELECT c.id, c.name, l.locked_at FROM clients c LEFT JOIN payroll_locks l ON l.client_id = c.id "
            "AND l.month = ? WHERE c.active = 1 ORDER BY c.sort, c.id", (month,)).fetchall()
    from ..exports import PAYROLL_HEADS
    return render_template("payroll/index.html", rows=rows, t=totals(rows), checks=checks, heads=PAYROLL_HEADS,
                           errors=blocking_count(checks), lock=lock, client_locks=client_locks,
                           view=request.args.get("view", "summary"))


@bp.route("/worker/<int:wid>/<month>")
def worker(wid, month):
    con = get_db()
    month = month_start(month)
    rows = [p for p in worker_history(con, wid) if p.month == month]
    if not rows:
        abort(404)
    return render_template("payroll/worker.html", p=rows[0], r=rates_for(con, month))


@bp.route("/lock", methods=["POST"])
@require("operator")
def lock():
    con = get_db()
    month, cid = selected()
    if not cid:
        flash("Choose one company in the top bar to lock its month.", "error")
        return redirect(url_for("payrun.index"))
    if lock_info(con, month, cid):
        flash("This month is already locked.", "info")
        return redirect(url_for("payrun.index"))
    errors = blocking_count(run_checks(con, month, cid))
    if errors and not (can("admin") and request.form.get("override")):
        flash(f"Fix the {errors} blocking problem(s) first. An administrator can lock anyway.", "error")
        return redirect(url_for("payrun.index"))
    n = lock_month(con, month, cid)
    if errors:
        audit(con, "payroll", f"{cid}|{month}", "lock_override", {"blocking": errors})
    con.commit()
    flash(f"Payroll locked for {n} worker(s). Reports and the invoice now use these frozen figures.", "ok")
    return redirect(url_for("payrun.index"))


@bp.route("/unlock", methods=["POST"])
@require("admin")
def unlock():
    con = get_db()
    month, cid = selected()
    reason = (request.form.get("reason") or "").strip()
    if not cid or not reason:
        flash("Give a reason for reopening the month.", "error")
        return redirect(url_for("payrun.index"))
    unlock_month(con, month, cid, reason)
    con.commit()
    flash("Month reopened. Lock it again after making the corrections.", "warn")
    return redirect(url_for("payrun.index"))


@bp.route("/export.<fmt>")
def export(fmt):
    import datetime as dt
    import io
    from flask import send_file
    from ..db import get_settings
    from ..exports import payroll_table
    from ..output import table_xlsx, table_pdf
    from ..util import month_label
    if fmt not in ("xlsx", "pdf"):
        abort(404)
    con = get_db()
    month, cid = selected()
    rows = month_rows(con, month, cid)
    company = "All companies"
    if cid:
        c = con.execute("SELECT name FROM clients WHERE id = ?", (cid,)).fetchone()
        company = c["name"] if c else company
    locked = bool(cid and lock_info(con, month, cid))
    header = [("Company", company), ("Month", month_label(month, True)), ("Workers", str(len(rows))),
              ("Status", "Locked" if locked else "Open (figures can still change)")]
    t = payroll_table(rows, request.args.getlist("h"), header)
    t.title = f"Payroll: {month_label(month, True)}"
    name = f"Payroll_{company.replace(' ', '-')}_{month[:7]}.{fmt}"
    audit(con, "export", "payroll", fmt, {"month": month, "client": cid, "heads": [c.key for c in t.columns]})
    con.commit()
    if fmt == "xlsx":
        return send_file(io.BytesIO(table_xlsx(t)), as_attachment=True, download_name=name,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return send_file(io.BytesIO(table_pdf(t, get_settings(con).get("company_name", ""))), download_name=name,
                     mimetype="application/pdf")
