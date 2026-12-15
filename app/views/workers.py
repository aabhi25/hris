"""Workers: list, profile, add / edit, wage rates, leaving, documents."""
from __future__ import annotations

import datetime as dt
import io
import json
import re
import secrets
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session,
                   url_for)
from werkzeug.utils import secure_filename

from ..db import get_db, audit, diff, next_emp_id
from ..payroll import worker_history, worker_month_locked
from ..services import current_rate, advance_balance
from ..util import iso, month_start, parse_date, worker_code
from ..validation import worker_problems
from . import require, selected, form_value, form_float

bp = Blueprint("workers", __name__, url_prefix="/workers")

SECTIONS = [
    ("Personal", [
        ("name", "Full name (as on Aadhaar)", "text", True),
        ("father_name", "Father / husband name", "text", True), ("relation", "Relation", "relation", True),
        ("gender", "Gender", "gender", True), ("dob", "Date of birth", "date", True),
        ("marital_status", "Marital status", "marital", True), ("mobile", "Mobile", "text", True),
        ("email", "Email", "text", False), ("aadhaar", "Aadhaar", "text", True), ("pan", "PAN", "text", False),
        ("qualification", "Qualification", "text", False),
        ("blood_group", "Blood group", "blood", False),
        ("emergency_contact", "Emergency contact number", "text", False),
        ("permanent_address", "Permanent address", "textarea", False),
        ("local_address", "Local address", "textarea", False),
        ("identification_marks", "Identification marks", "text", False),
    ]),
    ("Employment", [
        ("client_id", "Company / client", "client", True),
        ("code", "Client's employee code (optional)", "text", False),
        ("department", "Department", "department", True),
        ("designation", "Designation", "designation", True), ("doj", "Date of joining", "date", True),
        ("register_sr", "Sr. no. in Form XVII", "int", False),
        ("client_name_alias", "Name on the client's attendance sheet (filled by imports)", "text", False),
        ("client_dept_name", "Department as printed by client", "department", False),
    ]),
    ("Statutory and bank", [
        ("pf_applicable", "PF applicable", "bool", False), ("uan", "UAN (12 digits)", "text", False),
        ("esi_applicable", "ESI applicable", "bool", False), ("esic_ip", "ESIC IP number (10 digits)", "text", False),
        ("bank_account", "Bank account number", "text", True), ("ifsc", "IFSC", "text", True),
    ]),
]
FIELDS = [f for _, fs in SECTIONS for f in fs]
BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")
DOC_TYPES = [("aadhaar_front", "Aadhaar (front)"), ("aadhaar_back", "Aadhaar (back)"), ("pan", "PAN card"),
             ("marksheet", "Marksheet"), ("photo", "Photo"), ("passbook", "Bank passbook"), ("other", "Other")]


def _lookups(con, kind):
    return [r["name"] for r in con.execute("SELECT name FROM lookups WHERE kind = ? ORDER BY sort, name", (kind,))]


def _status(w, month_end_iso=None):
    if w["dol"]:
        return "Left"
    return "Working"


def get_worker(con, wid):
    w = con.execute("SELECT w.*, c.name client_name, c.code client_code FROM workers w "
                    "LEFT JOIN clients c ON c.id = w.client_id WHERE w.id = ?", (wid,)).fetchone()
    if not w:
        abort(404)
    return dict(w)


def list_rows(con, month, status, client_filter, q):
    """The workers shown on the list for a tab (working / fix / exited / all), company and search."""
    sql = ("SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id WHERE 1=1")
    p = []
    if client_filter and client_filter != "all":
        sql += " AND w.client_id = ?"
        p.append(int(client_filter))
    if q:
        sql += (" AND (w.code LIKE ? OR w.emp_id LIKE ? OR w.name LIKE ? OR w.client_name_alias LIKE ? "
                "OR w.uan LIKE ? OR w.mobile LIKE ? OR w.department LIKE ?)")
        p += [f"%{q}%"] * 7
    if status in ("working", "fix"):
        sql += " AND (w.dol IS NULL OR w.dol = '')"
    elif status == "exited":
        sql += " AND w.dol IS NOT NULL AND w.dol <> ''"
    order = " ORDER BY w.dol DESC, w.name" if status == "exited" else " ORDER BY COALESCE(w.register_sr, 99999), w.name"
    rows, fix_count = [], 0
    for w in con.execute(sql + order, p):
        w = dict(w)
        probs = worker_problems(con, w)
        w["fix"] = probs["fix"]
        w["confirm"] = probs["confirm"]
        r = current_rate(con, w["id"], month)
        w["rate"] = (r["basic"] + r["vda"]) if r else None
        if probs["fix"] and not w["dol"]:
            fix_count += 1
        if status == "fix" and not probs["fix"]:
            continue
        rows.append(w)
    return rows, fix_count


@bp.route("/")
def index():
    con = get_db()
    month, cid = selected()
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status", "working")
    if status == "left":
        return redirect(url_for("workers.exited"))
    client_filter = request.args.get("client", str(cid) if cid else "all")
    rows, fix_count = list_rows(con, month, status, client_filter, q)
    from ..exits import missing_workers, exit_file_rows
    exits_count = len(missing_workers(con, cid)["rows"]) + sum(r["ok"] for r in exit_file_rows(con, cid))
    from ..exports import WORKER_HEADS
    return render_template("workers/index.html", rows=rows, q=q, status=status, client_filter=client_filter,
                           counts={"fix": fix_count}, exits_count=exits_count, heads=WORKER_HEADS)


@bp.route("/<int:wid>")
def profile(wid):
    con = get_db()
    w = get_worker(con, wid)
    probs = worker_problems(con, w)
    rates = con.execute("SELECT * FROM wage_rates WHERE worker_id = ? ORDER BY effective_from DESC", (wid,)).fetchall()
    history = worker_history(con, wid)
    ledger = con.execute("SELECT * FROM ledger WHERE worker_id = ? ORDER BY wage_month DESC, id DESC", (wid,)).fetchall()
    docs = con.execute("SELECT * FROM worker_documents WHERE worker_id = ? ORDER BY uploaded_at DESC", (wid,)).fetchall()
    log = con.execute("SELECT * FROM audit_log WHERE entity = 'worker' AND entity_id = ? ORDER BY id DESC LIMIT 100",
                      (str(wid),)).fetchall()
    log = [dict(r, details=json.loads(r["details"]) if r["details"] else None) for r in log]
    month, _ = selected()
    rate = current_rate(con, wid, month)
    latest = current_rate(con, wid)
    have_docs = {d["doc_type"] for d in docs}
    from ..epfo_members import status_for
    epfo = status_for(con, w.get("uan"))
    return render_template("workers/profile.html", w=w, probs=probs, rates=rates, history=history,
                           ledger=ledger, docs=docs, log=log, rate=rate, latest=latest,
                           balance=advance_balance(con, wid), doc_types=DOC_TYPES, have_docs=have_docs,
                           tab=request.args.get("tab", "overview"), today=dt.date.today().isoformat(), epfo=epfo,
                           photo_url=(url_for("workers.photo_thumb", wid=wid, v=photo[0])
                                      if (photo := photo_docs(con, [wid]).get(wid)) else None))


def _read_form(con):
    data = {}
    for key, _label, kind, _req in FIELDS:
        if kind == "bool":
            data[key] = 1 if request.form.get(key) else 0
        elif kind == "date":
            data[key] = iso(form_value(key))
        elif kind in ("int", "client"):
            v = form_value(key)
            data[key] = int(v) if v and v.isdigit() else None
        else:
            v = form_value(key)
            data[key] = v.upper() if key in ("ifsc", "pan") and v else v
    data["code"] = (data["code"] or "").replace(" ", "") or None
    for k in ("uan", "esic_ip", "bank_account", "aadhaar", "mobile"):
        if data.get(k):
            data[k] = data[k].replace(" ", "")
    return data


def _form_ctx(con, w, errors=None, is_new=False):
    return dict(w=w, sections=SECTIONS, errors=errors or {}, is_new=is_new,
                clients=con.execute("SELECT id, name FROM clients ORDER BY internal, sort, id").fetchall(),
                departments=_lookups(con, "department"), designations=_lookups(con, "designation"))


@bp.route("/new", methods=["GET", "POST"])
@require("operator")
def new():
    con = get_db()
    month, cid = selected()
    if request.method == "POST":
        data = _read_form(con)
        hard = _hard_errors(con, data)
        basic, vda = form_float("basic"), form_float("vda", 0)
        eff = form_value("rate_from")
        if basic is None or basic <= 0:
            hard["basic"] = "Basic wage is required"
        if not hard:
            data["emp_id"] = next_emp_id(con)
            cols = list(data)
            cur = con.execute(f"INSERT INTO workers({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              [data[c] for c in cols])
            wid = cur.lastrowid
            if data.get("register_sr") is None:
                con.execute("UPDATE workers SET register_sr = (SELECT COALESCE(MAX(register_sr),0)+1 FROM workers) "
                            "WHERE id = ?", (wid,))
            rate_from = month_start(parse_date(eff) or parse_date(data.get("doj")) or dt.date.today())
            con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda, remarks) VALUES (?,?,?,?,?)",
                        (wid, rate_from, basic, vda or 0, "Joining rate"))
            audit(con, "worker", wid, "create", {k: v for k, v in data.items() if v not in (None, "")})
            con.commit()
            probs = worker_problems(con, get_worker(con, wid))
            if probs["fix"]:
                flash(f"Worker added with employee ID {data['emp_id']}. Still to complete: {'; '.join(probs['fix'])}.", "warn")
            else:
                flash(f"Worker added with employee ID {data['emp_id']}.", "ok")
            return redirect(url_for("workers.profile", wid=wid))
        flash("Please correct the highlighted fields.", "error")
        ctx = _form_ctx(con, {**data, "basic": basic, "vda": vda, "rate_from": eff}, hard, True)
        return render_template("workers/form.html", **ctx)
    w = {"client_id": cid, "pf_applicable": 1, "esi_applicable": 1, "doj": dt.date.today().isoformat(),
         "rate_from": month, "relation": "F", "marital_status": "U", "emp_id": next_emp_id(con)}
    return render_template("workers/form.html", **_form_ctx(con, w, None, True))


def _hard_errors(con, data, wid=0):
    """Errors that stop saving. Everything else is saved and shown as 'to fix'."""
    e = {}
    if data.get("code") and con.execute("SELECT 1 FROM workers WHERE (code = ? OR emp_id = ?) AND id <> ?",
                                        (data["code"], data["code"], wid)).fetchone():
        e["code"] = "Another worker already has this code"
    if not data.get("name"):
        e["name"] = "Name is required"
    if not data.get("client_id"):
        e["client_id"] = "Choose the company"
    return e


@bp.route("/<int:wid>/edit", methods=["GET", "POST"])
@require("operator")
def edit(wid):
    con = get_db()
    w = get_worker(con, wid)
    if request.method == "POST":
        data = _read_form(con)
        hard = _hard_errors(con, data, wid)
        if not hard:
            changes = diff(w, data)
            if changes:
                sets = ", ".join(f"{k} = ?" for k in data)
                con.execute(f"UPDATE workers SET {sets}, updated_at = datetime('now','localtime') WHERE id = ?",
                            list(data.values()) + [wid])
                audit(con, "worker", wid, "update", changes)
                con.commit()
                flash("Changes saved.", "ok")
            else:
                flash("Nothing changed.", "info")
            return redirect(url_for("workers.profile", wid=wid))
        flash("Please correct the highlighted fields.", "error")
        return render_template("workers/form.html", **_form_ctx(con, {**w, **data}, hard))
    errors = worker_problems(con, w)["fields"]
    return render_template("workers/form.html", **_form_ctx(con, w, errors))


@bp.route("/<int:wid>/rate", methods=["POST"])
@require("operator")
def add_rate(wid):
    con = get_db()
    get_worker(con, wid)
    eff = parse_date(form_value("effective_from"))
    basic, vda = form_float("basic"), form_float("vda", 0)
    if not eff or basic is None or basic <= 0:
        flash("Enter the month it applies from and the new Basic.", "error")
        return redirect(url_for("workers.profile", wid=wid, tab="pay"))
    month = month_start(eff)
    if worker_month_locked(con, wid, month):
        flash(f"Note: the payroll for {month[:7]} is already locked, so it keeps the old rate.", "warn")
    con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda, remarks) VALUES (?,?,?,?,?) "
                "ON CONFLICT(worker_id, effective_from) DO UPDATE SET basic = excluded.basic, vda = excluded.vda, "
                "remarks = excluded.remarks", (wid, month, basic, vda or 0, form_value("remarks") or "Rate change"))
    audit(con, "worker", wid, "rate", {"from": month, "basic": basic, "vda": vda})
    con.commit()
    flash("Wage rate saved.", "ok")
    return redirect(url_for("workers.profile", wid=wid, tab="pay"))


@bp.route("/<int:wid>/rate/<int:rid>/delete", methods=["POST"])
@require("operator")
def delete_rate(wid, rid):
    con = get_db()
    r = con.execute("SELECT * FROM wage_rates WHERE id = ? AND worker_id = ?", (rid, wid)).fetchone()
    if r:
        if con.execute("SELECT COUNT(*) n FROM wage_rates WHERE worker_id = ?", (wid,)).fetchone()["n"] <= 1:
            flash("A worker must keep at least one wage rate.", "error")
        else:
            con.execute("DELETE FROM wage_rates WHERE id = ?", (rid,))
            audit(con, "worker", wid, "rate_delete", dict(r))
            con.commit()
            flash("Wage rate removed.", "ok")
    return redirect(url_for("workers.profile", wid=wid, tab="pay"))


@bp.route("/<int:wid>/leave", methods=["POST"])
@require("operator")
def leave(wid):
    con = get_db()
    get_worker(con, wid)
    if request.form.get("undo"):
        con.execute("UPDATE workers SET dol = NULL, leaving_reason = NULL, exit_reason_code = NULL, "
                    "epf_exit_uploaded_on = NULL WHERE id = ?", (wid,))
        audit(con, "worker", wid, "rejoin")
        flash("Leaving date cleared: the worker is working again.", "ok")
        con.commit()
        nxt = request.form.get("next") or ""
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(nxt)
    else:
        dol = iso(form_value("dol"))
        if not dol:
            flash("Enter the date of leaving.", "error")
            return redirect(url_for("workers.profile", wid=wid))
        from ..exits import mark_exit as do_mark
        do_mark(con, wid, dol, form_value("code") or "C", form_value("reason"))
        flash("Marked as left. The service certificate is ready under Documents.", "ok")
    con.commit()
    return redirect(url_for("workers.profile", wid=wid))


@bp.route("/<int:wid>/documents", methods=["POST"])
@require("operator")
def upload_doc(wid):
    con = get_db()
    get_worker(con, wid)
    f = request.files.get("file")
    doc_type = request.form.get("doc_type") or "other"
    if not f or not f.filename:
        flash("Choose a file to upload.", "error")
        return redirect(url_for("workers.profile", wid=wid, tab="documents"))
    ext = Path(secure_filename(f.filename)).suffix.lower()
    if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".doc", ".docx"):
        flash("Upload a PDF or an image file.", "error")
        return redirect(url_for("workers.profile", wid=wid, tab="documents"))
    folder = Path(current_app.config["DOCS_DIR"]) / str(wid)
    folder.mkdir(parents=True, exist_ok=True)
    stored = f"{doc_type}_{secrets.token_hex(4)}{ext}"
    f.save(folder / stored)
    con.execute("INSERT INTO worker_documents(worker_id, doc_type, filename, original_name) VALUES (?,?,?,?)",
                (wid, doc_type, stored, f.filename))
    audit(con, "worker", wid, "document", {"type": doc_type, "file": f.filename})
    con.commit()
    flash("Document uploaded.", "ok")
    return redirect(url_for("workers.profile", wid=wid, tab="documents"))


@bp.route("/<int:wid>/documents/<int:did>")
def get_doc(wid, did):
    con = get_db()
    d = con.execute("SELECT * FROM worker_documents WHERE id = ? AND worker_id = ?", (did, wid)).fetchone()
    if not d or not d["filename"]:
        abort(404)
    path = Path(current_app.config["DOCS_DIR"]) / str(wid) / d["filename"]
    if not path.exists():
        abort(404)
    return send_file(path, download_name=d["original_name"] or d["filename"])


@bp.route("/<int:wid>/documents/<int:did>/delete", methods=["POST"])
@require("operator")
def delete_doc(wid, did):
    con = get_db()
    d = con.execute("SELECT * FROM worker_documents WHERE id = ? AND worker_id = ?", (did, wid)).fetchone()
    if d:
        if d["filename"]:
            (Path(current_app.config["DOCS_DIR"]) / str(wid) / d["filename"]).unlink(missing_ok=True)
        con.execute("DELETE FROM worker_documents WHERE id = ?", (did,))
        audit(con, "worker", wid, "document_delete", {"type": d["doc_type"], "file": d["original_name"]})
        con.commit()
        flash("Document removed.", "ok")
    return redirect(url_for("workers.profile", wid=wid, tab="documents"))


# ---------------------------------------------------------------- exits

@bp.route("/exits")
def exits():
    from ..exits import missing_workers, exit_file_rows, EXIT_REASONS, REASON_SHORT
    con = get_db()
    _, cid = selected()
    m = missing_workers(con, cid)
    f = exit_file_rows(con, cid)
    counts = {"fix": sum(1 for w in con.execute("SELECT * FROM workers WHERE dol IS NULL OR dol = ''")
                         if worker_problems(con, dict(w))["fix"])}
    return render_template("workers/exits.html", m=m, f=f, reasons=EXIT_REASONS, short=REASON_SHORT,
                           in_file=sum(r["ok"] for r in f),
                           counts=counts, status="exits", client_filter=str(cid) if cid else "all", q="")


@bp.route("/exits/mark", methods=["POST"])
@require("operator")
def mark_exit():
    from ..exits import mark_exit as do_mark
    con = get_db()
    wid = request.form.get("wid", type=int)
    dol = iso(form_value("dol"))
    if not wid or not dol:
        flash("Enter the last working day.", "error")
        return redirect(url_for("workers.exits"))
    w = con.execute("SELECT name FROM workers WHERE id = ?", (wid,)).fetchone()
    if do_mark(con, wid, dol, form_value("code") or "C"):
        con.commit()
        flash(f"{w['name']} marked as left on {dt.date.fromisoformat(dol):%d-%m-%Y}. "
              f"They are now in the EPFO exit file below.", "ok")
    return redirect(url_for("workers.exits"))


@bp.route("/exits/epfo.txt")
def exit_file():
    from ..exits import exit_file_rows, exit_text
    con = get_db()
    _, cid = selected()
    rows = exit_file_rows(con, cid)
    audit(con, "epfo", "exit_file", "export", {"rows": sum(r["ok"] for r in rows), "client": cid})
    con.commit()
    return send_file(io.BytesIO(exit_text(rows)), mimetype="text/plain", as_attachment=True,
                     download_name=f"EPFO-exit-bulk_{dt.date.today():%Y-%m-%d}.txt")


@bp.route("/exits/epfo.xlsx")
def exit_excel():
    from ..exits import exit_file_rows, exit_xlsx
    con = get_db()
    _, cid = selected()
    return send_file(io.BytesIO(exit_xlsx(exit_file_rows(con, cid))), as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     download_name=f"EPFO-exit-bulk_{dt.date.today():%Y-%m-%d}.xlsx")


@bp.route("/exits/uploaded", methods=["POST"])
@require("operator")
def exits_uploaded():
    con = get_db()
    today = dt.date.today().isoformat()
    ids = [int(x) for x in request.form.getlist("wid") if x.isdigit()]
    for wid in ids:
        con.execute("UPDATE workers SET epf_exit_uploaded_on = ? WHERE id = ?", (today, wid))
        audit(con, "worker", wid, "epf_exit_uploaded", {"on": today})
    con.commit()
    flash(f"{len(ids)} exit(s) recorded as uploaded to EPFO.", "ok")
    return redirect(url_for("workers.exits"))


@bp.route("/exited")
def exited():
    from ..exits import REASON_LABEL, REASON_SHORT, missing_workers, exit_file_rows
    con = get_db()
    _, cid = selected()
    q = (request.args.get("q") or "").strip()
    sql = ("SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
           "WHERE w.dol IS NOT NULL AND w.dol <> ''")
    p = []
    if cid:
        sql += " AND w.client_id = ?"
        p.append(cid)
    if q:
        sql += " AND (w.code LIKE ? OR w.emp_id LIKE ? OR w.name LIKE ? OR w.client_name_alias LIKE ? OR w.uan LIKE ?)"
        p += [f"%{q}%"] * 5
    rows = [dict(r) for r in con.execute(sql + " ORDER BY w.dol DESC, w.name", p)]
    exits_count = len(missing_workers(con, cid)["rows"]) + sum(r["ok"] for r in exit_file_rows(con, cid))
    from ..exports import WORKER_HEADS
    heads = [(k, l, kind, w, d or k in ("dol",)) for k, l, kind, w, d in WORKER_HEADS]
    return render_template("workers/exited.html", rows=rows, q=q, status="exited", exits_count=exits_count,
                           reasons=REASON_LABEL, short=REASON_SHORT, heads=heads)


# ---------------------------------------------------------------- downloads

@bp.route("/export.<fmt>")
def export(fmt):
    from ..exports import workers_table
    from ..output import table_xlsx, table_pdf
    from ..db import get_settings
    if fmt not in ("xlsx", "pdf"):
        abort(404)
    con = get_db()
    month, cid = selected()
    status = request.args.get("status", "working")
    client_filter = request.args.get("client", str(cid) if cid else "all")
    q = (request.args.get("q") or "").strip()
    rows, _ = list_rows(con, month, status, client_filter, q)
    company = "All companies"
    if client_filter and client_filter != "all":
        c = con.execute("SELECT name FROM clients WHERE id = ?", (int(client_filter),)).fetchone()
        company = c["name"] if c else company
    label = {"working": "Working", "fix": "Needs fixing", "exited": "Exited", "all": "All workers"}.get(status, status)
    header = [("Company", company), ("List", label + (f' (search "{q}")' if q else "")),
              ("Workers", str(len(rows))), ("Downloaded", dt.date.today().strftime("%d-%m-%Y"))]
    t = workers_table(rows, request.args.getlist("h"), header)
    t.title = f"Workers: {label}"
    name = f"Workers_{label.replace(' ', '-')}_{company.replace(' ', '-')}_{dt.date.today():%Y-%m-%d}.{fmt}"
    audit(con, "export", "workers", fmt, {"rows": len(rows), "status": status, "heads": [c.key for c in t.columns]})
    con.commit()
    if fmt == "xlsx":
        return send_file(io.BytesIO(table_xlsx(t)), as_attachment=True, download_name=name,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return send_file(io.BytesIO(table_pdf(t, get_settings(con).get("company_name", ""))), download_name=name,
                     mimetype="application/pdf")


# ---------------------------------------------------------------- ID cards

def photo_docs(con, ids) -> dict:
    """{worker_id: (document id, file path)} of each worker's latest photo that can go on a card."""
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        marks = ",".join("?" * len(part))
        for d in con.execute(f"SELECT id, worker_id, filename FROM worker_documents WHERE doc_type = 'photo' "
                             f"AND worker_id IN ({marks}) ORDER BY uploaded_at DESC, id DESC", part):
            if d["worker_id"] in out or not d["filename"]:
                continue
            p = Path(current_app.config["DOCS_DIR"]) / str(d["worker_id"]) / d["filename"]
            if p.suffix.lower() in PHOTO_EXTS and p.exists():
                out[d["worker_id"]] = (d["id"], str(p))
    return out


def _card(con, w) -> dict:
    from ..util import worker_name
    photo = photo_docs(con, [w["id"]]).get(w["id"], (None, None))[1]
    cl = con.execute("SELECT name, location, report_company_name FROM clients WHERE id = ?",
                     (w.get("client_id"),)).fetchone() if w.get("client_id") else None
    return dict(name=worker_name(w), code=worker_code(w), designation=w.get("designation"),
                department=w.get("department"), doj=w.get("doj"),
                client=(cl["report_company_name"] or cl["name"]) if cl else w.get("client_name"),
                site=cl["location"] if cl else None,
                blood_group=w.get("blood_group"), emergency=w.get("emergency_contact"), mobile=w.get("mobile"),
                uan=w.get("uan"), esic_ip=w.get("esic_ip"), photo=photo,
                issued=dt.date.today().strftime("%d-%m-%Y"))


def _send_cards(con, workers, name):
    from ..db import get_settings
    from ..output import id_cards_pdf
    data = id_cards_pdf([_card(con, w) for w in workers], get_settings(con))
    audit(con, "export", "id_cards", "pdf", {"cards": len(workers)})
    con.commit()
    return send_file(io.BytesIO(data), mimetype="application/pdf", download_name=name)


def _id_card_rows(con):
    """Working workers for the ID card page: company, joining month (YYYY-MM) and search from the query string."""
    month, cid = selected()
    client_filter = request.args.get("client", str(cid) if cid else "all")
    if client_filter != "all" and not client_filter.isdigit():
        client_filter = "all"
    joined = (request.args.get("joined") or "").strip()[:7]
    if not re.fullmatch(r"\d{4}-\d{2}", joined):
        joined = ""
    q = (request.args.get("q") or "").strip()
    rows, _ = list_rows(con, month, "working", client_filter, q)
    if joined:
        rows = [w for w in rows if (w.get("doj") or "")[:7] == joined]
    return rows, client_filter, joined, q


@bp.route("/id-cards")
def id_cards_page():
    """Pick whose ID cards to print: everyone, workers who joined in a month, or ticked workers."""
    con = get_db()
    rows, client_filter, joined, q = _id_card_rows(con)
    photos = {wid: did for wid, (did, _) in photo_docs(con, [w["id"] for w in rows]).items()}
    month, _ = selected()
    return render_template("workers/id_cards.html", rows=rows, client_filter=client_filter, joined=joined, q=q,
                           photos=photos, this_month=month[:7], blood_groups=BLOOD_GROUPS)


@bp.route("/<int:wid>/photo.jpg")
def photo_thumb(wid):
    """Small copy of the worker's latest photo, for lists."""
    return thumb_response(get_db(), wid)


def thumb_response(con, wid):
    found = photo_docs(con, [wid]).get(wid)
    if not found:
        abort(404)
    from PIL import Image, ImageOps
    try:
        im = ImageOps.exif_transpose(Image.open(found[1])).convert("RGB")
    except Exception:
        abort(404)
    im.thumbnail((160, 200))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    buf.seek(0)
    resp = send_file(buf, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


def _json_or_back(ok: bool, message: str, **data):
    if request.headers.get("X-Requested-With") == "fetch":
        from flask import jsonify
        return jsonify(ok=ok, error=None if ok else message, **data), (200 if ok else 400)
    flash(message, "ok" if ok else "error")
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("workers.id_cards_page"))


@bp.route("/<int:wid>/photo", methods=["POST"])
@require("operator")
def upload_photo(wid):
    """Upload a passport photo: saved with the worker's documents and used on the ID card."""
    con = get_db()
    get_worker(con, wid)
    f = request.files.get("file")
    if not f or not f.filename:
        return _json_or_back(False, "Choose a photo to upload.")
    ext = Path(secure_filename(f.filename)).suffix.lower()
    if ext not in PHOTO_EXTS:
        return _json_or_back(False, "Upload the photo as JPG, PNG or WEBP.")
    data = f.read()
    try:
        from PIL import Image
        Image.open(io.BytesIO(data)).verify()
    except Exception:
        return _json_or_back(False, "That file is not a readable picture.")
    folder = Path(current_app.config["DOCS_DIR"]) / str(wid)
    folder.mkdir(parents=True, exist_ok=True)
    stored = f"photo_{secrets.token_hex(4)}{'.jpg' if ext == '.jpeg' else ext}"
    (folder / stored).write_bytes(data)
    cur = con.execute("INSERT INTO worker_documents(worker_id, doc_type, filename, original_name) VALUES (?,?,?,?)",
                      (wid, "photo", stored, f.filename))
    audit(con, "worker", wid, "document", {"type": "photo", "file": f.filename, "source": "ID cards"})
    con.commit()
    return _json_or_back(True, "Photo saved.", thumb=url_for("workers.photo_thumb", wid=wid, v=cur.lastrowid))


def clean_emergency(v: str):
    """(value, error): phone number(s) only, at least 10 digits; blank is allowed."""
    v = " ".join((v or "").split())[:60]
    if not v:
        return None, None
    if not re.fullmatch(r"[0-9+\-/, ()]+", v):
        return v, "Enter the phone number only (digits, spaces, + or -)."
    if len(re.sub(r"\D", "", v)) < 10:
        return v, "The phone number needs at least 10 digits."
    return v, None


@bp.route("/<int:wid>/card-details", methods=["POST"])
@require("operator")
def card_details(wid):
    """Save the blood group and / or emergency contact number typed on the ID cards page."""
    con = get_db()
    w = get_worker(con, wid)
    changes = {}
    if "blood_group" in request.form:
        bg = (request.form.get("blood_group") or "").strip().upper() or None
        if bg and bg not in BLOOD_GROUPS:
            return _json_or_back(False, "Choose a blood group from the list.")
        changes["blood_group"] = bg
    if "emergency_contact" in request.form:
        ec, err = clean_emergency(request.form.get("emergency_contact"))
        if err:
            return _json_or_back(False, err)
        changes["emergency_contact"] = ec
    changes = {k: v for k, v in changes.items() if (w.get(k) or None) != v}
    if changes:
        con.execute(f"UPDATE workers SET {', '.join(k + ' = ?' for k in changes)}, "
                    f"updated_at = datetime('now','localtime') WHERE id = ?", [*changes.values(), wid])
        audit(con, "worker", wid, "update", {k: [w.get(k), v] for k, v in changes.items()} | {"source": "ID cards"})
        con.commit()
    fresh = get_worker(con, wid)
    return _json_or_back(True, "Saved.", blood_group=fresh.get("blood_group") or "",
                         emergency_contact=fresh.get("emergency_contact") or "")


@bp.route("/id-cards.pdf")
def id_cards():
    """ID cards for the ticked workers (wid=...), else for everyone matching the filters."""
    con = get_db()
    picked = {int(v) for v in request.args.getlist("wid") if v.isdigit()}
    if picked:
        marks = ",".join("?" * len(picked))
        rows = [dict(r) for r in con.execute(
            f"SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
            f"WHERE w.id IN ({marks}) ORDER BY COALESCE(w.register_sr, 99999), w.name", sorted(picked))]
    elif request.args.get("picked"):
        rows = []                      # the form was sent with nothing ticked
    else:
        rows, _, _, _ = _id_card_rows(con)
    if len(rows) == 1:
        return _send_cards(con, rows, f"ID-card-{worker_code(rows[0])}.pdf")
    return _send_cards(con, rows, f"ID-cards_{dt.date.today():%Y-%m-%d}.pdf")


@bp.route("/<int:wid>/id-card.pdf")
def id_card(wid):
    con = get_db()
    w = get_worker(con, wid)
    from ..util import worker_code
    return _send_cards(con, [w], f"ID-card-{worker_code(w)}.pdf")


# ---------------------------------------------------------------- the worker's own app, as they see it

@bp.route("/<int:wid>/view-as", methods=["POST"])
@require("admin")
def view_as(wid):
    """Open this worker's self-service app (read-only) from the admin account."""
    con = get_db()
    get_worker(con, wid)
    session["view_as"] = wid
    audit(con, "worker", wid, "view_as", None)
    con.commit()
    return redirect(url_for("portal.home"))
