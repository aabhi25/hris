"""Salary payments: bank advices for a month's net pay, only for workers still to be paid."""
from __future__ import annotations

import datetime as dt
import io

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from .. import salary_pay as sp
from ..db import audit, current_user, get_db, get_settings
from ..payouts import MODES, sheet_name
from ..util import inr, iso, month_label, parse_date, xround
from . import require, selected

bp = Blueprint("salary", __name__, url_prefix="/salary-payments")


def _num(v):
    try:
        return float(str(v).replace(",", "").strip()) if str(v or "").strip() != "" else None
    except ValueError:
        return None


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    rows = sp.rows(con, month, cid)
    s = sp.summary(rows)
    tab = request.args.get("tab") or "workers"
    status = request.args.get("status") or ""
    shown = [r for r in rows if not status or r["status"] == status or (status == "Excess" and r["excess"])]
    q = "SELECT a.*, c.name client_name, COUNT(ar.id) n, SUM(ar.amount) amount, SUM(ar.outcome = 'paid') n_paid " \
        "FROM salary_advices a LEFT JOIN clients c ON c.id = a.client_id " \
        "LEFT JOIN salary_advice_rows ar ON ar.advice_id = a.id WHERE a.month = ?"
    p = [month]
    if cid:
        q += " AND (a.client_id = ? OR a.client_id IS NULL)"
        p.append(cid)
    advices = [dict(a) for a in con.execute(q + " GROUP BY a.id ORDER BY a.pay_date DESC, a.id DESC", p)]
    ids = {r["worker_id"] for r in rows}
    other_pay = [dict(x) for x in con.execute(
        "SELECT p.*, w.name FROM salary_payments p JOIN workers w ON w.id = p.worker_id "
        "WHERE p.month = ? AND p.advice_id IS NULL ORDER BY p.paid_on DESC, p.id DESC", (month,))
        if x["worker_id"] in ids]
    settings = get_settings(con)
    last = con.execute("SELECT debit_account, place FROM salary_advices ORDER BY id DESC LIMIT 1").fetchone()
    sel_client = con.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone() if cid else None
    return render_template("salary/index.html", sel_client=sel_client, rows=rows, shown=shown, s=s, tab=tab, status=status, month=month,
                           advices=advices, other_pay=other_pay, pending=[r for r in rows if r["to_pay"]],
                           debit=(last["debit_account"] if last else None) or settings.get("bank_account") or "",
                           place=(last["place"] if last else None) or settings.get("bonus_advice_place") or "",
                           today=dt.date.today().isoformat())


@bp.route("/advice", methods=["POST"])
@require("operator")
def make_advice():
    con = get_db()
    month = request.form.get("month") or selected()[0]
    _, cid = selected()
    ids = {int(x) for x in request.form.getlist("wid") if x.isdigit()}
    pay_date = iso(request.form.get("pay_date"))
    rows = {r["worker_id"]: r for r in sp.rows(con, month, cid)}
    picked = [rows[i] for i in sorted(ids, key=lambda i: rows[i]["sr"] if i in rows else 0) if i in rows]
    problems = []
    if not picked:
        problems.append("Tick the workers to put in the bank advice.")
    if not pay_date:
        problems.append("Enter the payment date.")
    for r in picked:
        if not r["to_pay"]:
            problems.append(f"{r['name']} is {r['status'].lower()}, so cannot be paid again.")
        elif not r["locked"]:
            problems.append(f"{r['name']}: lock the payroll for {month_label(month)} first.")
        elif not r["has_bank"]:
            problems.append(f"{r['name']} has no bank account or IFSC.")
    if problems:
        for p in problems:
            flash(p, "error")
        return redirect(url_for("salary.index", tab="advice"))
    cur = con.execute("INSERT INTO salary_advices(month, client_id, pay_date, debit_account, place, created_by) "
                      "VALUES (?,?,?,?,?,?)", (month, cid, pay_date,
                                               (request.form.get("debit_account") or "").strip() or None,
                                               (request.form.get("place") or "").strip() or None, current_user()))
    aid = cur.lastrowid
    for r in picked:
        con.execute("INSERT INTO salary_advice_rows(advice_id, worker_id, month, sr, code, name, ifsc, bank_account, "
                    "amount) VALUES (?,?,?,?,?,?,?,?,?)", (aid, r["worker_id"], month, r["sr"], r["code"], r["name"],
                                                           r["bank_ifsc"], r["account"], r["balance"]))
    total = sum(r["balance"] for r in picked)
    audit(con, "salary_advice", aid, "create", dict(month=month, workers=len(picked), amount=total, pay_date=pay_date))
    con.commit()
    flash(f"Bank advice made for {len(picked)} workers, ₹{inr(xround(total))}. Download it for the bank. These workers are now "
          "out of the pending list; once the bank has paid, mark the advice paid.", "ok")
    return redirect(url_for("salary.advice", aid=aid))


def _advice(con, aid):
    a = con.execute("SELECT a.*, c.name client_name FROM salary_advices a LEFT JOIN clients c ON c.id = a.client_id "
                    "WHERE a.id = ?", (aid,)).fetchone()
    if not a:
        abort(404)
    return dict(a)


def _lines(con, aid):
    return [dict(x) for x in con.execute("SELECT * FROM salary_advice_rows WHERE advice_id = ? ORDER BY sr, id", (aid,))]


@bp.route("/advice/<int:aid>")
def advice(aid):
    con = get_db()
    a = _advice(con, aid)
    lines = _lines(con, aid)
    return render_template("salary/advice.html", a=a, lines=lines, total=sum(x["amount"] for x in lines),
                           sheet=sheet_name(a["pay_date"], sp.advice_label(a["month"])))


@bp.route("/advice/<int:aid>.xlsx")
def advice_xlsx(aid):
    con = get_db()
    a = _advice(con, aid)
    lines = _lines(con, aid)
    if a["status"] == "Paid":
        lines = [x for x in lines if x["outcome"] == "paid"]
    s = get_settings(con)
    data = sp.advice_xlsx(a, lines, s.get("bonus_advice_type") or "", s.get("salary_advice_scheme") or "SALARY")
    audit(con, "export", aid, "salary_advice", {"workers": len(lines)})
    con.commit()
    return send_file(io.BytesIO(data), as_attachment=True,
                     download_name=f"Salary-advice-{a['month'][:7]}-paid-{a['pay_date']}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/advice/<int:aid>/paid", methods=["POST"])
@require("operator")
def advice_paid(aid):
    """The bank has paid: ticked workers become Paid; unticked ones (returned by the bank) go back to pending."""
    con = get_db()
    a = _advice(con, aid)
    if a["status"] != "Open":
        flash("This advice is already closed.", "error")
        return redirect(url_for("salary.advice", aid=aid))
    paid_ids = {int(x) for x in request.form.getlist("line") if x.isdigit()}
    paid_on = iso(request.form.get("paid_on")) or a["pay_date"]
    n = amt = 0
    lines = _lines(con, aid)
    for ln in lines:
        if ln["id"] in paid_ids:
            con.execute("INSERT INTO salary_payments(worker_id, month, amount, paid_on, mode, advice_id, note, created_by) "
                        "VALUES (?,?,?,?,?,?,?,?)", (ln["worker_id"], ln["month"], ln["amount"], paid_on, "Bank", aid,
                                                     f"Bank advice of {parse_date(a['pay_date']):%d-%m-%Y}",
                                                     current_user()))
            con.execute("UPDATE salary_advice_rows SET outcome = 'paid' WHERE id = ?", (ln["id"],))
            n += 1
            amt += ln["amount"]
        else:
            con.execute("UPDATE salary_advice_rows SET outcome = 'returned' WHERE id = ?", (ln["id"],))
    con.execute("UPDATE salary_advices SET status = 'Paid', closed_at = datetime('now'), closed_by = ? WHERE id = ?",
                (current_user(), aid))
    audit(con, "salary_advice", aid, "paid", dict(paid=n, amount=amt, paid_on=paid_on))
    con.commit()
    left = len(lines) - n
    flash(f"{n} workers marked paid (₹{inr(xround(amt))})." + (f" {left} not paid by the bank are back in the pending list."
                                                      if left else ""), "ok")
    return redirect(url_for("salary.advice", aid=aid))


@bp.route("/advice/<int:aid>/cancel", methods=["POST"])
@require("operator")
def advice_cancel(aid):
    con = get_db()
    a = _advice(con, aid)
    if a["status"] != "Open":
        flash("Only an open advice can be cancelled.", "error")
        return redirect(url_for("salary.advice", aid=aid))
    con.execute("UPDATE salary_advices SET status = 'Cancelled', closed_at = datetime('now'), closed_by = ? "
                "WHERE id = ?", (current_user(), aid))
    con.execute("UPDATE salary_advice_rows SET outcome = 'returned' WHERE advice_id = ?", (aid,))
    audit(con, "salary_advice", aid, "cancel", {})
    con.commit()
    flash("Advice cancelled: its workers are back in the pending list. Make sure the bank has not processed it.", "ok")
    return redirect(url_for("salary.index", tab="payments"))


# ---------------------------------------------------------------- one worker's month

def _worker_row(con, wid, month):
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w:
        abort(404)
    r = next((x for x in sp.rows(con, month, None) if x["worker_id"] == wid), None)
    return w, r


@bp.route("/worker/<int:wid>/<month>")
def worker(wid, month):
    con = get_db()
    w, r = _worker_row(con, wid, month)
    if not r:
        flash(f"{w['name']} is not in the payroll for {month_label(month)}.", "error")
        return redirect(url_for("salary.index"))
    history = [dict(a) for a in con.execute(
        "SELECT ar.*, a.pay_date, a.status FROM salary_advice_rows ar JOIN salary_advices a ON a.id = ar.advice_id "
        "WHERE ar.worker_id = ? AND ar.month = ? ORDER BY a.pay_date DESC, a.id DESC", (wid, month))]
    return render_template("salary/worker.html", w=w, r=r, month=month, modes=MODES, history=history,
                           today=dt.date.today().isoformat())


@bp.route("/worker/<int:wid>/<month>/payment", methods=["POST"])
@require("operator")
def add_payment(wid, month):
    """A payment made outside a bank advice (cheque, cash, or a transfer made directly)."""
    con = get_db()
    w, r = _worker_row(con, wid, month)
    if not r:
        abort(404)
    amount = _num(request.form.get("amount"))
    paid_on = iso(request.form.get("paid_on"))
    mode = request.form.get("mode") if request.form.get("mode") in MODES else "Bank"
    extra = request.form.get("confirm_extra") == "1"
    if r["advice"]:
        flash("This worker is in an open bank advice. Mark that advice paid, or take the worker out of it, first.",
              "error")
    elif not amount or amount <= 0 or not paid_on:
        flash("Enter the amount and the date it was paid.", "error")
    elif r["balance"] <= 0 and not extra:
        flash("This month's salary is already paid in full. Tick \"Pay more than the salary\" to record it anyway.",
              "error")
    elif amount > r["balance"] + 1 and not extra:
        flash(f"That is more than the balance of ₹{inr(xround(r['balance']))}. Tick \"Pay more than the salary\" to record it "
              "anyway.", "error")
    else:
        cur = con.execute("INSERT INTO salary_payments(worker_id, month, amount, paid_on, mode, note, created_by) "
                          "VALUES (?,?,?,?,?,?,?)", (wid, month, amount, paid_on, mode,
                                                     (request.form.get("note") or "").strip() or None, current_user()))
        audit(con, "salary_payment", cur.lastrowid, "create", dict(worker=wid, month=month, amount=amount,
                                                                    paid_on=paid_on, mode=mode))
        con.commit()
        flash("Payment recorded.", "ok")
    return redirect(url_for("salary.worker", wid=wid, month=month))


@bp.route("/payment/<int:pid>/delete", methods=["POST"])
@require("admin")
def delete_payment(pid):
    con = get_db()
    p = con.execute("SELECT * FROM salary_payments WHERE id = ?", (pid,)).fetchone()
    if not p:
        abort(404)
    if p["advice_id"]:
        con.execute("UPDATE salary_advice_rows SET outcome = 'returned' WHERE advice_id = ? AND worker_id = ? "
                    "AND month = ?", (p["advice_id"], p["worker_id"], p["month"]))
    con.execute("DELETE FROM salary_payments WHERE id = ?", (pid,))
    audit(con, "salary_payment", pid, "delete", dict(worker=p["worker_id"], month=p["month"], amount=p["amount"]))
    con.commit()
    flash("Payment removed: the worker is back to pending for that amount.", "ok")
    return redirect(url_for("salary.worker", wid=p["worker_id"], month=p["month"]))
