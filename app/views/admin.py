"""Settings, statutory rates, lists, users, backups, change log, workbook import."""
from __future__ import annotations

import json
import secrets
import tempfile
import threading
import time
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session,
                   url_for, g)
from werkzeug.security import generate_password_hash

from .. import security
from ..db import get_db, get_settings, set_setting, audit, backup, restore, diff
from ..importer import import_workbook as do_import
from ..util import month_start, iso, worker_code
from . import require, form_float, form_value

bp = Blueprint("admin", __name__, url_prefix="/admin")

SETTING_GROUPS = [
    ("Company", [("company_name", "Company name"), ("company_address", "Registered office address"),
                 ("gstin", "GSTIN"), ("pan", "PAN"), ("tan", "TAN"), ("state_code", "State code (GST)"),
                 ("state_of_work", "State of work (printed on registers)"), ("email", "Email"),
                 ("mobile", "Mobile numbers")]),
    ("Compliance", [("epf_code", "EPF establishment code"), ("esic_code", "ESIC code"),
                    ("licence_no", "Contractor licence no."), ("licence_valid_till", "Licence valid till"),
                    ("lin", "Labour Identification No. (LIN)"), ("signatory", "Authorised signatory"),
                    ("wage_period", "Wage period")]),
    ("Invoice and bank", [("invoice_prefix", "Invoice number prefix"), ("sac_code", "SAC code"),
                          ("bank_name", "Bank name"), ("bank_branch", "Branch"), ("bank_account", "Account number"),
                          ("bank_ifsc", "IFSC")]),
    ("Bonus", [("bonus_rate", "Bonus % for new registers (8.33 to 20)"),
               ("bonus_min_days", "Days worked in the year needed to be eligible"),
               ("bonus_advice_place", "Place printed on the bank advice (bonus and salary)"),
               ("bonus_advice_type", "TYPE column on the bank advice (bonus and salary)")]),
    ("Salary payments", [("salary_advice_scheme", "SCHEME column on the salary bank advice")]),
    ("Worker sign-in", [("portal_exit_days", "Days a worker who has left can still sign in (0 = not at all)")]),
    ("ID card", [("id_card_badge", "Badge text in the shield (blank = employee ID prefix)"),
                 ("id_card_tagline", "Tagline under the company name"),
                 ("id_card_label", "Label (e.g. CONTRACT EMPLOYEE)"),
                 ("id_card_return_to", "\"If found, return to\" address (blank = registered office)")]),
]

RATE_FIELDS = [
    ("Statutory", [("epf_rate", "EPF employee rate", "pct"), ("pf_cap", "PF wage cap for deduction (0 = no cap)", "money"),
                   ("eps_rate", "Employer EPS rate", "pct"), ("edli_rate", "EDLI rate", "pct"),
                   ("esi_ee_rate", "ESI employee rate", "pct"), ("esi_er_rate", "ESI employer rate", "pct"),
                   ("pf_ceiling", "PF wage ceiling (ECR EPF / EDLI wages)", "money"),
                   ("eps_ceiling", "EPS wage ceiling", "money"), ("esi_ceiling", "ESI wage ceiling", "money"),
                   ("default_gst", "Default GST rate", "pct")]),
    ("Wages and overtime", [("basis_days", "Wage basis days (monthly rate / days)", "num"),
                            ("ot_multiple", "OT rate multiple (x normal hourly rate)", "num"),
                            ("ot_divisor", "Paid OT hours = actual hours divided by", "num"),
                            ("ot_step", "Round paid OT hours up to (hours)", "num")]),
    ("Attendance credits", [("credit_p", "P (present)", "num"), ("credit_hl", "HL (paid holiday)", "num"),
                            ("credit_hf", "HF (half day)", "num"), ("credit_od", "OD (on duty)", "num"),
                            ("credit_pl", "PL (paid leave)", "num")]),
]


@bp.route("/settings", methods=["GET", "POST"])
@require("admin")
def settings():
    con = get_db()
    if request.method == "POST":
        old = get_settings(con)
        new = {k: (request.form.get(k) or "").strip() for _, fs in SETTING_GROUPS for k, _ in fs}
        for k, v in new.items():
            set_setting(con, k, v)
        audit(con, "settings", None, "update", diff(old, new))
        con.commit()
        flash("Settings saved.", "ok")
        return redirect(url_for("admin.settings"))
    return render_template("admin/settings.html", s=get_settings(con), groups=SETTING_GROUPS)


@bp.route("/rates", methods=["GET", "POST"])
@require("admin")
def rates():
    con = get_db()
    rows = [dict(r) for r in con.execute("SELECT * FROM statutory_rates ORDER BY effective_from DESC")]
    if request.method == "POST":
        eff = month_start(form_value("effective_from") or "")
        if not eff:
            flash("Choose the month the rates apply from.", "error")
            return redirect(url_for("admin.rates"))
        d = {"effective_from": eff}
        for _, fs in RATE_FIELDS:
            for k, _l, kind in fs:
                v = form_float(k)
                if v is None:
                    flash(f"Enter a value for every rate.", "error")
                    return redirect(url_for("admin.rates"))
                d[k] = v / 100 if kind == "pct" else v
        exists = con.execute("SELECT * FROM statutory_rates WHERE effective_from = ?", (eff,)).fetchone()
        if exists:
            con.execute(f"UPDATE statutory_rates SET {', '.join(f'{k} = ?' for k in d)} WHERE id = ?",
                        list(d.values()) + [exists["id"]])
            audit(con, "rates", eff, "update", diff(dict(exists), d))
        else:
            con.execute(f"INSERT INTO statutory_rates({','.join(d)}) VALUES ({','.join('?' * len(d))})", list(d.values()))
            audit(con, "rates", eff, "create", d)
        con.commit()
        flash(f"Rates saved, applying from {eff[:7]}. Locked months keep their figures.", "ok")
        return redirect(url_for("admin.rates"))
    return render_template("admin/rates.html", rows=rows, fields=RATE_FIELDS, current=rows[0] if rows else {})


@bp.route("/rates/<int:rid>/delete", methods=["POST"])
@require("admin")
def delete_rate(rid):
    con = get_db()
    if con.execute("SELECT COUNT(*) n FROM statutory_rates").fetchone()["n"] <= 1:
        flash("At least one set of rates is needed.", "error")
    else:
        r = con.execute("SELECT * FROM statutory_rates WHERE id = ?", (rid,)).fetchone()
        con.execute("DELETE FROM statutory_rates WHERE id = ?", (rid,))
        audit(con, "rates", r["effective_from"] if r else rid, "delete", dict(r) if r else None)
        con.commit()
        flash("Rate set removed.", "ok")
    return redirect(url_for("admin.rates"))


@bp.route("/lists", methods=["GET", "POST"])
@require("admin")
def lists():
    con = get_db()
    if request.method == "POST":
        kind = request.form.get("kind")
        name = (request.form.get("name") or "").strip()
        if kind in ("designation", "department") and name:
            if request.form.get("remove"):
                con.execute("DELETE FROM lookups WHERE kind = ? AND name = ?", (kind, name))
            else:
                con.execute("INSERT OR IGNORE INTO lookups(kind, name, sort) VALUES (?, ?, "
                            "(SELECT COALESCE(MAX(sort), 0) + 1 FROM lookups WHERE kind = ?))", (kind, name, kind))
            con.commit()
        return redirect(url_for("admin.lists"))
    data = {k: [r["name"] for r in con.execute("SELECT name FROM lookups WHERE kind = ? ORDER BY sort, name", (k,))]
            for k in ("designation", "department")}
    return render_template("admin/lists.html", data=data)


@bp.route("/users", methods=["GET", "POST"])
@require("admin")
def users():
    con = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            u = (request.form.get("username") or "").strip().lower()
            p = request.form.get("password") or ""
            role = request.form.get("role") or "operator"
            problem = security.password_problem(p, u)
            if len(u) < 3 or role not in ("admin", "operator", "viewer"):
                flash("Username needs 3 or more characters.", "error")
            elif problem:
                flash(problem, "error")
            elif con.execute("SELECT 1 FROM users WHERE username = ?", (u,)).fetchone():
                flash("That username is taken.", "error")
            else:
                cur = con.execute("INSERT INTO users(username, full_name, password_hash, role) VALUES (?,?,?,?)",
                                  (u, request.form.get("full_name") or u, generate_password_hash(p), role))
                audit(con, "user", cur.lastrowid, "create", {"username": u, "role": role})
                flash("User added.", "ok")
        else:
            uid = int(request.form.get("uid") or 0)
            row = con.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not row:
                abort(404)
            admins = con.execute("SELECT COUNT(*) n FROM users WHERE role = 'admin' AND active = 1").fetchone()["n"]
            if action == "role":
                role = request.form.get("role")
                if row["role"] == "admin" and role != "admin" and admins <= 1:
                    flash("There must be at least one administrator.", "error")
                elif role in ("admin", "operator", "viewer"):
                    con.execute("UPDATE users SET role = ? WHERE id = ?", (role, uid))
                    audit(con, "user", uid, "role", {"role": role})
            elif action == "password":
                p = request.form.get("password") or ""
                problem = security.password_problem(p, row["username"])
                if problem:
                    flash(problem, "error")
                else:
                    con.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(p), uid))
                    audit(con, "user", uid, "password")
                    flash("Password changed.", "ok")
            elif action == "toggle":
                if row["active"] and row["role"] == "admin" and admins <= 1:
                    flash("There must be at least one administrator.", "error")
                elif uid == g.user["id"]:
                    flash("You cannot deactivate yourself.", "error")
                else:
                    con.execute("UPDATE users SET active = 1 - active WHERE id = ?", (uid,))
                    audit(con, "user", uid, "deactivate" if row["active"] else "activate")
        con.commit()
        return redirect(url_for("admin.users"))
    return render_template("admin/users.html", users=con.execute("SELECT * FROM users ORDER BY username").fetchall())


@bp.route("/password", methods=["GET", "POST"])
def my_password():
    con = get_db()
    if request.method == "POST":
        from werkzeug.security import check_password_hash
        if not check_password_hash(g.user["password_hash"], request.form.get("current") or ""):
            flash("Current password is wrong.", "error")
        elif security.password_problem(request.form.get("password") or "", g.user["username"]):
            flash(security.password_problem(request.form.get("password") or "", g.user["username"]), "error")
        elif request.form.get("password") != request.form.get("password2"):
            flash("The two new passwords do not match.", "error")
        else:
            con.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                        (generate_password_hash(request.form["password"]), g.user["id"]))
            audit(con, "user", g.user["id"], "password")
            con.commit()
            flash("Password changed.", "ok")
            return redirect(url_for("core.home"))
    return render_template("admin/password.html")


def _backup_dir():
    return Path(current_app.config["BACKUP_DIR"])


def _valid_sqlite(path: Path) -> bool:
    import sqlite3
    try:
        with open(path, "rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False
        con = sqlite3.connect(path)
        ok = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        has = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'workers'").fetchone()
        con.close()
        return ok and bool(has)
    except Exception:
        return False


def _restore_from(con, path: Path):
    backup(current_app.config["DATABASE"], _backup_dir(), 1000)
    con.close()
    g.pop("db", None)
    restore(current_app.config["DATABASE"], path)


@bp.route("/backups", methods=["GET", "POST"])
@require("admin")
def backups():
    con = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        keep = int(get_settings(con).get("backup_keep") or 30)
        if action == "now":
            try:
                p = backup(current_app.config["DATABASE"], _backup_dir(), keep)
                audit(con, "backup", p.name, "create")
                con.commit()
                flash(f"Backup saved: {p.name}", "ok")
            except Exception as exc:
                flash(f"Backup failed: {exc}", "error")
        elif action == "keep":
            v = request.form.get("backup_keep") or "30"
            set_setting(con, "backup_keep", v if v.isdigit() and int(v) > 0 else "30")
            con.commit()
            flash("Saved.", "ok")
        elif action == "restore":
            path = _backup_dir() / Path(request.form.get("name") or "").name
            if not path.exists() or request.form.get("confirm") != "RESTORE":
                flash("Type RESTORE to confirm.", "error")
            else:
                audit(con, "backup", path.name, "restore")
                con.commit()
                _restore_from(con, path)
                flash(f"Restored from {path.name}. The data from before restoring was backed up first.", "warn")
        elif action == "upload":
            f = request.files.get("file")
            if not f or not f.filename or request.form.get("confirm") != "RESTORE":
                flash("Choose a backup file and type RESTORE to confirm.", "error")
            else:
                tmp = Path(current_app.config["TMP_DIR"]) / f"upload-{secrets.token_hex(6)}.db"
                f.save(tmp)
                try:
                    if not _valid_sqlite(tmp):
                        flash("That file is not a KJS HRMS backup.", "error")
                    else:
                        audit(con, "backup", f.filename, "restore_upload")
                        con.commit()
                        _restore_from(con, tmp)
                        flash(f"Restored from the uploaded file {f.filename}.", "warn")
                finally:
                    tmp.unlink(missing_ok=True)
        return redirect(url_for("admin.backups"))
    d = _backup_dir()
    files = sorted(d.glob("kjs-hrms_*.db"), reverse=True) if d.exists() else []
    return render_template("admin/backups.html", files=files,
                           keep=get_settings(con).get("backup_keep") or "30")


@bp.route("/backups/documents.zip")
@require("admin")
def documents_zip():
    import io
    import zipfile
    import datetime as dt
    docs = Path(current_app.config["DOCS_DIR"])
    con = get_db()
    codes = {str(r["id"]): worker_code(r) for r in con.execute("SELECT id, emp_id, code FROM workers")}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(docs.rglob("*")):
            if f.is_file():
                wid = f.parent.name
                z.write(f, f"{codes.get(wid, wid)}/{f.name}")
    audit(con, "backup", "documents.zip", "download")
    con.commit()
    buf.seek(0)
    return send_file(buf, as_attachment=True, mimetype="application/zip",
                     download_name=f"kjs-hrms-documents_{dt.date.today():%Y-%m-%d}.zip")


@bp.route("/backups/<name>")
@require("admin")
def download_backup(name):
    p = _backup_dir() / Path(name).name
    if not p.exists() or not p.name.startswith("kjs-hrms_"):
        abort(404)
    audit(get_db(), "backup", p.name, "download")
    get_db().commit()
    return send_file(p, as_attachment=True, download_name=p.name)


@bp.route("/log")
@require("admin")
def log():
    con = get_db()
    entity = request.args.get("entity") or ""
    sql = "SELECT * FROM audit_log"
    p = []
    if entity:
        sql += " WHERE entity = ?"
        p.append(entity)
    rows = [dict(r, details=json.loads(r["details"]) if r["details"] else None)
            for r in con.execute(sql + " ORDER BY id DESC LIMIT 500", p)]
    entities = [r["entity"] for r in con.execute("SELECT DISTINCT entity FROM audit_log ORDER BY entity")]
    return render_template("admin/log.html", rows=rows, entities=entities, entity=entity)


# ---------------------------------------------------------------- workbook import (background job)

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _run_import(job_id: str, db_path: str, xlsx: str, user: str) -> None:
    from ..db import connect
    job = _jobs[job_id]

    def progress(step, fraction):
        job.update(step=step, fraction=fraction)

    con = connect(db_path)
    try:
        if con.execute("SELECT 1 FROM workers").fetchone():
            raise RuntimeError("The database already has workers. Import is only for a new, empty database.")
        report = do_import(con, xlsx, progress=progress)
        con.execute("UPDATE audit_log SET username = ? WHERE id = (SELECT MAX(id) FROM audit_log)", (user,))
        con.commit()
        job.update(state="done", step="Finished", fraction=1.0, report=report)
    except Exception as exc:  # report any failure to the waiting page
        con.rollback()
        job.update(state="error", error=str(exc))
    finally:
        con.close()
        Path(xlsx).unlink(missing_ok=True)
        job["finished"] = time.time()


def _job_status(job: dict) -> dict:
    now = job.get("finished") or time.time()
    elapsed = now - job["started"]
    f = job.get("fraction", 0.0)
    eta = None
    if job["state"] == "running" and f >= 0.05 and elapsed >= 0.3:
        eta = max(1, round(elapsed / f * (1 - f)))
    return dict(state=job["state"], step=job.get("step", ""), fraction=round(f, 3), elapsed=round(elapsed, 1),
                eta=eta, error=job.get("error"),
                done_url=url_for("admin.import_done", job_id=job["id"]) if job["state"] == "done" else None)


@bp.route("/import-workbook", methods=["GET", "POST"])
@require("admin")
def import_workbook():
    con = get_db()
    has_data = bool(con.execute("SELECT 1 FROM workers").fetchone())
    wants_json = request.headers.get("X-Requested-With") == "fetch"
    if request.method == "POST":
        def fail(msg):
            if wants_json:
                return {"error": msg}, 400
            flash(msg, "error")
            return redirect(url_for("admin.import_workbook"))

        if has_data:
            return fail("The database already has workers. Import is only for a new, empty database.")
        with _jobs_lock:
            if any(j["state"] == "running" for j in _jobs.values()):
                return fail("An import is already running. Please wait for it to finish.")
        f = request.files.get("file")
        if not f or not f.filename.lower().endswith((".xlsx", ".xlsm")):
            return fail("Choose the KJS payroll workbook (.xlsx).")
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False, dir=current_app.config["TMP_DIR"]) as tmp:
            f.save(tmp.name)
        job_id = secrets.token_hex(8)
        with _jobs_lock:
            _jobs[job_id] = dict(id=job_id, state="running", step="Starting", fraction=0.0, started=time.time())
        threading.Thread(target=_run_import, daemon=True, name=f"import-{job_id}",
                         args=(job_id, current_app.config["DATABASE"], tmp.name, g.user["username"])).start()
        status_url = url_for("admin.import_status", job_id=job_id)
        if wants_json:
            return {"job": job_id, "status_url": status_url}
        return redirect(url_for("admin.import_workbook", job=job_id))
    running = request.args.get("job") if request.args.get("job") in _jobs else None
    return render_template("admin/import.html", has_data=has_data, running=running)


@bp.route("/import-workbook/status/<job_id>")
@require("admin")
def import_status(job_id):
    job = _jobs.get(job_id)
    if not job:
        return {"state": "unknown", "error": "This import is no longer tracked. Open Home to see whether the "
                                            "workers arrived."}, 404
    return _job_status(job)


@bp.route("/import-workbook/done/<job_id>")
@require("admin")
def import_done(job_id):
    job = _jobs.get(job_id)
    if not job or job["state"] != "done":
        return redirect(url_for("admin.import_workbook"))
    latest = get_db().execute("SELECT MAX(month) m FROM attendance").fetchone()["m"]
    if latest:
        session["month"] = latest
    flash(f"Workbook imported in {round(job['finished'] - job['started'], 1)} seconds.", "ok")
    return render_template("admin/import_done.html", report=job["report"])


# ---------------------------------------------------------------- worker sign-in (the /my app)

@bp.route("/worker-logins")
@require("admin")
def worker_logins():
    from . import selected
    from .. import portal as pt
    con = get_db()
    _, cid = selected()
    state = request.args.get("state", "all")
    q = (request.args.get("q") or "").strip()
    sql = ("SELECT w.*, c.name client_name, l.password_hash, l.activated_at, l.last_login, "
           "COALESCE(l.disabled, 0) disabled FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
           "LEFT JOIN worker_logins l ON l.worker_id = w.id WHERE (w.dol IS NULL OR w.dol = '' OR w.dol >= date('now', ?))")
    try:
        exit_days = max(0, int(get_settings(con).get("portal_exit_days") or 0))
    except ValueError:
        exit_days = 90
    p = [f"-{exit_days} days"]
    if cid:
        sql += " AND w.client_id = ?"
        p.append(cid)
    if q:
        sql += " AND (w.code LIKE ? OR w.emp_id LIKE ? OR w.name LIKE ? OR w.client_name_alias LIKE ?)"
        p += [f"%{q}%"] * 4
    rows = [dict(r) for r in con.execute(sql + " ORDER BY COALESCE(w.register_sr, 99999), w.name", p)]
    for r in rows:
        r["state"] = "off" if r["disabled"] else ("active" if r["password_hash"] else "new")
        r["no_aadhaar"] = not pt.aadhaar_last4(r)
    counts = {k: sum(1 for r in rows if r["state"] == k) for k in ("active", "new", "off")}
    if state in counts:
        rows = [r for r in rows if r["state"] == state]
    reqs = [dict(r) for r in con.execute(
        "SELECT r.*, w.name, w.client_name_alias, w.code, w.emp_id FROM worker_requests r "
        "JOIN workers w ON w.id = r.worker_id WHERE r.status = 'open' ORDER BY r.id")]
    return render_template("admin/worker_logins.html", rows=rows, counts=counts, state=state, q=q, reqs=reqs,
                           exit_days=exit_days,
                           portal_url=request.host_url.rstrip("/") + url_for("portal.login"))


@bp.route("/worker-logins/<int:wid>", methods=["POST"])
@require("admin")
def worker_login_action(wid):
    from .. import portal as pt
    con = get_db()
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w:
        abort(404)
    action = request.form.get("action")
    code = worker_code(w)
    if action == "reset":
        pt.reset(con, wid)
        flash(f"{code}: password reset. They sign in with their code ({code}) and confirm their Aadhaar again.", "ok")
    elif action in ("off", "on"):
        pt.set_disabled(con, wid, action == "off")
        flash(f"{code}: sign-in switched {action}.", "ok")
    else:
        abort(400)
    audit(con, "worker_login", wid, action, None)
    con.commit()
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("admin.worker_logins"))


@bp.route("/worker-requests/<int:rid>/done", methods=["POST"])
@require("admin")
def worker_request_done(rid):
    con = get_db()
    r = con.execute("SELECT * FROM worker_requests WHERE id = ?", (rid,)).fetchone()
    if not r:
        abort(404)
    con.execute("UPDATE worker_requests SET status = 'done', resolved_at = datetime('now','localtime'), "
                "resolved_by = ? WHERE id = ?", (g.user["username"], rid))
    audit(con, "worker_request", r["worker_id"], "done", {"topic": r["topic"]})
    con.commit()
    flash("Marked as done. The worker sees it as corrected.", "ok")
    return redirect(url_for("admin.worker_logins"))
