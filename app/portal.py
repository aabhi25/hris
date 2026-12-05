"""Worker self-service sign-in: who may sign in, with what, and what they may see.

* A worker signs in with their code: the client's employee code, or the KJS ID when the client
  gave none (either one works).
* The starting password is that same code. Because codes are printed on ID cards and run in
  sequence, the first sign-in also asks for the last 4 digits of the worker's Aadhaar, and then
  the worker must choose their own password.
* The office can reset a worker back to the starting password, or switch their sign-in off.
* A worker who has left can still sign in for `portal_exit_days` days (Settings), to fetch their
  last wage slips.
"""
from __future__ import annotations

import datetime as dt
import re

from werkzeug.security import check_password_hash, generate_password_hash

from .util import worker_code

TOPICS = ["Name", "Father's / husband's name", "Date of birth", "Mobile number", "Bank account / IFSC",
          "UAN / PF", "Address", "Attendance", "Wages", "Other"]
COMMON = {"12345678", "123456789", "11111111", "00000000", "password", "password1", "password123",
          "abcd1234", "qwerty123", "kjs12345", "1234567890"}


def norm(code: str) -> str:
    return re.sub(r"\s+", "", (code or "")).upper()


def find_worker(con, login: str):
    """The worker whose client code or KJS ID is `login` (case and spaces ignored), else None."""
    key = norm(login)
    if not key:
        return None
    rows = con.execute("SELECT w.*, c.name client_name, c.location client_location FROM workers w "
                       "LEFT JOIN clients c ON c.id = w.client_id "
                       "WHERE UPPER(REPLACE(w.code, ' ', '')) = ? OR UPPER(REPLACE(w.emp_id, ' ', '')) = ?",
                       (key, key)).fetchall()
    return dict(rows[0]) if len(rows) == 1 else None


def get_login(con, wid: int) -> dict:
    r = con.execute("SELECT * FROM worker_logins WHERE worker_id = ?", (wid,)).fetchone()
    return dict(r) if r else dict(worker_id=wid, password_hash=None, activated_at=None, last_login=None, disabled=0)


def is_starting_password(w: dict, password: str) -> bool:
    p = norm(password)
    return bool(p) and p in {norm(w.get("code")), norm(w.get("emp_id"))} - {""}


def check_password(con, w: dict, password: str) -> str | None:
    """'ok' (own password), 'first' (starting password, not yet activated) or None (wrong)."""
    lg = get_login(con, w["id"])
    if lg["password_hash"]:
        return "ok" if check_password_hash(lg["password_hash"], password or "") else None
    return "first" if is_starting_password(w, password) else None


def aadhaar_last4(w: dict) -> str:
    d = re.sub(r"\D", "", w.get("aadhaar") or "")
    return d[-4:] if len(d) >= 4 else ""


def password_problem(password: str, w: dict) -> str | None:
    p = password or ""
    if len(p) < 6:
        return "Use at least 6 characters."
    if p.isdigit() and len(p) < 8:
        return "A password of only numbers needs at least 8 digits."
    if len(set(p)) < 3:
        return "That password is too easy to guess."
    if p.lower() in COMMON:
        return "That password is too common."
    for v in (w.get("code"), w.get("emp_id")):
        if v and norm(v).lower() in p.lower().replace(" ", ""):
            return "Do not use your employee code in the password."
    a4 = aadhaar_last4(w)
    if a4 and p == a4:
        return "Do not use your Aadhaar digits as the password."
    return None


def set_password(con, wid: int, password: str) -> None:
    now = dt.datetime.now().isoformat(sep=" ", timespec="seconds")
    con.execute("INSERT INTO worker_logins(worker_id, password_hash, activated_at) VALUES (?,?,?) "
                "ON CONFLICT(worker_id) DO UPDATE SET password_hash = excluded.password_hash, "
                "activated_at = COALESCE(worker_logins.activated_at, excluded.activated_at)",
                (wid, generate_password_hash(password), now))


def reset(con, wid: int) -> None:
    """Back to the starting password (their code); the Aadhaar check is asked again."""
    con.execute("UPDATE worker_logins SET password_hash = NULL, activated_at = NULL WHERE worker_id = ?", (wid,))


def set_disabled(con, wid: int, off: bool) -> None:
    con.execute("INSERT INTO worker_logins(worker_id, disabled) VALUES (?, ?) "
                "ON CONFLICT(worker_id) DO UPDATE SET disabled = excluded.disabled", (wid, 1 if off else 0))


def touch(con, wid: int) -> None:
    now = dt.datetime.now().isoformat(sep=" ", timespec="seconds")
    con.execute("INSERT INTO worker_logins(worker_id, last_login) VALUES (?, ?) "
                "ON CONFLICT(worker_id) DO UPDATE SET last_login = excluded.last_login", (wid, now))


def access_problem(con, w: dict, settings: dict) -> str | None:
    """Why this worker may not use the app right now, or None."""
    if get_login(con, w["id"])["disabled"]:
        return "Your sign-in has been switched off. Please contact the office."
    if w.get("dol"):
        try:
            days = max(0, int(settings.get("portal_exit_days") or 0))
        except ValueError:
            days = 90
        left = dt.date.fromisoformat(w["dol"])
        if dt.date.today() > left + dt.timedelta(days=days):
            return "Your access ended after you left. Please contact the office for your papers."
    return None


def login_code(w: dict) -> str:
    return worker_code(w)


def mask(value: str, keep: int = 4, group: int = 0) -> str:
    d = re.sub(r"\s", "", value or "")
    if not d:
        return ""
    shown = "X" * max(0, len(d) - keep) + d[-keep:]
    if group:
        shown = " ".join(shown[i:i + group] for i in range(0, len(shown), group))
    return shown
