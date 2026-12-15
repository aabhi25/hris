"""Billing: invoice per client per month, payments received, GST summary."""
from __future__ import annotations

import datetime as dt
import io

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from .. import other_bills as ob
from ..db import get_db, get_settings, audit, diff
from ..output import invoice_pdf, rows_xlsx
from ..payroll import bill_for, month_rows, lock_info
from ..util import fy_label, fy_of, fy_months, iso, month_end, parse_date, month_label
from . import require, selected, form_value, form_float

bp = Blueprint("billing", __name__, url_prefix="/billing")

STATUSES = ["Draft", "Sent", "Part Paid", "Paid", "Cancelled"]


def _client(con, cid):
    c = con.execute("SELECT * FROM clients WHERE id = ? AND internal = 0", (cid,)).fetchone()
    if not c:
        abort(404)                   # KJS own staff are not billed
    return dict(c)


def _next_invoice_no(con, month):
    """Next number in the series shared by payroll invoices and other bills."""
    return ob.next_invoice_no(con, get_settings(con), month)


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
    clients = [dict(c) for c in con.execute("SELECT * FROM clients WHERE active = 1 AND internal = 0 ORDER BY sort, id")]
    own = bool(cid and con.execute("SELECT internal FROM clients WHERE id = ?", (cid,)).fetchone()["internal"])
    if cid:
        clients = [c for c in clients if c["id"] == cid]
    sections = [(c, fy_bills(con, c, fy)) for c in clients]
    others = ob.fy_list(con, fy, cid, get_settings(con))
    return render_template("billing/index.html", sections=sections, fy=fy_label(fy), others=others, own=own)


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
        if ob.number_taken(con, d["invoice_no"], payroll_key=(cid, month)):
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
    clients = [dict(c) for c in con.execute("SELECT * FROM clients WHERE internal = 0 ORDER BY sort, id")]
    if cid:
        clients = [c for c in clients if c["id"] == cid]
    other_numbered = [b for b in ob.fy_list(con, fy, cid, get_settings(con))
                      if b["invoice_no"] and b["invoice_date"] and b["status"] != "Cancelled"]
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
        for b in other_numbered:
            if (b["invoice_date"] or "")[:7] == m[:7]:
                agg["invoices"] += 1
                for k in ("taxable", "cgst", "sgst", "igst", "gst", "total"):
                    agg[k] += b["t"][k]
                agg["tds"] += b["tds"] or 0
                agg["received"] += b["amount_received"] or 0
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


# ---------------------------------------------------------------- other bills (made by hand)

def _clients_for_form(con):
    return [dict(r) for r in con.execute(
        "SELECT id, name, bill_to_name, bill_to_line1, bill_to_line2, bill_to_line3, gstin, state_code, default_po "
        "FROM clients WHERE internal = 0 ORDER BY active DESC, sort, id")]


def _other_form(con, bill, lines, problems=None, status=200):
    settings = get_settings(con)
    t = ob.totals(bill, lines, settings)
    when = bill.get("invoice_date") or dt.date.today().isoformat()
    return render_template("billing/other.html", bill=bill, lines=lines, t=t, statuses=STATUSES,
                           gst_rates=ob.GST_RATES, clients=_clients_for_form(con), problems=problems or [],
                           suggest=ob.next_invoice_no(con, settings, when), our_state=settings.get("state_code") or "",
                           default_sac=settings.get("sac_code") or ""), status


@bp.route("/other/new", methods=["GET", "POST"])
@require("operator")
def other_new():
    con = get_db()
    if request.method == "POST":
        return _other_save(con, None)
    _, cid = selected()
    bill = dict(gst_rate=0.18, status="Draft", invoice_date=dt.date.today().isoformat(), client_id=cid)
    if cid:
        c = _client(con, cid)
        bill.update(bill_to_name=c["bill_to_name"] or c["name"], bill_to_gstin=c["gstin"],
                    bill_to_state_code=str(c["state_code"] or ""), po_no=c["default_po"],
                    bill_to_address="\n".join(x for x in (c["bill_to_line1"], c["bill_to_line2"], c["bill_to_line3"]) if x))
    return _other_form(con, bill, [])


@bp.route("/other/<int:bid>", methods=["GET", "POST"])
def other_edit(bid):
    con = get_db()
    bill, lines = ob.load(con, bid)
    if not bill:
        abort(404)
    if request.method == "POST":
        from . import can
        if not can("operator"):
            abort(403)
        return _other_save(con, bill)
    return _other_form(con, bill, lines)


def _other_save(con, old):
    f = request.form
    cid = f.get("client_id")
    d = dict(
        client_id=int(cid) if cid and cid.isdigit() else None,
        bill_to_name=" ".join((f.get("bill_to_name") or "").split()),
        bill_to_address=(f.get("bill_to_address") or "").strip() or None,
        bill_to_gstin=(f.get("bill_to_gstin") or "").strip().upper() or None,
        bill_to_state_code=(f.get("bill_to_state_code") or "").strip() or None,
        invoice_no=form_value("invoice_no"), invoice_date=iso(form_value("invoice_date")),
        po_no=form_value("po_no"), po_date=iso(form_value("po_date")),
        gst_rate=ob.num(f.get("gst_rate")) if ob.num(f.get("gst_rate")) is not None else 0.18,
        notes=(f.get("notes") or "").strip() or None,
        status=f.get("status") if f.get("status") in STATUSES else "Draft",
        tds=form_float("tds", 0), payment_date=iso(form_value("payment_date")),
        amount_received=form_float("amount_received", 0),
    )
    lines, problems = ob.clean_lines(f.getlist("l_desc"), f.getlist("l_sac"), f.getlist("l_qty"),
                                     f.getlist("l_unit"), f.getlist("l_rate"), f.getlist("l_amount"))
    if not d["bill_to_name"]:
        problems.insert(0, "Enter who the bill is for.")
    if d["bill_to_gstin"] and not ob.valid_gstin(d["bill_to_gstin"]):
        problems.append("The GSTIN does not look right (15 characters, e.g. 05ABCDE1234F1Z5).")
    if d["gst_rate"] not in ob.GST_RATES:
        problems.append("Choose a GST rate from the list.")
    if d["invoice_no"] and not d["invoice_date"]:
        problems.append("A numbered bill needs an invoice date.")
    if ob.number_taken(con, d["invoice_no"], other_bill_id=old["id"] if old else None):
        problems.append(f"Invoice number {d['invoice_no']} is already used on another invoice.")
    if problems:
        return _other_form(con, dict(old or {}, **d), lines, problems, 400)
    if old:
        bid = old["id"]
        con.execute(f"UPDATE other_bills SET {', '.join(k + ' = ?' for k in d)} WHERE id = ?", [*d.values(), bid])
        _, old_lines = ob.load(con, bid)
        con.execute("DELETE FROM other_bill_lines WHERE bill_id = ?", (bid,))
        changes = diff(old, d)
        if [(x["description"], x["amount"]) for x in old_lines] != [(x["description"], x["amount"]) for x in lines]:
            changes["lines"] = [len(old_lines), len(lines)]
        audit(con, "other_bill", bid, "update", changes)
    else:
        from ..db import current_user
        cur = con.execute(f"INSERT INTO other_bills({', '.join(d)}, created_by) VALUES ({', '.join('?' * len(d))}, ?)",
                          [*d.values(), current_user()])
        bid = cur.lastrowid
        audit(con, "other_bill", bid, "create", {"bill_to": d["bill_to_name"], "invoice_no": d["invoice_no"]})
    for i, ln in enumerate(lines):
        con.execute("INSERT INTO other_bill_lines(bill_id, sort, description, sac, qty, unit, rate, amount) "
                    "VALUES (?,?,?,?,?,?,?,?)", (bid, i, ln["description"], ln["sac"], ln["qty"], ln["unit"],
                                                 ln["rate"], ln["amount"]))
    con.commit()
    flash("Bill saved.", "ok")
    return redirect(url_for("billing.other_edit", bid=bid))


@bp.route("/other/<int:bid>/delete", methods=["POST"])
@require("operator")
def other_delete(bid):
    con = get_db()
    bill, lines = ob.load(con, bid)
    if not bill:
        abort(404)
    if bill["invoice_no"]:
        flash("A numbered bill cannot be deleted: set its status to Cancelled instead, so the number series has no gap.",
              "error")
        return redirect(url_for("billing.other_edit", bid=bid))
    con.execute("DELETE FROM other_bills WHERE id = ?", (bid,))
    audit(con, "other_bill", bid, "delete", {"bill_to": bill["bill_to_name"], "lines": len(lines)})
    con.commit()
    flash("Draft bill deleted.", "ok")
    return redirect(url_for("billing.index"))


@bp.route("/other/<int:bid>/invoice.pdf")
def other_pdf(bid):
    con = get_db()
    bill, lines = ob.load(con, bid)
    if not bill:
        abort(404)
    settings = get_settings(con)
    from ..output import other_bill_pdf
    data = other_bill_pdf(settings, bill, lines, ob.totals(bill, lines, settings))
    no = (bill["invoice_no"] or f"draft-{bid}").replace("/", "-")
    return send_file(io.BytesIO(data), download_name=f"Invoice-{no}.pdf", mimetype="application/pdf")
