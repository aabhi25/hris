"""Bonus: yearly registers, bank advices for workers still to be paid, payment status."""
from __future__ import annotations

import datetime as dt
import io
import json

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from .. import bank_confirm as bc
from .. import bonus as bn
from ..db import audit, current_user, get_db, get_settings
from ..util import fy_label, inr, iso, parse_date, xround
from . import can, require

bp = Blueprint("bonus", __name__, url_prefix="/bonus")


def _reg(con, rid):
    reg = bn.get_register(con, rid)
    if not reg:
        abort(404)
    return reg


def _pct(v, default):
    try:
        x = float(str(v).replace("%", "").strip())
    except (TypeError, ValueError):
        return default
    return x / 100 if x > 1 else x


def _num(v):
    try:
        return float(str(v).replace(",", "").strip()) if str(v or "").strip() != "" else None
    except ValueError:
        return None


@bp.route("/")
def index():
    con = get_db()
    regs = [dict(r) for r in con.execute(
        "SELECT b.*, c.name client_name FROM bonus_registers b LEFT JOIN clients c ON c.id = b.client_id "
        "ORDER BY b.fy DESC, b.name")]
    for r in regs:
        r["s"] = bn.summary(bn.rows_with_status(con, r))
        r["open_advices"] = con.execute("SELECT COUNT(*) FROM bonus_advices WHERE register_id = ? AND status = 'Open'",
                                        (r["id"],)).fetchone()[0]
    return render_template("bonus/index.html", regs=regs)


@bp.route("/new", methods=["GET", "POST"])
@require("operator")
def new():
    con = get_db()
    settings = get_settings(con)
    clients = [dict(c) for c in con.execute("SELECT id, name FROM clients ORDER BY active DESC, sort, id")]
    fys = bn.fy_choices()
    f = request.form
    form = dict(fy=int(f.get("fy") or fys[0]), name=(f.get("name") or "").strip(),
                client_id=int(f["client_id"]) if (f.get("client_id") or "").isdigit() else None,
                bonus_rate=_pct(f.get("bonus_rate") or settings.get("bonus_rate"), 0.0833),
                min_days=_num(f.get("min_days") or settings.get("bonus_min_days")) or 30,
                source=f.get("source") or "excel")
    problems = []
    if request.method == "POST":
        if not 0.0833 - 1e-9 <= form["bonus_rate"] <= 0.20 + 1e-9:
            problems.append("The bonus % must be between 8.33 and 20.")
        if form["source"] == "excel":
            up = request.files.get("file")
            if not up or not up.filename:
                problems.append("Choose the bonus sheet (Excel file).")
            else:
                try:
                    sheets = bn.parse_workbook(up.read())
                except Exception:          # noqa: BLE001 - any unreadable file
                    sheets = None
                if not sheets:
                    problems.append("No bonus sheet found in that file. It needs a header row with Employee's Code, "
                                    "Name and a Days column for each month, with the month's date in the row above.")
                else:
                    if form["name"] and len(sheets) == 1:
                        sheets[0]["name"] = form["name"]
                    made, skipped = [], []
                    for sh in sheets:
                        if con.execute("SELECT 1 FROM bonus_registers WHERE fy = ? AND name = ?",
                                       (sh["fy"], sh["name"])).fetchone():
                            skipped.append(f"{sh['name']} {fy_label(sh['fy'])}")
                            continue
                        cur = con.execute("INSERT INTO bonus_registers(fy, name, client_id, bonus_rate, min_days, "
                                          "created_by) VALUES (?,?,?,?,?,?)",
                                          (sh["fy"], sh["name"], form["client_id"], form["bonus_rate"],
                                           form["min_days"], current_user()))
                        res = bn.import_sheet(con, cur.lastrowid, sh, current_user())
                        audit(con, "bonus_register", cur.lastrowid, "import", dict(sheet=sh["sheet"], **res))
                        made.append((cur.lastrowid, sh, res))
                    con.commit()
                    for rid, sh, res in made:
                        flash(f"{sh['name']} (FY {fy_label(sh['fy'])}): {res['rows']} workers read from sheet "
                              f"\"{sh['sheet']}\", {res['matched']} matched to workers in the app, "
                              f"{res['payments']} payments already made brought in.", "ok")
                    for s in skipped:
                        flash(f"{s} already exists, so that sheet was skipped. Delete the register first to read it again.",
                              "error")
                    if made:
                        return redirect(url_for("bonus.register", rid=made[0][0]) if len(made) == 1
                                        else url_for("bonus.index"))
                    return redirect(url_for("bonus.index"))
        else:
            if not form["name"]:
                problems.append("Give the register a name, e.g. the department or site.")
            elif con.execute("SELECT 1 FROM bonus_registers WHERE fy = ? AND name = ?",
                             (form["fy"], form["name"])).fetchone():
                problems.append(f"There is already a register called {form['name']} for FY {fy_label(form['fy'])}.")
            if not problems:
                cur = con.execute("INSERT INTO bonus_registers(fy, name, client_id, bonus_rate, min_days, created_by) "
                                  "VALUES (?,?,?,?,?,?)", (form["fy"], form["name"], form["client_id"],
                                                           form["bonus_rate"], form["min_days"], current_user()))
                rid = cur.lastrowid
                res = {}
                if form["source"] == "payroll":
                    res = bn.fill_from_payroll(con, bn.get_register(con, rid))
                audit(con, "bonus_register", rid, "create", dict(name=form["name"], fy=form["fy"], **res))
                con.commit()
                if form["source"] == "payroll":
                    flash(f"{res['added']} workers added with their days from the payroll"
                          + (f" ({', '.join(res['months'])})." if res["months"] else
                             ". There is no payroll in the app for that year yet, so add the days by hand or read "
                             "them from your bonus sheet."), "ok")
                return redirect(url_for("bonus.register", rid=rid))
    return render_template("bonus/new.html", form=form, clients=clients, fys=fys, problems=problems), \
        400 if problems else 200


@bp.route("/<int:rid>")
def register(rid):
    con = get_db()
    reg = _reg(con, rid)
    rows = bn.rows_with_status(con, reg)
    s = bn.summary(rows)
    tab = request.args.get("tab") or "register"
    status = request.args.get("status") or ""
    shown = [r for r in rows if not status or r["status"] == status
             or (status == "Excess" and r["excess"])]
    advices = [dict(a) for a in con.execute(
        "SELECT a.*, COUNT(ar.id) n, SUM(ar.amount) amount, SUM(ar.outcome = 'paid') n_paid, "
        "SUM(CASE WHEN ar.outcome = 'paid' THEN ar.amount ELSE 0 END) amount_paid "
        "FROM bonus_advices a LEFT JOIN bonus_advice_rows ar ON ar.advice_id = a.id "
        "WHERE a.register_id = ? GROUP BY a.id ORDER BY a.pay_date DESC, a.id DESC", (rid,))]
    other_pay = [dict(p) for p in con.execute(
        "SELECT p.*, r.name, r.code, r.sr FROM bonus_payments p JOIN bonus_rows r ON r.id = p.row_id "
        "WHERE r.register_id = ? AND p.advice_id IS NULL ORDER BY p.paid_on DESC, p.id DESC", (rid,))]
    uploads = [dict(u) for u in con.execute(
        "SELECT id, filename, sheet, sheet_date, status, lines_n, total, paid_n, paid_amount, problems_n, warnings_n, "
        "returned_n, paid_on, uploaded_at, uploaded_by, closed_by FROM bonus_uploads WHERE register_id = ? "
        "ORDER BY id DESC", (rid,))]
    settings = get_settings(con)
    last = advices[0] if advices else {}
    return render_template("bonus/register.html", reg=reg, rows=rows, shown=shown, s=s, tab=tab, status=status,
                           advices=advices, other_pay=other_pay, uploads=uploads,
                           open_advices=[a for a in advices if a["status"] == "Open"], months=bn.MONTHS, fy=fy_label(reg["fy"]),
                           pending=[r for r in rows if r["can_advise"]],
                           debit=last.get("debit_account") or settings.get("bank_account") or "",
                           place=last.get("place") or settings.get("bonus_advice_place") or "",
                           today=dt.date.today().isoformat(),
                           payroll_months=[bn.MONTHS[i] for i in bn.payroll_months(con, reg["fy"], reg["client_id"])])


@bp.route("/<int:rid>/settings", methods=["POST"])
@require("operator")
def register_settings(rid):
    con = get_db()
    reg = _reg(con, rid)
    name = (request.form.get("name") or "").strip() or reg["name"]
    rate = _pct(request.form.get("bonus_rate"), reg["bonus_rate"])
    min_days = _num(request.form.get("min_days"))
    if not 0.0833 - 1e-9 <= rate <= 0.20 + 1e-9:
        flash("The bonus % must be between 8.33 and 20.", "error")
    elif name != reg["name"] and con.execute("SELECT 1 FROM bonus_registers WHERE fy = ? AND name = ? AND id <> ?",
                                             (reg["fy"], name, rid)).fetchone():
        flash("Another register for this year already has that name.", "error")
    else:
        d = dict(name=name, bonus_rate=rate, min_days=min_days if min_days is not None else reg["min_days"],
                 notes=(request.form.get("notes") or "").strip() or None)
        con.execute("UPDATE bonus_registers SET name = ?, bonus_rate = ?, min_days = ?, notes = ? WHERE id = ?",
                    (*d.values(), rid))
        audit(con, "bonus_register", rid, "update", {k: [reg[k], v] for k, v in d.items() if reg[k] != v})
        con.commit()
        flash("Register saved.", "ok")
    return redirect(url_for("bonus.register", rid=rid, tab="settings"))


@bp.route("/<int:rid>/refresh", methods=["POST"])
@require("operator")
def refresh(rid):
    con = get_db()
    reg = _reg(con, rid)
    res = bn.fill_from_payroll(con, reg)
    audit(con, "bonus_register", rid, "payroll", res)
    con.commit()
    if res["months"]:
        flash(f"Days taken from the payroll for {', '.join(res['months'])}: {res['updated']} workers updated, "
              f"{res['added']} added. Other months were left as they were.", "ok")
    else:
        flash("The app has no payroll for this year yet, so nothing changed.", "error")
    return redirect(url_for("bonus.register", rid=rid))


@bp.route("/<int:rid>/delete", methods=["POST"])
@require("admin")
def delete(rid):
    con = get_db()
    reg = _reg(con, rid)
    n = con.execute("SELECT COUNT(*) FROM bonus_advices WHERE register_id = ? AND status <> 'Cancelled'",
                    (rid,)).fetchone()[0]
    n += con.execute("SELECT COUNT(*) FROM bonus_uploads WHERE register_id = ? AND status = 'Applied'",
                     (rid,)).fetchone()[0]
    if n:
        flash("This register has bank advices or bank confirmations, so it cannot be deleted.", "error")
        return redirect(url_for("bonus.register", rid=rid, tab="settings"))
    con.execute("DELETE FROM bonus_registers WHERE id = ?", (rid,))
    audit(con, "bonus_register", rid, "delete", dict(name=reg["name"], fy=reg["fy"]))
    con.commit()
    flash(f"Register {reg['name']} deleted.", "ok")
    return redirect(url_for("bonus.index"))


@bp.route("/<int:rid>/register.xlsx")
def register_xlsx(rid):
    con = get_db()
    reg = _reg(con, rid)
    data = bn.register_xlsx(reg, bn.rows_with_status(con, reg))
    audit(con, "export", rid, "bonus_register", {"name": reg["name"]})
    con.commit()
    return send_file(io.BytesIO(data), as_attachment=True,
                     download_name=f"Bonus-{reg['name']}-FY{fy_label(reg['fy'])}.xlsx".replace(" ", "-"),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---------------------------------------------------------------- rows

@bp.route("/<int:rid>/rows", methods=["POST"])
@require("operator")
def add_row(rid):
    con = get_db()
    reg = _reg(con, rid)
    code = (request.form.get("code") or "").strip()
    w = bn.find_worker(con, code)
    if code and con.execute("SELECT 1 FROM bonus_rows WHERE register_id = ? AND code = ?", (rid, code)).fetchone():
        flash(f"{code} is already in this register.", "error")
        return redirect(url_for("bonus.register", rid=rid))
    name = (request.form.get("name") or "").strip() or (w["client_name_alias"] or w["name"] if w else "")
    if not name:
        flash("No worker has that code. Type the name too to add someone who is not in the app.", "error")
        return redirect(url_for("bonus.register", rid=rid))
    rate = 0
    if w:
        r = con.execute("SELECT basic FROM wage_rates WHERE worker_id = ? AND effective_from <= ? "
                        "ORDER BY effective_from DESC LIMIT 1", (w["id"], f"{reg['fy'] + 1}-03-31")).fetchone()
        rate = r["basic"] if r else 0
    sr = (con.execute("SELECT MAX(sr) FROM bonus_rows WHERE register_id = ?", (rid,)).fetchone()[0] or 0) + 1
    cur = con.execute("INSERT INTO bonus_rows(register_id, sr, worker_id, code, name, father_name, designation, "
                      "department, rate, days) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (rid, sr, w["id"] if w else None, (w["code"] or w["emp_id"]) if w else code or None, name,
                       w["father_name"] if w else None, w["designation"] if w else None,
                       w["department"] if w else None, rate, json.dumps([0] * 12)))
    audit(con, "bonus_row", cur.lastrowid, "create", dict(register=rid, code=code, name=name))
    con.commit()
    return redirect(url_for("bonus.row", row_id=cur.lastrowid))


def _row(con, row_id):
    r = con.execute("SELECT * FROM bonus_rows WHERE id = ?", (row_id,)).fetchone()
    if not r:
        abort(404)
    return dict(r)


@bp.route("/row/<int:row_id>", methods=["GET", "POST"])
def row(row_id):
    con = get_db()
    raw = _row(con, row_id)
    reg = _reg(con, raw["register_id"])
    if request.method == "POST":
        if not can("operator"):
            abort(403)
        f = request.form
        days = [_num(f.get(f"d{i}")) or 0 for i in range(12)]
        rate = _num(f.get("rate"))
        problems = []
        if rate is None or rate < 0:
            problems.append("Enter the monthly rate.")
        if any(d < 0 or d > 31 for d in days):
            problems.append("Days in a month must be between 0 and 31.")
        ifsc = (f.get("ifsc") or "").strip().upper() or None
        if ifsc and not bn.IFSC_RE.match(ifsc):
            problems.append("The IFSC does not look right (11 characters, e.g. SBIN0001234).")
        acc = "".join((f.get("bank_account") or "").split()) or None
        if acc and not acc.isdigit():
            problems.append("The bank account number should be digits only.")
        if problems:
            for p in problems:
                flash(p, "error")
            return redirect(url_for("bonus.row", row_id=row_id))
        d = dict(name=(f.get("name") or "").strip() or raw["name"], father_name=(f.get("father_name") or "").strip() or None,
                 designation=(f.get("designation") or "").strip() or None,
                 department=(f.get("department") or "").strip() or None, rate=rate, days=json.dumps(days),
                 eligible=f.get("eligible") if f.get("eligible") in ("yes", "no") else None,
                 bank_account=acc, ifsc=ifsc, note=(f.get("note") or "").strip() or None)
        con.execute(f"UPDATE bonus_rows SET {', '.join(k + ' = ?' for k in d)} WHERE id = ?", (*d.values(), row_id))
        audit(con, "bonus_row", row_id, "update", {k: [raw[k], v] for k, v in d.items() if raw[k] != v})
        con.commit()
        flash("Saved.", "ok")
        return redirect(url_for("bonus.row", row_id=row_id))
    rows = bn.rows_with_status(con, reg)
    r = next(x for x in rows if x["id"] == row_id)
    w = con.execute("SELECT * FROM workers WHERE id = ?", (r["worker_id"],)).fetchone() if r["worker_id"] else None
    history = [dict(a) for a in con.execute(
        "SELECT ar.*, a.pay_date, a.status FROM bonus_advice_rows ar JOIN bonus_advices a ON a.id = ar.advice_id "
        "WHERE ar.row_id = ? ORDER BY a.pay_date DESC, a.id DESC", (row_id,))]
    return render_template("bonus/row.html", reg=reg, r=r, w=w, months=bn.MONTHS, modes=bn.MANUAL_MODES,
                           history=history, fy=fy_label(reg["fy"]), today=dt.date.today().isoformat())


@bp.route("/row/<int:row_id>/delete", methods=["POST"])
@require("operator")
def delete_row(row_id):
    con = get_db()
    r = _row(con, row_id)
    used = con.execute("SELECT (SELECT COUNT(*) FROM bonus_payments WHERE row_id = ?) + "
                       "(SELECT COUNT(*) FROM bonus_advice_rows WHERE row_id = ?)", (row_id, row_id)).fetchone()[0]
    if used:
        flash("This worker has payments or bank advices recorded, so the row cannot be removed.", "error")
        return redirect(url_for("bonus.row", row_id=row_id))
    con.execute("DELETE FROM bonus_rows WHERE id = ?", (row_id,))
    audit(con, "bonus_row", row_id, "delete", dict(register=r["register_id"], code=r["code"], name=r["name"]))
    con.commit()
    flash(f"{r['name']} removed from the register.", "ok")
    return redirect(url_for("bonus.register", rid=r["register_id"]))


@bp.route("/row/<int:row_id>/payment", methods=["POST"])
@require("operator")
def add_payment(row_id):
    """A payment made outside a bank advice (cheque, cash, or a transfer made directly)."""
    con = get_db()
    raw = _row(con, row_id)
    reg = _reg(con, raw["register_id"])
    r = next(x for x in bn.rows_with_status(con, reg) if x["id"] == row_id)
    amount = _num(request.form.get("amount"))
    paid_on = iso(request.form.get("paid_on"))
    mode = request.form.get("mode")
    if mode not in bn.MANUAL_MODES:
        flash("Bank payments are marked paid by uploading the bank's confirmed sheet (Bank confirmation tab). "
              "Record cheque or cash payments here.", "error")
    elif r["advice"]:
        flash("This worker is in an open bank advice. Mark that advice paid, or take the worker out of it, first.",
              "error")
    elif not amount or amount <= 0 or not paid_on:
        flash("Enter the amount and the date it was paid.", "error")
    elif r["balance"] <= 0 and request.form.get("confirm_extra") != "1":
        flash("This worker's bonus is already paid in full. Tick \"Pay more than the bonus\" to record it anyway.",
              "error")
    elif amount > r["balance"] + 1 and request.form.get("confirm_extra") != "1":
        flash(f"That is more than the balance of ₹{inr(xround(r['balance']))}. Tick \"Pay more than the bonus\" to record it anyway.",
              "error")
    else:
        cur = con.execute("INSERT INTO bonus_payments(row_id, amount, paid_on, mode, note, created_by) "
                          "VALUES (?,?,?,?,?,?)", (row_id, amount, paid_on, mode,
                                                   (request.form.get("note") or "").strip() or None, current_user()))
        audit(con, "bonus_payment", cur.lastrowid, "create", dict(row=row_id, amount=amount, paid_on=paid_on,
                                                                   mode=mode))
        con.commit()
        flash("Payment recorded.", "ok")
    return redirect(url_for("bonus.row", row_id=row_id))


@bp.route("/payment/<int:pid>/delete", methods=["POST"])
@require("admin")
def delete_payment(pid):
    con = get_db()
    p = con.execute("SELECT * FROM bonus_payments WHERE id = ?", (pid,)).fetchone()
    if not p:
        abort(404)
    if p["advice_id"]:
        con.execute("UPDATE bonus_advice_rows SET outcome = 'returned' WHERE advice_id = ? AND row_id = ?",
                    (p["advice_id"], p["row_id"]))
    con.execute("UPDATE bonus_upload_lines SET result = 'removed', message = 'Payment removed afterwards by ' || ? "
                "WHERE payment_id = ?", (current_user(), pid))
    con.execute("DELETE FROM bonus_payments WHERE id = ?", (pid,))
    audit(con, "bonus_payment", pid, "delete", dict(row=p["row_id"], amount=p["amount"], paid_on=p["paid_on"]))
    con.commit()
    flash("Payment removed: the worker is back to pending for that amount.", "ok")
    return redirect(request.form.get("next") or url_for("bonus.row", row_id=p["row_id"]))


@bp.route("/<int:rid>/bank-details", methods=["POST"])
@require("operator")
def bank_details(rid):
    """Bank details for many rows at once, pasted from Excel (for workers not in the app)."""
    con = get_db()
    reg = _reg(con, rid)
    lines, bad = bn.parse_bank_lines(request.form.get("text") or "")
    by_code = {r["code"]: r for r in con.execute("SELECT id, code FROM bonus_rows WHERE register_id = ?", (rid,))
               if r["code"]}
    done, unknown = 0, []
    for code, acc, ifsc in lines:
        r = by_code.get(code)
        if not r:
            unknown.append(code)
            continue
        con.execute("UPDATE bonus_rows SET bank_account = ?, ifsc = ? WHERE id = ?", (acc, ifsc, r["id"]))
        done += 1
    if done:
        audit(con, "bonus_register", rid, "bank_details", dict(rows=done))
        con.commit()
        flash(f"Bank details saved for {done} workers.", "ok")
    if unknown:
        flash(f"Not in this register: {', '.join(unknown[:15])}{' …' if len(unknown) > 15 else ''}", "error")
    if bad:
        flash(f"{len(bad)} lines had no valid IFSC or account number, e.g. \"{bad[0]}\".", "error")
    if not done and not unknown and not bad:
        flash("Nothing to save: paste the Code, Bank A/c no. and IFSC columns.", "error")
    return redirect(url_for("bonus.register", rid=rid, tab="advice"))


# ---------------------------------------------------------------- bank advices

@bp.route("/<int:rid>/advice", methods=["POST"])
@require("operator")
def make_advice(rid):
    con = get_db()
    reg = _reg(con, rid)
    ids = {int(x) for x in request.form.getlist("rid") if x.isdigit()}
    pay_date = iso(request.form.get("pay_date"))
    rows = {r["id"]: r for r in bn.rows_with_status(con, reg)}
    picked = [rows[i] for i in sorted(ids, key=lambda i: (rows[i]["sr"] or 0, i)) if i in rows] if ids else []
    problems = []
    if not picked:
        problems.append("Tick the workers to put in the bank advice.")
    if not pay_date:
        problems.append("Enter the payment date.")
    for r in picked:
        if not r["can_advise"]:
            problems.append(f"{r['name']} is {r['status'].lower()}, so cannot be paid again.")
        elif not r["has_bank"]:
            problems.append(f"{r['name']} has no bank account or IFSC.")
    if problems:
        for p in problems:
            flash(p, "error")
        return redirect(url_for("bonus.register", rid=rid, tab="advice"))
    cur = con.execute("INSERT INTO bonus_advices(register_id, pay_date, debit_account, place, created_by) "
                      "VALUES (?,?,?,?,?)", (rid, pay_date, (request.form.get("debit_account") or "").strip() or None,
                                             (request.form.get("place") or "").strip() or None, current_user()))
    aid = cur.lastrowid
    for r in picked:
        con.execute("INSERT INTO bonus_advice_rows(advice_id, row_id, sr, name, ifsc, bank_account, amount) "
                    "VALUES (?,?,?,?,?,?,?)", (aid, r["id"], r["sr"], r["name"], r["bank_ifsc"], r["account"],
                                               r["balance"]))
    total = sum(r["balance"] for r in picked)
    audit(con, "bonus_advice", aid, "create", dict(register=rid, workers=len(picked), amount=total, pay_date=pay_date))
    con.commit()
    flash(f"Bank advice made for {len(picked)} workers, ₹{inr(xround(total))}. Download it for the bank. These workers are now "
          "out of the pending list; once the bank confirms payment, upload the confirmed sheet under Bank confirmation.", "ok")
    return redirect(url_for("bonus.advice", aid=aid))


def _advice(con, aid):
    a = con.execute("SELECT * FROM bonus_advices WHERE id = ?", (aid,)).fetchone()
    if not a:
        abort(404)
    return dict(a)


def _lines(con, aid):
    return [dict(x) for x in con.execute(
        "SELECT ar.*, r.code FROM bonus_advice_rows ar JOIN bonus_rows r ON r.id = ar.row_id WHERE ar.advice_id = ? "
        "ORDER BY ar.sr, ar.id", (aid,))]


@bp.route("/advice/<int:aid>")
def advice(aid):
    con = get_db()
    a = _advice(con, aid)
    reg = _reg(con, a["register_id"])
    lines = _lines(con, aid)
    return render_template("bonus/advice.html", a=a, reg=reg, lines=lines, fy=fy_label(reg["fy"]),
                           total=sum(x["amount"] for x in lines), sheet=bn.advice_sheet_name(a, reg))


@bp.route("/advice/<int:aid>.xlsx")
def advice_xlsx(aid):
    con = get_db()
    a = _advice(con, aid)
    reg = _reg(con, a["register_id"])
    lines = _lines(con, aid)
    if a["status"] == "Paid":
        lines = [x for x in lines if x["outcome"] == "paid"]
    data = bn.advice_xlsx(a, reg, lines, get_settings(con).get("bonus_advice_type") or "")
    audit(con, "export", aid, "bonus_advice", {"workers": len(lines)})
    con.commit()
    return send_file(io.BytesIO(data), as_attachment=True,
                     download_name=f"Bonus-advice-{reg['name']}-{a['pay_date']}.xlsx".replace(" ", "-"),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/advice/<int:aid>/cancel", methods=["POST"])
@require("operator")
def advice_cancel(aid):
    con = get_db()
    a = _advice(con, aid)
    if a["status"] != "Open":
        flash("Only an open advice can be cancelled.", "error")
        return redirect(url_for("bonus.advice", aid=aid))
    paid = con.execute("SELECT COUNT(*) FROM bonus_advice_rows WHERE advice_id = ? AND outcome = 'paid'",
                       (aid,)).fetchone()[0]
    con.execute("UPDATE bonus_advices SET status = ?, closed_at = datetime('now'), closed_by = ? WHERE id = ?",
                ("Paid" if paid else "Cancelled", current_user(), aid))
    con.execute("UPDATE bonus_advice_rows SET outcome = 'returned' WHERE advice_id = ? AND outcome IS NULL", (aid,))
    audit(con, "bonus_advice", aid, "cancel", dict(already_paid=paid))
    con.commit()
    flash(("Advice closed: workers not yet confirmed are back in the pending list; the ones already confirmed stay paid."
           if paid else "Advice cancelled: its workers are back in the pending list.")
          + " Make sure the bank has not processed them.", "ok")
    return redirect(url_for("bonus.register", rid=a["register_id"], tab="advice"))


# ---------------------------------------------------------------- bank confirmation uploads

LABELS = dict(bn.ERRORS, ok="Ready to mark paid", warn="Ready · check", paid="Marked paid",
              removed="Payment removed later")


def _upload(con, uid):
    u = con.execute("SELECT * FROM bonus_uploads WHERE id = ?", (uid,)).fetchone()
    if not u:
        abort(404)
    return dict(u)


def _for_check(lines):
    return [dict(x, bad=x["message"] if x["result"] == "bad" else None) for x in lines]


def _view_lines(con, reg, up):
    """Lines with their result: checked live while under review, as recorded once applied or discarded."""
    stored = bn.upload_lines(con, up["id"])
    if up["status"] == "Review":
        chk = bn.check_upload(con, reg, _for_check(stored))
        for x in chk["lines"]:
            x.update(text=" ".join(x["notes"]), label=LABELS[x["result"]],
                     row_name=x["row"]["name"] if x["row"] else None, row_code=x["row"]["code"] if x["row"] else None)
        return chk["lines"], chk
    rows = {r["id"]: r for r in con.execute("SELECT id, name, code FROM bonus_rows WHERE register_id = ?", (reg["id"],))}
    for x in stored:
        r = rows.get(x["row_id"])
        x.update(text=x["message"] or "", row=dict(r) if r else None, row_name=r["name"] if r else None,
                 row_code=r["code"] if r else None, label=LABELS.get(x["result"]) or (x["result"] or "").title(),
                 level="ok" if x["result"] == "paid" and not x["message"] else
                       "warn" if x["result"] in ("paid", "removed") else "error")
        if up["status"] == "Discarded":
            if x["result"] in bn.ERRORS:
                x.update(label=bn.ERRORS[x["result"]], level="error")
            else:
                x.update(label="Not applied", level="grey")
    return stored, None


@bp.route("/<int:rid>/upload", methods=["POST"])
@require("operator")
def upload(rid):
    """Step 1: read the sheet the bank has paid and keep it for review. Nothing is marked paid yet."""
    con = get_db()
    reg = _reg(con, rid)
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose the bank advice Excel file the bank has confirmed.", "error")
        return redirect(url_for("bonus.register", rid=rid, tab="confirm"))
    data = f.read()
    try:
        sheet = bc.parse(data)
    except bc.BadSheet as e:
        flash(str(e), "error")
        return redirect(url_for("bonus.register", rid=rid, tab="confirm"))
    h = bc.file_hash(data)
    lines = sheet["lines"]
    cur = con.execute("INSERT INTO bonus_uploads(register_id, filename, sheet, sheet_date, file_hash, file_data, "
                      "lines_n, total, uploaded_by) VALUES (?,?,?,?,?,?,?,?,?)",
                      (rid, f.filename[:200], ", ".join(sheet["sheets"])[:200], sheet["date"], h, data, len(lines),
                       round(sum(x["amount"] or 0 for x in lines), 2), current_user()))
    uid = cur.lastrowid
    for x in lines:
        con.execute("INSERT INTO bonus_upload_lines(upload_id, sheet, line_no, amount, ifsc, account, name, sr, code, "
                    "result, message) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, x["sheet"], x["line_no"], x["amount"], x["ifsc"] or None, x["account"] or None,
                     x["name"] or None, x["sr"] or None, x["code"] or None, "bad" if x["bad"] else None, x["bad"]))
    audit(con, "bonus_upload", uid, "upload", dict(register=rid, file=f.filename, lines=len(lines)))
    con.commit()
    return redirect(url_for("bonus.upload_view", uid=uid))


@bp.route("/upload/<int:uid>")
def upload_view(uid):
    con = get_db()
    up = _upload(con, uid)
    reg = _reg(con, up["register_id"])
    lines, chk = _view_lines(con, reg, up)
    same = [dict(u) for u in con.execute(
        "SELECT id, uploaded_at, uploaded_by, status FROM bonus_uploads WHERE file_hash = ? AND id <> ? "
        "AND register_id = ? AND status = 'Applied' ORDER BY id", (up["file_hash"], uid, reg["id"]))]
    advices = [dict(a) for a in con.execute(
        "SELECT DISTINCT a.*, (SELECT COUNT(*) FROM bonus_advice_rows ar WHERE ar.advice_id = a.id AND ar.outcome IS NULL) "
        "waiting FROM bonus_advices a JOIN bonus_payments p ON p.advice_id = a.id WHERE p.upload_id = ?",
        (uid,))] if up["status"] == "Applied" else []
    show = request.args.get("show") or ""
    shown = [x for x in lines if not show or x["level"] == show]
    paid_on = up["paid_on"] or up["sheet_date"] or next(
        (a["pay_date"] for a in (chk["advices"] if chk else [])), None) or dt.date.today().isoformat()
    return render_template("bonus/upload.html", up=up, reg=reg, lines=lines, shown=shown, show=show, chk=chk,
                           same=same, advices=advices, fy=fy_label(reg["fy"]), paid_on=paid_on, errors=bn.ERRORS,
                           n={lv: sum(1 for x in lines if x["level"] == lv) for lv in ("ok", "warn", "error", "grey")})


@bp.route("/upload/<int:uid>/apply", methods=["POST"])
@require("operator")
def upload_apply(uid):
    """Step 2: after review, mark the clean lines paid. Lines with an error are left out and listed."""
    con = get_db()
    up = _upload(con, uid)
    reg = _reg(con, up["register_id"])
    if up["status"] != "Review":
        flash("This upload has already been dealt with.", "error")
        return redirect(url_for("bonus.upload_view", uid=uid))
    paid_on = iso(request.form.get("paid_on"))
    if not paid_on:
        flash("Enter the date the bank paid.", "error")
        return redirect(url_for("bonus.upload_view", uid=uid))
    chk = bn.check_upload(con, reg, _for_check(bn.upload_lines(con, uid)))
    if not chk["ready"]:
        flash("No line in this sheet can be marked paid: see the problems below.", "error")
        return redirect(url_for("bonus.upload_view", uid=uid))
    res = bn.apply_upload(con, reg, up, paid_on, current_user())
    audit(con, "bonus_upload", uid, "apply", dict(paid_on=paid_on, **res))
    con.commit()
    msg = f"{res['paid_n']} worker{'s' if res['paid_n'] != 1 else ''} marked paid, ₹{inr(xround(res['paid_amount']))}."
    if res["returned_n"]:
        msg += f" {res['returned_n']} in the bank advice but not in this sheet are back in the pending list."
    if res["held_n"]:
        msg += (f" {res['held_n']} in the bank advice with a problem in this sheet stay in the advice until a corrected "
                "sheet is uploaded.")
    flash(msg, "ok")
    if res["problems_n"]:
        flash(f"{res['problems_n']} lines were not marked paid. They are listed below; correct them and upload a sheet "
              "with just those workers.", "error")
    return redirect(url_for("bonus.upload_view", uid=uid))


@bp.route("/upload/<int:uid>/discard", methods=["POST"])
@require("operator")
def upload_discard(uid):
    con = get_db()
    up = _upload(con, uid)
    if up["status"] != "Review":
        flash("Only an upload still under review can be discarded.", "error")
        return redirect(url_for("bonus.upload_view", uid=uid))
    chk = bn.check_upload(con, _reg(con, up["register_id"]), _for_check(bn.upload_lines(con, uid)))
    for x in chk["lines"]:                     # keep what the review found, for the history
        con.execute("UPDATE bonus_upload_lines SET row_id = ?, result = ?, message = ? WHERE id = ?",
                    (x["row"]["id"] if x["row"] else None, x["result"], " ".join(x["notes"]) or None, x["id"]))
    con.execute("UPDATE bonus_uploads SET status = 'Discarded', problems_n = ?, warnings_n = ?, closed_at = datetime('now'), "
                "closed_by = ? WHERE id = ?", (len(chk["errors"]), len(chk["warnings"]), current_user(), uid))
    audit(con, "bonus_upload", uid, "discard", {})
    con.commit()
    flash("Upload discarded: nobody was marked paid.", "ok")
    return redirect(url_for("bonus.register", rid=up["register_id"], tab="confirm"))


@bp.route("/upload/<int:uid>/report.xlsx")
def upload_report(uid):
    con = get_db()
    up = _upload(con, uid)
    reg = _reg(con, up["register_id"])
    lines, _ = _view_lines(con, reg, up)
    data = bn.upload_report_xlsx(reg, up, lines)
    audit(con, "export", uid, "bonus_upload_report", {})
    con.commit()
    return send_file(io.BytesIO(data), as_attachment=True,
                     download_name=f"Bonus-confirmation-review-{uid}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/upload/<int:uid>/file")
def upload_file(uid):
    con = get_db()
    up = _upload(con, uid)
    if not up["file_data"]:
        abort(404)
    return send_file(io.BytesIO(up["file_data"]), as_attachment=True,
                     download_name=up["filename"] or f"bank-confirmation-{uid}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
