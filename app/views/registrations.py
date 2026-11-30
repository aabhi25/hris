"""Registrations: EPFO bulk UAN registration file, ESIC pending list, entering returned numbers."""
from __future__ import annotations

import datetime as dt
import io
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from ..db import get_db, audit
from ..registrations import epfo_rows, epfo_text, epfo_xlsx, esic_rows, esic_xlsx, EPFO_HEADERS
from ..util import month_label
from . import require, selected

bp = Blueprint("registrations", __name__, url_prefix="/registrations")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _args():
    month, cid = selected()
    scope = request.values.get("scope", "month")
    return month, cid, scope if scope in ("month", "pending") else "month"


def _tag(con, month, cid):
    name = "All"
    if cid:
        c = con.execute("SELECT name FROM clients WHERE id = ?", (cid,)).fetchone()
        name = re.sub(r"[^A-Za-z0-9]+", "-", c["name"]).strip("-") if c else "Client"
    return f"{name}_{month[:7]}"


@bp.route("/")
def index():
    con = get_db()
    month, cid, scope = _args()
    tab = request.args.get("tab", "epfo")
    epfo = epfo_rows(con, month, cid, scope)
    esic = esic_rows(con, month, cid, scope)
    sql = ("SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
           "WHERE w.pf_applicable = 1 AND (w.uan IS NULL OR w.uan = '') AND (w.dol IS NULL OR w.dol = '')")
    p = []
    if cid:
        sql += " AND w.client_id = ?"
        p.append(cid)
    awaiting_uan = con.execute(sql + " ORDER BY w.doj, w.name", p).fetchall()
    return render_template("registrations/index.html", tab=tab, scope=scope, epfo=epfo, esic=esic,
                           awaiting_uan=awaiting_uan, headers=EPFO_HEADERS,
                           in_file=sum(1 for r in epfo if r["ok"]))


@bp.route("/epfo.txt")
def epfo_file():
    con = get_db()
    month, cid, scope = _args()
    rows = epfo_rows(con, month, cid, scope)
    audit(con, "registration", "epfo", "export", {"month": month, "client": cid, "rows": sum(r["ok"] for r in rows)})
    con.commit()
    return send_file(io.BytesIO(epfo_text(rows)), download_name=f"EPFO-UAN-registration_{_tag(con, month, cid)}.txt",
                     mimetype="text/plain", as_attachment=True)


@bp.route("/epfo.xlsx")
def epfo_excel():
    con = get_db()
    month, cid, scope = _args()
    return send_file(io.BytesIO(epfo_xlsx(epfo_rows(con, month, cid, scope))), mimetype=XLSX, as_attachment=True,
                     download_name=f"UAN-Bulk-Registration-File_{_tag(con, month, cid)}.xlsx")


@bp.route("/esic.xlsx")
def esic_excel():
    con = get_db()
    month, cid, scope = _args()
    return send_file(io.BytesIO(esic_xlsx(esic_rows(con, month, cid, scope))), mimetype=XLSX, as_attachment=True,
                     download_name=f"ESIC-registration-details_{_tag(con, month, cid)}.xlsx")


@bp.route("/epfo/mark", methods=["POST"])
@require("operator")
def mark_epfo():
    con = get_db()
    ids = [int(x) for x in request.form.getlist("wid") if x.isdigit()]
    today = dt.date.today().isoformat()
    for wid in ids:
        con.execute("UPDATE workers SET epf_registered_on = ? WHERE id = ? AND pf_applicable = 1", (today, wid))
        audit(con, "worker", wid, "epf_registered", {"on": today})
    con.commit()
    flash(f"{len(ids)} worker(s) marked as registered with EPFO. Enter the UANs below when EPFO sends them.", "ok")
    return redirect(url_for("registrations.index", tab="epfo", scope=request.form.get("scope", "month")))


@bp.route("/numbers", methods=["POST"])
@require("operator")
def save_numbers():
    """Save UANs or ESIC IP numbers typed into the list."""
    con = get_db()
    kind = request.form.get("kind")
    if kind not in ("uan", "esic"):
        abort(400)
    col, length, label = ("uan", 12, "UAN") if kind == "uan" else ("esic_ip", 10, "ESIC IP number")
    saved, problems = 0, []
    for key, value in request.form.items():
        if not key.startswith("n_") or not key[2:].isdigit():
            continue
        v = re.sub(r"\s", "", value or "")
        if not v:
            continue
        wid = int(key[2:])
        w = con.execute("SELECT name FROM workers WHERE id = ?", (wid,)).fetchone()
        if not w:
            continue
        if not (v.isdigit() and len(v) == length):
            problems.append(f"{w['name']}: {label} must be {length} digits")
            continue
        if con.execute(f"SELECT 1 FROM workers WHERE {col} = ? AND id <> ?", (v, wid)).fetchone():
            problems.append(f"{w['name']}: that {label} belongs to another worker")
            continue
        extra = ", esic_registered_on = COALESCE(esic_registered_on, ?)" if kind == "esic" else \
                ", epf_registered_on = COALESCE(epf_registered_on, ?)"
        con.execute(f"UPDATE workers SET {col} = ?{extra} WHERE id = ?", (v, dt.date.today().isoformat(), wid))
        audit(con, "worker", wid, "update", {col: [None, v]})
        saved += 1
    con.commit()
    if saved:
        flash(f"{saved} {label}(s) saved.", "ok")
    for p in problems:
        flash(p, "error")
    if not saved and not problems:
        flash("Type at least one number to save.", "info")
    return redirect(url_for("registrations.index", tab="epfo" if kind == "uan" else "esic",
                            scope=request.form.get("scope", "month")))
