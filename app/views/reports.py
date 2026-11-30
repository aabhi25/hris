"""Reports: on-screen view, Excel, PDF, portal files, wage slips, cards."""
from __future__ import annotations

import datetime as dt
import io
import re

from flask import Blueprint, abort, render_template, request, send_file, session, url_for, redirect, flash

from ..db import get_db, get_settings, audit
from ..output import (table_xlsx, table_pdf, rows_xlsx, wage_slips_pdf, employment_card_pdf,
                      service_certificate_pdf)
from ..payroll import month_rows, worker_history
from ..reports import REPORTS, ecr, ecr_text, esic
from ..services import current_rate
from ..util import fy_of, fy_months, iso, month_label
from . import selected

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _fname(base, month, cid, ext):
    con = get_db()
    tag = "All"
    if cid:
        c = con.execute("SELECT code, name FROM clients WHERE id = ?", (cid,)).fetchone()
        tag = re.sub(r"[^A-Za-z0-9]+", "-", c["name"]).strip("-") if c else "Client"
    return f"{base}_{tag}_{month[:7]}.{ext}"


def _send(data: bytes, name: str, mime: str):
    return send_file(io.BytesIO(data), download_name=name, mimetype=mime, as_attachment=True)


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    n = len(month_rows(con, month, cid))
    groups = {}
    for key, r in REPORTS.items():
        groups.setdefault(r["group"], []).append((key, r))
    from ..registrations import epfo_rows
    return render_template("reports/index.html", groups=groups, n=n, pay_date=session.get("pay_date") or "",
                           uan_missing=len(epfo_rows(con, month, cid)))


@bp.route("/<key>")
def view(key):
    if key not in REPORTS:
        abort(404)
    con = get_db()
    month, cid = selected()
    t = REPORTS[key]["fn"](con, month, cid)
    return render_template("reports/table.html", t=t, key=key, r=REPORTS[key])


@bp.route("/<key>.xlsx")
def xlsx(key):
    if key not in REPORTS:
        abort(404)
    con = get_db()
    month, cid = selected()
    t = REPORTS[key]["fn"](con, month, cid)
    return _send(table_xlsx(t), _fname(t.title.replace(" ", "-"), month, cid, "xlsx"), XLSX)


@bp.route("/<key>.pdf")
def pdf(key):
    if key not in REPORTS:
        abort(404)
    con = get_db()
    month, cid = selected()
    t = REPORTS[key]["fn"](con, month, cid)
    s = get_settings(con)
    return _send(table_pdf(t, s.get("company_name", "")), _fname(t.title.replace(" ", "-"), month, cid, "pdf"),
                 "application/pdf")


@bp.route("/ecr.txt")
def ecr_file():
    con = get_db()
    month, cid = selected()
    t = ecr(con, month, cid)
    missing = sum(1 for g in t.groups for r in g.rows if not r["uan"])
    audit(con, "report", "ecr", "export", {"month": month, "client": cid, "rows": t.row_count, "no_uan": missing})
    con.commit()
    return _send(ecr_text(t).encode("utf-8"), _fname("ECR", month, cid, "txt"), "text/plain")


@bp.route("/esic-portal.xlsx")
def esic_portal():
    con = get_db()
    month, cid = selected()
    t = esic(con, month, cid)
    rows = []
    for g in t.groups:
        for r in g.rows:
            lwd = r["lwd"]
            rows.append([r["esic_ip"], r["name"], r["total_days"], r["gross"], r["reason"],
                         dt.date.fromisoformat(lwd).strftime("%d/%m/%Y") if lwd else ""])
    data = rows_xlsx("Sheet1", ["IP Number", "IP Name", "No of Days for which wages paid/payable during the month",
                                "Total Monthly Wages", "Reason Code for Zero workings days", "Last Working Day"], rows)
    return _send(data, _fname("ESIC-upload", month, cid, "xlsx"), XLSX)


@bp.route("/wage-slips", methods=["GET"])
def wage_slips():
    con = get_db()
    month, cid = selected()
    rows = month_rows(con, month, cid)
    if request.args.get("pay_date") is not None:
        session["pay_date"] = request.args.get("pay_date")
    pay_date = iso(session.get("pay_date"))
    wid = request.args.get("worker", type=int)
    if wid:
        rows = [p for p in rows if p.worker_id == wid]
    clients = {r["id"]: dict(r) for r in con.execute("SELECT * FROM clients")}
    data = wage_slips_pdf(rows, get_settings(con), clients, pay_date)
    name = _fname("Wage-slips" if not wid else f"Wage-slip-{rows[0].code if rows else wid}", month, cid, "pdf")
    return send_file(io.BytesIO(data), download_name=name, mimetype="application/pdf",
                     as_attachment=request.args.get("download") == "1")


@bp.route("/worker/<int:wid>/slip/<month>")
def worker_slip(wid, month):
    con = get_db()
    rows = [p for p in worker_history(con, wid) if p.month == month]
    if not rows:
        abort(404)
    clients = {r["id"]: dict(r) for r in con.execute("SELECT * FROM clients")}
    data = wage_slips_pdf(rows, get_settings(con), clients, iso(session.get("pay_date")))
    return send_file(io.BytesIO(data), download_name=f"Wage-slip-{rows[0].code}-{month[:7]}.pdf",
                     mimetype="application/pdf")


def _worker_and_client(con, wid):
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w:
        abort(404)
    c = con.execute("SELECT * FROM clients WHERE id = ?", (w["client_id"],)).fetchone()
    return dict(w), dict(c) if c else {}


@bp.route("/worker/<int:wid>/employment-card.pdf")
def employment_card(wid):
    con = get_db()
    w, c = _worker_and_client(con, wid)
    month, _ = selected()
    hist = {p.month: p for p in worker_history(con, wid)}
    fy = fy_of(month)
    history = [(m, hist[m].total_days if m in hist else None, hist[m].net if m in hist else None) for m in fy_months(fy)]
    r = current_rate(con, wid)
    data = employment_card_pdf(get_settings(con), w, c, (r["basic"] + r["vda"]) if r else None, history)
    return send_file(io.BytesIO(data), download_name=f"Employment-card-{w['emp_id'] or w['code']}.pdf", mimetype="application/pdf")


@bp.route("/worker/<int:wid>/service-certificate.pdf")
def service_certificate(wid):
    con = get_db()
    w, c = _worker_and_client(con, wid)
    r = current_rate(con, wid)
    total_days = sum(p.total_days for p in worker_history(con, wid))
    data = service_certificate_pdf(get_settings(con), w, c, (r["basic"] + r["vda"]) if r else None, total_days,
                                   request.args.get("remarks") or "")
    return send_file(io.BytesIO(data), download_name=f"Service-certificate-{w['emp_id'] or w['code']}.pdf", mimetype="application/pdf")
