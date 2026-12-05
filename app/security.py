"""Protection for running on the internet.

* CSRF: every POST must carry the session's token (hidden form field `_csrf`, added to
  every form by app.js, or the `X-CSRF-Token` header).
* Login throttling: 5 wrong passwords for a username, or 20 from one address, within
  15 minutes block further attempts for 15 minutes.
* Idle sign-out after KJS_IDLE_MINUTES (default 60).
* Password rules and browser security headers.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from flask import abort, current_app, flash, redirect, request, session, url_for

WINDOW = 15 * 60
MAX_PER_USER = 5
MAX_PER_IP = 20

_lock = threading.Lock()
_fails: dict[str, deque] = defaultdict(deque)


# ---------------------------------------------------------------- CSRF

def csrf_token() -> str:
    tok = session.get("_csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["_csrf"] = tok
    return tok


def check_csrf() -> None:
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    if not current_app.config.get("CSRF_ENABLED", True):
        return
    sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token") or ""
    tok = session.get("_csrf") or ""
    if not tok or not hmac.compare_digest(sent, tok):
        abort(400, description="This form has expired. Please go back, reload the page and try again.")


# ---------------------------------------------------------------- login throttling

def _prune(q: deque, now: float) -> None:
    while q and now - q[0] > WINDOW:
        q.popleft()


def login_blocked(username: str, ip: str) -> int:
    """Minutes left if blocked, else 0."""
    now = time.time()
    with _lock:
        worst = 0.0
        for key, limit in ((f"u:{username}", MAX_PER_USER), (f"ip:{ip}", MAX_PER_IP)):
            q = _fails[key]
            _prune(q, now)
            if len(q) >= limit:
                worst = max(worst, WINDOW - (now - q[0]))
    return int(worst // 60) + 1 if worst else 0


def login_failed(username: str, ip: str) -> None:
    now = time.time()
    with _lock:
        for key in (f"u:{username}", f"ip:{ip}"):
            _fails[key].append(now)


def login_succeeded(username: str) -> None:
    with _lock:
        _fails.pop(f"u:{username}", None)


def reset_throttle() -> None:
    with _lock:
        _fails.clear()


# ---------------------------------------------------------------- passwords

def password_problem(password: str, username: str = "") -> str | None:
    p = password or ""
    if len(p) < 8:
        return "Password must be at least 8 characters."
    if p.isdigit() or p.isalpha():
        return "Password must mix letters with numbers or symbols."
    if username and username.lower() in p.lower():
        return "Password must not contain the username."
    if p.lower() in {"password1", "password123", "kjs12345", "admin123", "qwerty123", "abcd1234"}:
        return "That password is too common."
    return None


# ---------------------------------------------------------------- idle sign-out

def check_idle() -> object | None:
    """Sign out after inactivity. Returns a redirect response, or None."""
    if not session.get("uid") and not session.get("wid"):
        return None
    limit = current_app.config.get("IDLE_MINUTES", 60) * 60
    now = int(time.time())
    last = session.get("_seen", now)
    if now - last > limit:
        worker = bool(session.get("wid"))
        session.clear()
        flash("You were signed out after a period of inactivity. Please sign in again.", "info")
        return redirect(url_for("portal.login" if worker else "core.login"))
    session["_seen"] = now
    session.permanent = True
    return None


# ---------------------------------------------------------------- headers

def security_headers(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    h.setdefault("Content-Security-Policy",
                 "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                 "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
    if current_app.config.get("SESSION_COOKIE_SECURE"):
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.endpoint and not request.endpoint.startswith("static"):
        h.setdefault("Cache-Control", "no-store")
    return resp
