"""Login, first-run setup, the top-bar selection, Home and search."""
from __future__ import annotations

import datetime as dt
import hmac
import secrets
from pathlib import Path

from flask import (Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from .. import security
from ..db import get_db, get_settings, audit
from ..payroll import month_rows, totals, run_checks, blocking_count, lock_info, bill_for
from ..validation import worker_problems
from ..util import month_label
from . import selected, month_choices, can

bp = Blueprint("core", __name__)

OPEN_ENDPOINTS = {"core.login", "core.setup", "static"}


@bp.before_app_request
def load_user():
    g.user = None
    if request.endpoint == "static":
        return None
    security.check_csrf()
    resp = security.check_idle()
    if resp is not None:
        return resp
    con = get_db()
    uid = session.get("uid")
    if uid:
        u = con.execute("SELECT * FROM users WHERE id = ? AND active = 1", (uid,)).fetchone()
        g.user = dict(u) if u else None
    if g.user is None and session.get("view_as"):
        session.pop("view_as", None)
    if request.endpoint in OPEN_ENDPOINTS or (request.endpoint or "").startswith("portal."):
        return None                     # the worker app checks its own sign-in
    if not con.execute("SELECT 1 FROM users").fetchone():
        return redirect(url_for("core.setup"))
    if g.user is None:
        return redirect(url_for("core.login", next=request.full_path if request.method == "GET" else None))
    return None


@bp.app_context_processor
def inject():
    if not g.get("user"):
        return {"can": can}
    con = get_db()
    month, cid = selected()
    return dict(
        can=can,
        sel_month=month,
        sel_client_id=cid,
        all_clients=[dict(r) for r in con.execute("SELECT id, code, name, active, internal FROM clients "
                                                  "ORDER BY internal, sort, id")],
        month_options=month_choices(),
        latest_month=con.execute("SELECT MAX(month) m FROM attendance").fetchone()["m"],
        company=get_settings(con).get("company_name") or "KJS HRMS",
        open_requests=con.execute("SELECT COUNT(*) n FROM worker_requests WHERE status = 'open'").fetchone()["n"]
        if can("admin") else 0,
    )


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    con = get_db()
    if con.execute("SELECT 1 FROM users").fetchone():
        return redirect(url_for("core.login"))
    code_file = Path(current_app.config["DATA_DIR"]) / "setup-code.txt"
    if not code_file.exists():
        code_file.write_text(secrets.token_hex(4).upper() + "\n")
    expected = code_file.read_text().strip()
    if request.method == "POST":
        u = (request.form.get("username") or "").strip().lower()
        p = request.form.get("password") or ""
        problem = security.password_problem(p, u)
        if not hmac.compare_digest((request.form.get("setup_code") or "").strip().upper(), expected):
            flash("The setup code is wrong. It is shown at the end of the server setup, "
                  "or in the file setup-code.txt in the data folder.", "error")
        elif len(u) < 3:
            flash("Username needs 3 or more characters.", "error")
        elif problem:
            flash(problem, "error")
        elif p != request.form.get("password2"):
            flash("The two passwords do not match.", "error")
        else:
            cur = con.execute("INSERT INTO users(username, full_name, password_hash, role) VALUES (?,?,?, 'admin')",
                              (u, request.form.get("full_name") or u, generate_password_hash(p)))
            con.commit()
            code_file.unlink(missing_ok=True)
            session.clear()
            session["uid"] = cur.lastrowid
            flash("Welcome! Your administrator account is ready.", "ok")
            if not con.execute("SELECT 1 FROM workers").fetchone():
                return redirect(url_for("admin.import_workbook"))
            return redirect(url_for("core.home"))
    return render_template("setup.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    con = get_db()
    if not con.execute("SELECT 1 FROM users").fetchone():
        return redirect(url_for("core.setup"))
    if request.method == "POST":
        u = (request.form.get("username") or "").strip().lower()
        ip = request.remote_addr or "?"
        wait = security.login_blocked(u, ip)
        if wait:
            flash(f"Too many wrong attempts. Try again in {wait} minute(s).", "error")
            return render_template("login.html"), 429
        row = con.execute("SELECT * FROM users WHERE username = ? AND active = 1", (u,)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password") or ""):
            security.login_succeeded(u)
            session.clear()
            session["uid"] = row["id"]
            session.permanent = True
            g.user = dict(row)
            audit(con, "user", row["id"], "login", {"ip": ip})
            con.commit()
            nxt = request.args.get("next") or ""
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("core.home"))
        security.login_failed(u, ip)
        audit(con, "user", row["id"] if row else None, "login_failed", {"username": u, "ip": ip})
        con.commit()
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("core.login"))


@bp.route("/select", methods=["POST"])
def select():
    m = request.form.get("month")
    if m and len(m) >= 7:
        session["month"] = m[:7] + "-01"
    c = request.form.get("client")
    if c:
        session["client_id"] = "all" if c == "all" else int(c)
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("core.home"))


@bp.route("/")
def home():
    con = get_db()
    month, cid = selected()
    rows = month_rows(con, month, cid)
    t = totals(rows)
    checks = run_checks(con, month, cid)
    errors = blocking_count(checks)

    client = dict(con.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone()) if cid else None
    own = bool(client and client["internal"])
    bill = bill_for(con, client, month, rows) if client and not own else None
    invoice = con.execute("SELECT * FROM invoices WHERE client_id = ? AND month = ?", (cid, month)).fetchone() if cid else None
    locked = lock_info(con, month, cid) if cid else None

    wsql = "SELECT * FROM workers WHERE (dol IS NULL OR dol = '' OR dol >= ?)"
    wp = [month]
    if cid:
        wsql += " AND client_id = ?"
        wp.append(cid)
    to_fix = 0
    for w in con.execute(wsql, wp):
        if worker_problems(con, dict(w))["fix"]:
            to_fix += 1

    ot_count = sum(1 for p in rows if p.ot_actual)
    led = con.execute("SELECT COUNT(*) n FROM ledger l JOIN workers w ON w.id = l.worker_id WHERE l.wage_month = ?"
                      + (" AND w.client_id = ?" if cid else ""), [month] + ([cid] if cid else [])).fetchone()["n"]
    rate_changes = con.execute("SELECT COUNT(*) n FROM wage_rates r JOIN workers w ON w.id = r.worker_id "
                               "WHERE r.effective_from = ?" + (" AND w.client_id = ?" if cid else ""),
                               [month] + ([cid] if cid else [])).fetchone()["n"]

    from .. import salary_pay
    pay_s = salary_pay.summary(salary_pay.rows(con, month, cid))
    s = get_settings(con)
    bdir = Path(current_app.config["BACKUP_DIR"])
    backups = sorted(bdir.glob("kjs-hrms_*.db")) if bdir.exists() else []
    last_backup = dt.datetime.fromtimestamp(backups[-1].stat().st_mtime) if backups else None

    steps = [
        dict(n=1, title="Worker details complete", url=url_for("workers.index", status="fix"),
             ok=to_fix == 0, text="All complete" if to_fix == 0 else f"{to_fix} worker(s) need fixing"),
        dict(n=2, title="Wage changes for this month", url=url_for("workers.index"), ok=None,
             text=f"{rate_changes} change(s) effective {month_label(month)}"),
        dict(n=3, title="Import attendance", url=url_for("attendance.import_page", kind="attendance"),
             ok=bool(rows), text=f"{len(rows)} worker(s) read" if rows else "Nothing imported yet"),
        dict(n=4, title="Import overtime", url=url_for("attendance.import_page", kind="overtime"), ok=None,
             text=f"{ot_count} worker(s) with OT" if ot_count else "No OT (fine if there was none)"),
        dict(n=5, title="Advances and deductions", url=url_for("ledger.index"), ok=None,
             text=f"{led} entr{'y' if led == 1 else 'ies'}"),
        dict(n=6, title="Review payroll and checks", url=url_for("payrun.index"),
             ok=errors == 0 and bool(rows), text="No blocking problems" if errors == 0 else f"{errors} problem(s) to fix"),
        dict(n=7, title="Lock the month", url=url_for("payrun.index"),
             ok=bool(locked) if cid else None,
             text=(f"Locked {locked['locked_at'][:16]}" if locked else "Not locked yet") if cid else "Pick one company"),
        dict(n=8, title="Print and export", url=url_for("reports.index"), ok=None,
             text="Wage slips, Form XVII, bank advice, ECR, ESIC"),
        dict(n=9, title="Pay salaries", url=url_for("salary.index"),
             ok=(pay_s["pending_n"] == 0 and pay_s["in_advice_n"] == 0) if pay_s["owed_n"] else None,
             text=(f"{pay_s['paid_n']} of {pay_s['owed_n']} paid" + (f", {pay_s['in_advice_n']} at the bank"
                   if pay_s["in_advice_n"] else "")) if pay_s["owed_n"] else "No net pay yet"),
        dict(n=10, title="Raise the invoice", url=url_for("billing.index"),
             ok=bool(invoice and invoice["invoice_no"]) if cid else None,
             text=(f"Invoice {invoice['invoice_no']}" if invoice and invoice["invoice_no"] else "Not raised yet")
             if cid else "Pick one company"),
        dict(n=11, title="Backup", url=url_for("admin.backups"), ok=bool(last_backup and
             (dt.datetime.now() - last_backup).days < 2),
             text=f"Last backup {last_backup:%d-%m-%Y %H:%M}" if last_backup else "No backup yet"),
    ]
    if own:                                  # KJS own staff are never billed: no invoice step
        steps = [s for s in steps if s["n"] != 10]
        steps[-1]["n"] = 10
    attention = [c for c in checks if c["count"] and c["level"] in ("error", "warning")]
    return render_template("home.html", t=t, bill=bill, steps=steps, attention=attention, locked=locked,
                           client=client, errors=errors)


@bp.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    con = get_db()
    results = []
    if q:
        like = f"%{q}%"
        results = con.execute(
            "SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id "
            "WHERE w.code LIKE ? OR w.emp_id LIKE ? OR w.name LIKE ? OR w.uan LIKE ? OR w.mobile LIKE ? "
            "OR w.aadhaar LIKE ? OR w.esic_ip LIKE ? OR w.client_name_alias LIKE ? ORDER BY w.name LIMIT 50",
            (like,) * 8).fetchall()
        if len(results) == 1:
            return redirect(url_for("workers.profile", wid=results[0]["id"]))
    return render_template("search.html", q=q, results=results)


@bp.app_errorhandler(400)
def bad_request(e):
    return render_template("error.html", title="Please try again",
                           message=getattr(e, "description", "") or "The request could not be read."), 400


@bp.app_errorhandler(403)
def forbidden(_e):
    return render_template("error.html", title="Not allowed",
                           message="Your account does not have permission for this. Ask an administrator."), 403


@bp.app_errorhandler(404)
def not_found(_e):
    return render_template("error.html", title="Not found", message="That page or record does not exist."), 404
