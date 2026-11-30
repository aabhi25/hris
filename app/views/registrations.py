"""PF registration: EPFO bulk UAN registration file and entering the UANs that come back."""
from __future__ import annotations

import datetime as dt
import io
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from ..db import get_db, audit
from ..registrations import epfo_rows, epfo_text, epfo_xlsx, EPFO_HEADERS
from ..util import month_label
from . import require, selected

bp = Blueprint("registrations", __name__, url_prefix="/registrations")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _args():
    month, cid = selected()
    scope = request.values.get("scope", "missing")
    return month, cid, scope if scope in ("month", "missing") else "missing"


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
    epfo = epfo_rows(con, month, cid, scope)
    missing = epfo if scope == "missing" else epfo_rows(con, month, cid, "missing")
    return render_template("registrations/index.html", scope=scope, epfo=epfo, missing_count=len(missing),
                           headers=EPFO_HEADERS, in_file=sum(1 for r in epfo if r["ok"]))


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
    flash(f"{len(ids)} worker(s) marked as uploaded to EPFO today. Type their UANs in the list when EPFO issues them.", "ok")
    return redirect(url_for("registrations.index", scope=request.form.get("scope", "missing")))


@bp.route("/numbers", methods=["POST"])
@require("operator")
def save_numbers():
    """Save the UANs typed into the list."""
    con = get_db()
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
        if not (v.isdigit() and len(v) == 12):
            problems.append(f"{w['name']}: UAN must be 12 digits")
            continue
        if con.execute("SELECT 1 FROM workers WHERE uan = ? AND id <> ?", (v, wid)).fetchone():
            problems.append(f"{w['name']}: that UAN belongs to another worker")
            continue
        con.execute("UPDATE workers SET uan = ?, epf_registered_on = COALESCE(epf_registered_on, ?) WHERE id = ?",
                    (v, dt.date.today().isoformat(), wid))
        audit(con, "worker", wid, "update", {"uan": [None, v]})
        saved += 1
    con.commit()
    if saved:
        flash(f"{saved} UAN(s) saved.", "ok")
    for p in problems:
        flash(p, "error")
    if not saved and not problems:
        flash("Type at least one UAN to save.", "info")
    return redirect(url_for("registrations.index", scope=request.form.get("scope", "missing")))


# ---------------------------------------------------------------- EPFO active members

@bp.route("/epfo-members", methods=["GET", "POST"])
def epfo_members():
    from ..epfo_members import read_file, save, compare
    from . import can
    con = get_db()
    if request.method == "POST":
        if not can("operator"):
            abort(403)
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Choose the Active Members file downloaded from the EPFO portal (.zip or .csv).", "error")
            return redirect(url_for("registrations.epfo_members"))
        try:
            members = read_file(f.filename, f.read())
        except Exception as exc:
            flash(f"Could not read that file: {exc}", "error")
            return redirect(url_for("registrations.epfo_members"))
        res = save(con, members, f.filename)
        con.commit()
        flash(f"EPFO list imported: {res['members']} members. "
              f"{res['member_ids']} PF Member ID(s) recorded on workers. Review the differences below.", "ok")
        return redirect(url_for("registrations.epfo_members"))
    _, cid = selected()
    return render_template("registrations/members.html", c=compare(con, cid))


@bp.route("/epfo-members/apply", methods=["POST"])
@require("operator")
def epfo_members_apply():
    from ..epfo_members import apply
    con = get_db()
    picks = []
    for v in request.form.getlist("pick"):
        wid, _, field = v.partition(":")
        if wid.isdigit():
            picks.append((int(wid), field))
    n = apply(con, picks)
    con.commit()
    flash(f"{n} change(s) copied from EPFO to the workers." if n else "Nothing was selected.", "ok" if n else "info")
    return redirect(url_for("registrations.epfo_members"))
