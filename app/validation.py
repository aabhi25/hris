"""Worker detail checks (same rules as the workbook's Employee Form columns AD / AE)."""
from __future__ import annotations

import datetime as dt
import re

from .util import parse_date

DIGITS = re.compile(r"^\d+$")


def _digits(v, n=None, lo=None, hi=None) -> bool:
    v = (v or "").strip()
    if not DIGITS.match(v):
        return False
    if n is not None:
        return len(v) == n
    return lo <= len(v) <= hi


def field_errors(w: dict) -> dict:
    """Field -> message, for highlighting the form."""
    e = {}
    if (w.get("email") or "").strip() and "@" not in w["email"]:
        e["email"] = "Email address is not valid"
    for f, label in [("name", "Name"), ("father_name", "Father / husband name"), ("gender", "Gender"),
                     ("designation", "Designation"), ("department", "Department")]:
        if not (w.get(f) or "").strip():
            e[f] = f"{label} is required"
    if not parse_date(w.get("dob")):
        e["dob"] = "Date of birth is required"
    if not parse_date(w.get("doj")):
        e["doj"] = "Joining date is required"
    if w.get("pf_applicable", 1):
        if not w.get("uan"):
            e["uan"] = "UAN missing"
        elif not _digits(w["uan"], 12):
            e["uan"] = "UAN must be 12 digits"
    if w.get("esi_applicable", 1):
        if not w.get("esic_ip"):
            e["esic_ip"] = "ESIC number missing"
        elif not _digits(w["esic_ip"], 10):
            e["esic_ip"] = "ESIC number must be 10 digits"
    if not w.get("bank_account"):
        e["bank_account"] = "Bank account is required"
    elif not _digits(w["bank_account"], lo=9, hi=18):
        e["bank_account"] = "Bank account must be 9-18 digits"
    ifsc = (w.get("ifsc") or "").strip().upper()
    if not ifsc:
        e["ifsc"] = "IFSC is required"
    elif not re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", ifsc):
        e["ifsc"] = "IFSC must be 4 letters, then 0, then 6 letters or digits (e.g. SBIN0001234)"
    if not w.get("aadhaar"):
        e["aadhaar"] = "Aadhaar is required"
    elif not _digits(w["aadhaar"], 12):
        e["aadhaar"] = "Aadhaar must be 12 digits"
    mob = (w.get("mobile") or "").strip()
    if not mob:
        e["mobile"] = "Mobile is required"
    elif not (_digits(mob, 10) and mob[0] >= "6"):
        e["mobile"] = "Mobile must be 10 digits"
    pan = (w.get("pan") or "").strip()
    if pan and len(pan) != 10:
        e["pan"] = "PAN must be 10 characters"
    return e


def worker_problems(con, w: dict) -> dict:
    """{'fix': [...must fix], 'confirm': [...please check], 'fields': {...}}"""
    fields = field_errors(w)
    fix = list(fields.values())
    wid = w.get("id") or 0
    for f, label in [("uan", "UAN"), ("aadhaar", "Aadhaar"), ("esic_ip", "ESIC number"),
                     ("bank_account", "Bank account")]:
        v = (w.get(f) or "").strip()
        if v and con.execute(f"SELECT 1 FROM workers WHERE {f} = ? AND id <> ?", (v, wid)).fetchone():
            fix.append(f"{label} also used by another worker")
            fields.setdefault(f, f"{label} also used by another worker")
    if not w.get("client_id"):
        fix.append("Client not set")
    if wid and not con.execute("SELECT 1 FROM wage_rates WHERE worker_id = ?", (wid,)).fetchone():
        fix.append("No wage rate")

    confirm = []
    dob, doj = parse_date(w.get("dob")), parse_date(w.get("doj"))
    if dob and dob.day == 1 and dob.month == 1:
        confirm.append("Date of birth is 1 January: please confirm")
    if dob and doj and (doj - dob).days / 365.25 < 18:
        confirm.append("Age below 18 at joining")
    mob = (w.get("mobile") or "").strip()
    if mob and con.execute("SELECT 1 FROM workers WHERE mobile = ? AND id <> ?", (mob, wid)).fetchone():
        confirm.append("Mobile number shared with another worker")
    if doj and doj > dt.date.today():
        confirm.append("Joining date is in the future")
    return {"fix": fix, "confirm": confirm, "fields": fields}
