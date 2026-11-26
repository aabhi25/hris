"""Clients (principal employers): list, add, edit."""
from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..db import get_db, audit, diff
from . import require, form_value, form_float, selected

bp = Blueprint("clients", __name__, url_prefix="/clients")

FIELDS = [
    ("Client", [
        ("code", "Client ID", "text"), ("name", "Company name (as shown in the app)", "text"),
        ("location", "Site / location", "text"), ("gstin", "Client GSTIN", "text"),
        ("state_code", "Client state code", "int"),
        ("principal_employer", "Principal employer name and address (printed on registers)", "textarea"),
        ("report_company_name", "Company name in the client's reports", "text"),
        ("active", "Active", "bool"),
    ]),
    ("Billing", [
        ("bill_to_name", "Bill-to name", "text"), ("bill_to_line1", "Bill-to address line 1", "text"),
        ("bill_to_line2", "Bill-to address line 2", "text"), ("bill_to_line3", "Bill-to address line 3", "text"),
        ("service_description", "Service description", "text"),
        ("epf_bill_rate", "EPF % on bill", "pct"), ("esic_bill_rate", "ESIC % on bill", "pct"),
        ("service_charge", "Service charge (Rs per person per month)", "money"),
        ("gst_rate", "GST rate (blank = default)", "pct"),
        ("payment_terms_days", "Payment terms (days)", "int"), ("default_po", "Default PO number", "text"),
    ]),
]


def _read():
    d = {}
    for _, fs in FIELDS:
        for key, _l, kind in fs:
            if kind == "bool":
                d[key] = 1 if request.form.get(key) else 0
            elif kind == "pct":
                v = form_float(key)
                d[key] = None if v is None else v / 100
            elif kind == "money":
                d[key] = form_float(key, 0)
            elif kind == "int":
                v = form_float(key)
                d[key] = None if v is None else int(v)
            else:
                d[key] = form_value(key)
    return d


@bp.route("/")
def index():
    con = get_db()
    month, _ = selected()
    rows = con.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM workers w WHERE w.client_id = c.id AND (w.dol IS NULL OR w.dol = '')) working, "
        "(SELECT COUNT(*) FROM attendance a WHERE a.client_id = c.id AND a.month = ?) on_muster "
        "FROM clients c ORDER BY c.sort, c.id", (month,)).fetchall()
    return render_template("clients/index.html", rows=rows)


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<int:cid>", methods=["GET", "POST"])
@require("operator")
def edit(cid=None):
    con = get_db()
    c = dict(con.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone() or {}) if cid else {}
    if cid and not c:
        abort(404)
    if request.method == "POST":
        d = _read()
        errs = {}
        if not d["code"]:
            errs["code"] = "Client ID is required"
        if not d["name"]:
            errs["name"] = "Company name is required"
        for k in ("code", "name"):
            if d[k] and con.execute(f"SELECT 1 FROM clients WHERE {k} = ? AND id <> ?", (d[k], cid or 0)).fetchone():
                errs[k] = "Already used by another client"
        if errs:
            flash("Please correct the highlighted fields.", "error")
            return render_template("clients/form.html", c={**c, **d}, fields=FIELDS, errors=errs)
        if cid:
            changes = diff(c, d)
            con.execute(f"UPDATE clients SET {', '.join(f'{k} = ?' for k in d)} WHERE id = ?", list(d.values()) + [cid])
            audit(con, "client", cid, "update", changes)
        else:
            d["sort"] = (con.execute("SELECT COALESCE(MAX(sort), 0) + 1 s FROM clients").fetchone()["s"])
            cur = con.execute(f"INSERT INTO clients({','.join(d)}) VALUES ({','.join('?' * len(d))})", list(d.values()))
            cid = cur.lastrowid
            audit(con, "client", cid, "create", d)
        con.commit()
        flash("Client saved.", "ok")
        return redirect(url_for("clients.index"))
    if not c:
        c = {"active": 1, "epf_bill_rate": 0.13, "esic_bill_rate": 0.0325, "payment_terms_days": 30,
             "service_description": "Manpower"}
    return render_template("clients/form.html", c=c, fields=FIELDS, errors={})
