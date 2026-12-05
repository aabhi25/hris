"""Worker self-service (/my): sign in, my details, my attendance, my wage slips.

Workers have their own session key (`wid`) and can only reach this blueprint. An administrator
can open any worker's view from the admin app ("View as worker"); that view is read-only.
"""
from __future__ import annotations

import calendar
import datetime as dt
import io
import json
import time

from flask import (Blueprint, abort, flash, g, redirect, render_template, request, send_file, session, url_for)

from .. import portal as pt
from .. import security
from ..db import audit, get_db, get_settings
from ..payroll import DAY_CODES, is_locked, worker_history
from ..util import worker_name

bp = Blueprint("portal", __name__, url_prefix="/my")

OPEN = {"portal.login", "portal.activate", "portal.logout"}
PENDING_SECONDS = 15 * 60


def _client_ip():
    return request.remote_addr or "?"


@bp.before_request
def who():
    """The worker this page is about: the signed-in worker, or the one an admin is viewing as."""
    g.worker, g.viewing_as = None, False
    if request.endpoint in OPEN:
        return None
    con = get_db()
    user = g.get("user")
    if user and user["role"] == "admin" and session.get("view_as"):
        wid, g.viewing_as = session["view_as"], True
    elif session.get("wid") and not user:
        wid = session["wid"]
    elif user:
        flash("Choose a worker and use View as worker to see their app.", "info")
        return redirect(url_for("admin.worker_logins"))
    else:
        return redirect(url_for("portal.login"))
    w = con.execute("SELECT w.*, c.name client_name, c.location client_location FROM workers w "
                    "LEFT JOIN clients c ON c.id = w.client_id WHERE w.id = ?", (wid,)).fetchone()
    if not w:
        session.pop("view_as" if g.viewing_as else "wid", None)
        return redirect(url_for("admin.worker_logins") if g.viewing_as else url_for("portal.login"))
    w = dict(w)
    if not g.viewing_as:
        problem = pt.access_problem(con, w, get_settings(con))
        if problem:
            session.clear()
            flash(problem, "error")
            return redirect(url_for("portal.login"))
    g.worker = w
    return None


@bp.app_context_processor
def portal_context():
    if not (request.endpoint or "").startswith("portal."):
        return {}
    st = get_settings(get_db())
    return dict(DAY_CODES=DAY_CODES, portal_company=st.get("company_name") or "KJS HRMS",
                portal_badge=(st.get("id_card_badge") or st.get("emp_id_prefix") or "KJS").upper()[:4])


def _read_only():
    """Admins viewing a worker's app cannot change anything there."""
    if g.viewing_as:
        flash("You are viewing this worker's app: changes are switched off.", "info")
        return True
    return False


# ---------------------------------------------------------------- sign in

@bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("wid") and not g.get("user"):
        return redirect(url_for("portal.home"))
    con = get_db()
    if request.method == "POST":
        code = pt.norm(request.form.get("code"))
        ip = _client_ip()
        key = f"w:{code}"
        wait = security.login_blocked(key, ip)
        if wait:
            flash(f"Too many wrong attempts. Try again in {wait} minute(s).", "error")
            return render_template("portal/login.html", code=code), 429
        w = pt.find_worker(con, code)
        result = pt.check_password(con, w, request.form.get("password") or "") if w else None
        if not result:
            security.login_failed(key, ip)
            audit(con, "worker_login", w["id"] if w else None, "login_failed", {"code": code, "ip": ip})
            con.commit()
            flash("Wrong employee code or password.", "error")
            return render_template("portal/login.html", code=code)
        problem = pt.access_problem(con, w, get_settings(con))
        if problem:
            flash(problem, "error")
            return render_template("portal/login.html", code=code)
        session.clear()
        if result == "first":
            session["w_pending"] = w["id"]
            session["w_pending_at"] = int(time.time())
            return redirect(url_for("portal.activate"))
        security.login_succeeded(key)
        _sign_in(con, w)
        return redirect(url_for("portal.home"))
    return render_template("portal/login.html", code="")


def _sign_in(con, w):
    session.clear()
    session["wid"] = w["id"]
    session["_seen"] = int(time.time())
    session.permanent = True
    pt.touch(con, w["id"])
    audit(con, "worker_login", w["id"], "login", {"ip": _client_ip()})
    con.commit()


@bp.route("/activate", methods=["GET", "POST"])
def activate():
    """First sign-in: confirm the Aadhaar's last 4 digits, then choose a password."""
    wid = session.get("w_pending")
    if not wid or time.time() - session.get("w_pending_at", 0) > PENDING_SECONDS:
        session.pop("w_pending", None)
        flash("Please sign in with your employee code first.", "info")
        return redirect(url_for("portal.login"))
    con = get_db()
    w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if not w:
        return redirect(url_for("portal.login"))
    w = dict(w)
    last4 = pt.aadhaar_last4(w)
    if request.method == "POST" and last4:
        key = f"w:{pt.norm(pt.login_code(w))}"
        ip = _client_ip()
        wait = security.login_blocked(key, ip)
        if wait:
            flash(f"Too many wrong attempts. Try again in {wait} minute(s).", "error")
            return render_template("portal/activate.html", w=w, has_aadhaar=True), 429
        given = "".join(ch for ch in (request.form.get("aadhaar4") or "") if ch.isdigit())
        p1, p2 = request.form.get("password") or "", request.form.get("password2") or ""
        if given != last4:
            security.login_failed(key, ip)
            audit(con, "worker_login", wid, "aadhaar_failed", {"ip": ip})
            con.commit()
            flash("Those are not the last 4 digits of the Aadhaar we have for you.", "error")
        elif (problem := pt.password_problem(p1, w)):
            flash(problem, "error")
        elif p1 != p2:
            flash("The two passwords do not match.", "error")
        else:
            pt.set_password(con, wid, p1)
            audit(con, "worker_login", wid, "activated", {"ip": ip})
            security.login_succeeded(key)
            _sign_in(con, w)
            flash("Your password is set. Use it from now on.", "ok")
            return redirect(url_for("portal.home"))
    return render_template("portal/activate.html", w=w, has_aadhaar=bool(last4))


@bp.route("/logout", methods=["POST"])
def logout():
    if g.get("user") and session.get("view_as"):
        wid = session.pop("view_as")
        return redirect(url_for("workers.profile", wid=wid))
    session.clear()
    flash("You have signed out.", "ok")
    return redirect(url_for("portal.login"))


@bp.route("/password", methods=["GET", "POST"])
def password():
    w = g.worker
    if request.method == "POST" and not _read_only():
        con = get_db()
        if pt.check_password(con, w, request.form.get("current") or "") != "ok":
            flash("Your current password is wrong.", "error")
        elif (problem := pt.password_problem(request.form.get("password"), w)):
            flash(problem, "error")
        elif request.form.get("password") != request.form.get("password2"):
            flash("The two new passwords do not match.", "error")
        else:
            pt.set_password(con, w["id"], request.form.get("password"))
            audit(con, "worker_login", w["id"], "password_changed", None)
            con.commit()
            flash("Password changed.", "ok")
            return redirect(url_for("portal.home"))
    return render_template("portal/password.html")


# ---------------------------------------------------------------- pages

def _photo_url(con, wid):
    from .workers import photo_docs
    found = photo_docs(con, [wid]).get(wid)
    return url_for("portal.photo", v=found[0]) if found else None


def _history(con, wid):
    """Pay rows newest first, each marked final (payroll locked) or not."""
    rows = worker_history(con, wid)
    for p in rows:
        p.final = is_locked(con, p.month, p.client_id)
    return rows


@bp.route("/")
def home():
    con = get_db()
    w = g.worker
    hist = _history(con, w["id"])
    att = con.execute("SELECT month, days FROM attendance WHERE worker_id = ? ORDER BY month DESC LIMIT 1",
                      (w["id"],)).fetchone()
    summary = _summary(json.loads(att["days"] or "[]"), att["month"]) if att else None
    pay = next((p for p in hist if att and p.month == att["month"]), None)
    slip = next((p for p in hist if p.final), None)
    open_requests = con.execute("SELECT COUNT(*) n FROM worker_requests WHERE worker_id = ? AND status = 'open'",
                                (w["id"],)).fetchone()["n"]
    return render_template("portal/home.html", w=w, photo=_photo_url(con, w["id"]), att=att, summary=summary,
                           pay=pay, slip=slip, open_requests=open_requests, display_name=worker_name(w))


@bp.route("/photo.jpg")
def photo():
    from .workers import thumb_response
    return thumb_response(get_db(), g.worker["id"])


@bp.route("/details", methods=["GET", "POST"])
def details():
    con = get_db()
    w = g.worker
    if request.method == "POST" and not _read_only():
        topic = request.form.get("topic") or ""
        message = " ".join((request.form.get("message") or "").split())[:500]
        if topic not in pt.TOPICS:
            flash("Choose what is wrong.", "error")
        elif len(message) < 3:
            flash("Write what should be changed.", "error")
        else:
            con.execute("INSERT INTO worker_requests(worker_id, topic, message) VALUES (?,?,?)",
                        (w["id"], topic, message))
            audit(con, "worker_request", w["id"], "create", {"topic": topic})
            con.commit()
            flash("Sent to the office. They will check and correct it.", "ok")
            return redirect(url_for("portal.details") + "#requests")
    requests_ = con.execute("SELECT * FROM worker_requests WHERE worker_id = ? ORDER BY id DESC LIMIT 20",
                            (w["id"],)).fetchall()
    return render_template("portal/details.html", w=w, photo=_photo_url(con, w["id"]), mask=pt.mask,
                           topics=pt.TOPICS, requests_=requests_, display_name=worker_name(w))


def _summary(days, month):
    n = calendar.monthrange(int(month[:4]), int(month[5:7]))[1]
    codes = [(d or "").strip().upper() for d in (days or [])[:n]]
    counts = {}
    for c in codes:
        if c:
            counts[c] = counts.get(c, 0) + 1
    present = counts.get("P", 0) + counts.get("OD", 0) + 0.5 * counts.get("HF", 0)
    return dict(counts=counts, present=present, absent=counts.get("A", 0), off=counts.get("WO", 0),
                holiday=counts.get("HL", 0), leave=counts.get("PL", 0) + counts.get("EL", 0),
                half=counts.get("HF", 0), days_in_month=n, marked=sum(1 for c in codes if c))


@bp.route("/attendance")
def attendance():
    con = get_db()
    w = g.worker
    months = [r["month"] for r in con.execute("SELECT month FROM attendance WHERE worker_id = ? ORDER BY month DESC",
                                              (w["id"],))]
    month = request.args.get("month") or ""
    month = month[:7] + "-01" if len(month) >= 7 else ""
    if month not in months:
        month = months[0] if months else None
    weeks, summary, pay, ot = [], None, None, None
    if month:
        row = con.execute("SELECT days FROM attendance WHERE worker_id = ? AND month = ?", (w["id"], month)).fetchone()
        days = json.loads(row["days"] or "[]")
        y, m = int(month[:4]), int(month[5:7])
        n = calendar.monthrange(y, m)[1]
        today = dt.date.today()
        cells = [None] * dt.date(y, m, 1).weekday()
        for d in range(1, n + 1):
            code = (days[d - 1] if d - 1 < len(days) else "") or ""
            cells.append(dict(day=d, code=code.strip().upper(), today=dt.date(y, m, d) == today))
        cells += [None] * (-len(cells) % 7)
        weeks = [cells[i:i + 7] for i in range(0, len(cells), 7)]
        summary = _summary(days, month)
        pay = next((p for p in worker_history(con, w["id"]) if p.month == month), None)
        o = con.execute("SELECT actual_hours FROM overtime WHERE worker_id = ? AND month = ?", (w["id"], month)).fetchone()
        ot = o["actual_hours"] if o else None
    return render_template("portal/attendance.html", w=w, months=months, month=month, weeks=weeks,
                           summary=summary, pay=pay, ot=ot)


@bp.route("/wage-slips")
def slips():
    con = get_db()
    hist = _history(con, g.worker["id"])
    return render_template("portal/slips.html", final=[p for p in hist if p.final],
                           pending=[p for p in hist if not p.final][:1])


@bp.route("/wage-slips/<month>.pdf")
def slip_pdf(month):
    con = get_db()
    w = g.worker
    rows = [p for p in _history(con, w["id"]) if p.month[:7] == month[:7] and p.final]
    if not rows:
        abort(404)
    from ..output import wage_slips_pdf
    clients = {r["id"]: dict(r) for r in con.execute("SELECT * FROM clients")}
    data = wage_slips_pdf(rows, get_settings(con), clients, None)
    if not g.viewing_as:
        audit(con, "worker_login", w["id"], "wage_slip", {"month": month[:7]})
        con.commit()
    return send_file(io.BytesIO(data), mimetype="application/pdf",
                     download_name=f"Wage-slip-{rows[0].code}-{month[:7]}.pdf")
