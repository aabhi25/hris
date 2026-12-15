"""Clients (principal employers): list, add, edit.

KJS's own staff are kept as one internal establishment (clients.internal = 1): their attendance, payroll,
wage slips, registers, PF/ESIC, salary payments and bonus work like any company's, but they are not a
client, so they are left out of the client list and are never billed.
"""
from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from ..db import get_db, get_settings, audit, diff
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


OWN_FIELDS = [
    ("KJS own staff", [
        ("code", "ID", "text"), ("name", "Name (as shown in the app)", "text"),
        ("location", "Office / location", "text"),
        ("principal_employer", "Employer name and address (printed on registers)", "textarea"),
        ("active", "Active", "bool"),
    ]),
]
OWN_CODE = "KJS/STAFF"


def _read(fields=FIELDS):
    d = {}
    for _, fs in fields:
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
    own = next((r for r in rows if r["internal"]), None)
    return render_template("clients/index.html", rows=[r for r in rows if not r["internal"]], own=own)


@bp.route("/own-staff", methods=["POST"])
@require("operator")
def own_staff():
    """Set up payroll for KJS's own employees (once): an establishment that is not a client."""
    con = get_db()
    row = con.execute("SELECT id FROM clients WHERE internal = 1").fetchone()
    if row:
        return redirect(url_for("clients.edit", cid=row["id"]))
    s = get_settings(con)
    name, code = "KJS own staff", OWN_CODE
    while con.execute("SELECT 1 FROM clients WHERE name = ? OR code = ?", (name, code)).fetchone():
        name, code = name + " ", code + "1"           # an existing client already uses the name
    employer = "\n".join(x for x in (s.get("company_name"), s.get("company_address")) if x) or None
    cur = con.execute("INSERT INTO clients(code, name, principal_employer, report_company_name, service_charge, "
                      "epf_bill_rate, esic_bill_rate, internal, sort) VALUES (?,?,?,?,0,0,0,1,"
                      "(SELECT COALESCE(MAX(sort), 0) + 1 FROM clients))",
                      (code, name.strip(), employer, s.get("company_name")))
    audit(con, "client", cur.lastrowid, "create", dict(name=name.strip(), internal=1))
    con.commit()
    session["client_id"] = cur.lastrowid
    flash("KJS own staff is set up and picked in the top bar. Add your employees on Workers with company "
          "\"KJS own staff\", then attendance, payroll, wage slips and salary payments work as for any company. "
          "They are never billed.", "ok")
    return redirect(url_for("clients.index"))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<int:cid>", methods=["GET", "POST"])
@require("operator")
def edit(cid=None):
    con = get_db()
    c = dict(con.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone() or {}) if cid else {}
    if cid and not c:
        abort(404)
    fields = OWN_FIELDS if c.get("internal") else FIELDS
    if request.method == "POST":
        d = _read(fields)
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
            return render_template("clients/form.html", c={**c, **d}, fields=fields, errors=errs)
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
        flash("KJS own staff saved." if c.get("internal") else "Client saved.", "ok")
        return redirect(url_for("clients.index"))
    if not c:
        c = {"active": 1, "epf_bill_rate": 0.13, "esic_bill_rate": 0.0325, "payment_terms_days": 30,
             "service_description": "Manpower"}
    return render_template("clients/form.html", c=c, fields=fields, errors={})
