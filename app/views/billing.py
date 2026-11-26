"""Billing: invoice per client per month, payments received, GST summary."""
from __future__ import annotations

import io

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from ..db import get_db, get_settings, audit, diff
from ..output import invoice_pdf, rows_xlsx
from ..payroll import bill_for, month_rows, lock_info
from ..util import fy_label, fy_of, fy_months, iso, month_end, parse_date, month_label
from . import require, selected, form_value, form_float

bp = Blueprint("billing", __name__, url_prefix="/billing")

STATUSES = ["Draft", "Sent", "Part Paid", "Paid", "Cancelled"]


def _client(con, cid):
    c = con.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone()
    if not c:
        abort(404)
    return dict(c)


def _next_invoice_no(con, month):
    s = get_settings(con)
    fy = fy_label(fy_of(month))
    prefix = f"{s.get('invoice_prefix') or 'INV'}/{fy}/"
    n = 0
    for r in con.execute("SELECT invoice_no FROM invoices WHERE invoice_no LIKE ?", (prefix + "%",)):
        tail = r["invoice_no"][len(prefix):]
        if tail.isdigit():
            n = max(n, int(tail))
    return f"{prefix}{n + 1}"


def fy_bills(con, client, fy):
    out = []
    for m in fy_months(fy):
        rows = month_rows(con, m, client["id"])
        inv = con.execute("SELECT * FROM invoices WHERE client_id = ? AND month = ?", (client["id"], m)).fetchone()
        if not rows and not inv:
            continue
        b = bill_for(con, client, m, rows)
        inv = dict(inv) if inv else {}
        net_recv = b["total"] - (inv.get("tds") or 0)
        outstanding = net_recv - (inv.get("amount_received") or 0) if inv.get("invoice_no") else None
        out.append(dict(month=m, bill=b, inv=inv, net_receivable=net_recv, outstanding=outstanding,
                        locked=bool(lock_info(con, m, client["id"]))))
    return out


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    fy = fy_of(month)
    clients = [dict(c) for c in con.execute("SELECT * FROM clients WHERE active = 1 ORDER BY sort, id")]
    if cid:
        clients = [c for c in clients if c["id"] == cid]
    sections = [(c, fy_bills(con, c, fy)) for c in clients]
    return render_template("billing/index.html", sections=sections, fy=fy_label(fy))


@bp.route("/<int:cid>/<month>", methods=["GET", "POST"])
def invoice(cid, month):
    con = get_db()
    client = _client(con, cid)
    rows = month_rows(con, month, cid)
    bill = bill_for(con, client, month, rows)
    inv = con.execute("SELECT * FROM invoices WHERE client_id = ? AND month = ?", (cid, month)).fetchone()
    inv = dict(inv) if inv else {}
    if request.method == "POST":
        from . import can
        if not can("operator"):
            abort(403)
        d = dict(invoice_no=form_value("invoice_no"), invoice_date=iso(form_value("invoice_date")),
                 po_no=form_value("po_no"), po_date=iso(form_value("po_date")), tds=form_float("tds", 0),
                 payment_date=iso(form_value("payment_date")), amount_received=form_float("amount_received", 0),
                 status=form_value("status") or "Draft")
        if d["invoice_no"] and con.execute("SELECT 1 FROM invoices WHERE invoice_no = ? AND NOT (client_id = ? AND month = ?)",
                                           (d["invoice_no"], cid, month)).fetchone():
            flash("That invoice number is already used on another invoice.", "error")
            return redirect(request.url)
        if inv:
            con.execute(f"UPDATE invoices SET {', '.join(f'{k} = ?' for k in d)} WHERE id = ?", list(d.values()) + [inv["id"]])
            audit(con, "invoice", inv["id"], "update", diff(inv, d))
        else:
            cur = con.execute(f"INSERT INTO invoices(client_id, month, {', '.join(d)}) VALUES (?, ?, {', '.join('?' * len(d))})",
                              [cid, month] + list(d.values()))
            audit(con, "invoice", cur.lastrowid, "create", d)
        con.commit()
        flash("Invoice details saved.", "ok")
        return redirect(request.url)
    warnings = []
    d = parse_date(inv.get("invoice_date"))
    if d and d.isoformat() < month:
        warnings.append(f"The invoice date {d:%d-%m-%Y} is before the billing month. Please check it.")
    if not lock_info(con, month, cid):
        warnings.append("The payroll for this month is not locked yet, so these amounts can still change.")
    return render_template("billing/invoice.html", client=client, month=month, bill=bill, inv=inv,
                           statuses=STATUSES, suggest=_next_invoice_no(con, month), warnings=warnings,
                           default_date=month_end(month))


@bp.route("/<int:cid>/<month>/invoice.pdf")
def invoice_file(cid, month):
    con = get_db()
    client = _client(con, cid)
    bill = bill_for(con, client, month)
    inv = con.execute("SELECT * FROM invoices WHERE client_id = ? AND month = ?", (cid, month)).fetchone()
    data = invoice_pdf(get_settings(con), client, bill, dict(inv) if inv else {})
    no = (inv["invoice_no"] if inv and inv["invoice_no"] else f"draft-{month[:7]}").replace("/", "-")
    return send_file(io.BytesIO(data), download_name=f"Invoice-{no}.pdf", mimetype="application/pdf")


@bp.route("/gst")
def gst():
    con = get_db()
    month, cid = selected()
    fy = fy_of(month)
    clients = [dict(c) for c in con.execute("SELECT * FROM clients ORDER BY sort, id")]
    if cid:
        clients = [c for c in clients if c["id"] == cid]
    summary = []
    for m in fy_months(fy):
        agg = dict(month=m, invoices=0, taxable=0, cgst=0, sgst=0, igst=0, gst=0, total=0, tds=0, received=0)
        for c in clients:
            inv = con.execute("SELECT * FROM invoices WHERE client_id = ? AND month = ? AND invoice_no IS NOT NULL "
                              "AND invoice_no <> '' AND status <> 'Cancelled'", (c["id"], m)).fetchone()
            if not inv:
                continue
            b = bill_for(con, c, m)
            agg["invoices"] += 1
            for k in ("taxable", "cgst", "sgst", "igst", "gst", "total"):
                agg[k] += b[k]
            agg["tds"] += inv["tds"] or 0
            agg["received"] += inv["amount_received"] or 0
        agg["outstanding"] = agg["total"] - agg["tds"] - agg["received"]
        summary.append(agg)
    if request.args.get("format") == "xlsx":
        hdr = ["Month", "Invoices", "Taxable", "CGST", "SGST", "IGST", "Total GST", "Invoice total", "TDS",
               "Received", "Outstanding"]
        data = rows_xlsx("GST summary", hdr, [[month_label(a["month"]), a["invoices"], a["taxable"], round(a["cgst"], 2),
                                               round(a["sgst"], 2), round(a["igst"], 2), round(a["gst"], 2), a["total"],
                                               a["tds"], a["received"], a["outstanding"]] for a in summary])
        return send_file(io.BytesIO(data), download_name=f"GST-summary-FY{fy_label(fy)}.xlsx", as_attachment=True,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return render_template("billing/gst.html", summary=summary, fy=fy_label(fy))
