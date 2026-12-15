"""Shared view helpers: login, roles, the selected company / month."""
from __future__ import annotations

import datetime as dt
import functools
import json
import secrets
from pathlib import Path

from flask import abort, current_app, flash, g, redirect, request, session, url_for

from ..db import get_db
from ..util import add_months, fy_of, fy_months, month_start

ROLES = {"viewer": 0, "operator": 1, "admin": 2}


def require(role: str):
    """Decorator: the signed-in user needs at least this role."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            u = g.get("user")
            if not u:
                return redirect(url_for("core.login", next=request.path))
            if ROLES.get(u["role"], 0) < ROLES[role]:
                abort(403)
            return fn(*a, **kw)

        return wrapper

    return deco


def can(role: str) -> bool:
    u = g.get("user")
    return bool(u) and ROLES.get(u["role"], 0) >= ROLES[role]


def selected() -> tuple[str, int | None]:
    """(month 'YYYY-MM-01', client_id or None for all) chosen in the top bar."""
    con = get_db()
    month = session.get("month")
    if not month:
        row = con.execute("SELECT MAX(month) m FROM attendance").fetchone()
        month = row["m"] or month_start(dt.date.today())
        session["month"] = month
    cid = session.get("client_id")
    if cid == "all":
        return month, None
    if cid is None:
        first = con.execute("SELECT id FROM clients WHERE active = 1 ORDER BY internal, sort, id LIMIT 1").fetchone()
        cid = first["id"] if first else None
        session["client_id"] = cid if cid else "all"
    return month, cid


def month_choices() -> list[str]:
    con = get_db()
    month, _ = selected()
    fy = fy_of(month)
    ms = set(fy_months(fy)) | set(fy_months(fy_of(month_start(dt.date.today()))))
    for r in con.execute("SELECT DISTINCT month FROM attendance"):
        ms.add(r["month"])
    return sorted(ms, reverse=True)


def form_value(name: str, default=None):
    v = request.form.get(name)
    if v is None:
        return default
    v = v.strip()
    return v if v != "" else default


def form_float(name: str, default=None):
    v = form_value(name)
    if v is None:
        return default
    try:
        return float(v.replace(",", ""))
    except ValueError:
        return default


# ---------------------------------------------------------------- staging for import previews

def stage(data) -> str:
    token = secrets.token_hex(12)
    Path(current_app.config["TMP_DIR"], f"{token}.json").write_text(json.dumps(data, default=str))
    _cleanup_tmp()
    return token


def unstage(token: str, delete: bool = False):
    if not token or not token.isalnum():
        abort(400)
    p = Path(current_app.config["TMP_DIR"], f"{token}.json")
    if not p.exists():
        flash("That preview has expired. Please paste or upload the file again.", "error")
        return None
    data = json.loads(p.read_text())
    if delete:
        p.unlink(missing_ok=True)
    return data


def _cleanup_tmp():
    import time
    for p in Path(current_app.config["TMP_DIR"]).glob("*.json"):
        if time.time() - p.stat().st_mtime > 6 * 3600:
            p.unlink(missing_ok=True)


def prev_month(m: str) -> str:
    return add_months(m, -1)
