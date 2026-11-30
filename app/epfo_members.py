"""EPFO "Active Members" list (employer portal download): import, match to workers, compare.

The download is a zip holding one CSV with the columns
UAN, Member ID, Name, Gender, DoB, DoJ, Father's/Husband's Name, Relation, Marital Status, Mobile,
Email ID, AADHAAR (masked, last 4 digits), PAN, "Bank Account No, IFSC Code ", Nomination Filed,
Is AADHAAR Verified, Face Auth Status.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile

from .db import audit

NA = {"", "NOT AVAILABLE", "NA", "N/A", "-"}
GENDER = {"MALE": "Male", "FEMALE": "Female", "TRANSGENDER": "Other", "OTHER": "Other"}
RELATION = {"FATHER": "F", "HUSBAND": "H"}
MARITAL = {"MARRIED": "M", "UN-MARRIED": "U", "UNMARRIED": "U", "WIDOW/WIDOWER": "W", "WIDOW": "W",
           "WIDOWER": "W", "DIVORCEE": "D", "DIVORCED": "D"}
MARITAL_LABEL = {"M": "Married", "U": "Unmarried", "W": "Widowed", "D": "Divorced"}
RELATION_LABEL = {"F": "Father", "H": "Husband"}

# Fields that can be copied from EPFO to the worker. Date of birth is offered but not ticked by default.
FIELDS = {
    "uan": ("UAN", True),
    "gender": ("Gender", True),
    "relation": ("Relation", True),
    "marital_status": ("Marital status", True),
    "dob": ("Date of birth", False),
}


def _v(s):
    s = (s or "").strip()
    return None if s.upper() in NA else s


def _date(s):
    s = _v(s)
    if not s:
        return None
    for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s.title() if "%b" in fmt else s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _name(s):
    return re.sub(r"^(MR|MRS|MS|MISS|SMT|SHRI)\.?\s+", "", (s or "").strip(), flags=re.I).strip()


def read_file(filename: str, data: bytes) -> list[dict]:
    """Members from the downloaded zip, or from the CSV inside it."""
    text = None
    if (filename or "").lower().endswith(".zip") or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".csv") and not n.startswith("__MACOSX")]
            if not names:
                raise ValueError("The zip has no CSV file in it.")
            info = z.getinfo(names[0])
            if info.file_size > 20 * 1024 * 1024:
                raise ValueError("The file inside the zip is too large.")
            text = z.read(names[0]).decode("utf-8-sig", errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().lower(): h for h in (reader.fieldnames or [])}

    def col(row, *names):
        for n in names:
            h = headers.get(n.lower())
            if h is not None:
                return row.get(h)
        return None

    if "uan" not in headers or "member id" not in headers:
        raise ValueError("This is not the EPFO Active Members list (no UAN / Member ID columns).")
    out = []
    for row in reader:
        uan = re.sub(r"\D", "", col(row, "UAN") or "")
        if len(uan) != 12:
            continue
        bank = _v(col(row, "Bank Account No, IFSC Code", "Bank Account No, IFSC Code "))
        aad = re.sub(r"\D", "", col(row, "AADHAAR") or "")
        out.append(dict(
            uan=uan, member_id=_v(col(row, "Member ID")), name=_name(col(row, "Name")),
            gender=GENDER.get((_v(col(row, "Gender")) or "").upper()), dob=_date(col(row, "DoB")),
            doj=_date(col(row, "DoJ")), father_name=_v(col(row, "Father's/Husband's Name")),
            relation=RELATION.get((_v(col(row, "Relation")) or "").upper()),
            marital_status=MARITAL.get((_v(col(row, "Marital Status")) or "").upper()),
            mobile=_v(col(row, "Mobile")), email=_v(col(row, "Email ID")),
            aadhaar_last4=aad[-4:] if len(aad) >= 4 else None, pan=_v(col(row, "PAN")), bank=bank,
            nomination_filed=_v(col(row, "Nomination Filed")), aadhaar_verified=_v(col(row, "Is AADHAAR Verified")),
            face_auth=_v(col(row, "Face Auth Status")),
        ))
    if not out:
        raise ValueError("No members with a 12-digit UAN were found in the file.")
    return out


def save(con, members: list[dict], source: str = "") -> dict:
    """Replace the stored list, and record each matched worker's PF Member ID."""
    now = dt.datetime.now().isoformat(timespec="seconds")
    con.execute("DELETE FROM epfo_members")
    cols = list(members[0]) + ["imported_at"]
    for m in members:
        con.execute(f"INSERT OR REPLACE INTO epfo_members({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [m[c] for c in cols[:-1]] + [now])
    ids = 0
    for m in members:
        if m["member_id"]:
            cur = con.execute("UPDATE workers SET pf_member_id = ? WHERE uan = ? AND COALESCE(pf_member_id, '') <> ?",
                              (m["member_id"], m["uan"], m["member_id"]))
            ids += cur.rowcount
    audit(con, "epfo", "active_members", "import", {"source": source, "members": len(members), "member_ids": ids})
    return dict(members=len(members), member_ids=ids)


def _norm(s):
    return re.sub(r"[^A-Z]", "", (s or "").upper())


def compare(con, client_id=None) -> dict:
    members = [dict(r) for r in con.execute("SELECT * FROM epfo_members ORDER BY name")]
    if not members:
        return dict(imported_at=None)
    sql = "SELECT w.*, c.name client_name FROM workers w LEFT JOIN clients c ON c.id = w.client_id"
    p = []
    if client_id:
        sql += " WHERE w.client_id = ?"
        p.append(client_id)
    workers = [dict(w) for w in con.execute(sql, p)]
    all_uans = {r["uan"] for r in con.execute("SELECT uan FROM workers WHERE uan IS NOT NULL AND uan <> ''")}
    by_uan = {w["uan"]: w for w in workers if w["uan"]}
    by_member = {m["uan"]: m for m in members}

    pairs, suggested = [], []
    for w in workers:
        if w["uan"] and w["uan"] in by_member:
            pairs.append((w, by_member[w["uan"]]))
        elif not w["uan"] and w["pf_applicable"]:
            last4 = (w["aadhaar"] or "")[-4:]
            cands = [m for m in members if m["uan"] not in all_uans and last4 and m["aadhaar_last4"] == last4
                     and (_norm(m["name"]) == _norm(w["name"]) or m["dob"] == w["dob"] or m["doj"] == w["doj"])]
            if len(cands) == 1:
                pairs.append((w, cands[0]))
                suggested.append(w["id"])

    diffs = []
    doj_diffs = []
    for w, m in pairs:
        for field, (label, default_on) in FIELDS.items():
            new = m["uan"] if field == "uan" else m[field]
            old = w[field]
            if field in ("relation", "marital_status") and not old:
                old = {"relation": "F", "marital_status": "U"}[field]
            if new and (old or "") != new:
                note = None
                if field == "uan":
                    same_name = _norm(m["name"]) == _norm(w["name"])
                    default_on = same_name
                    note = (f"Matched by Aadhaar ending {m['aadhaar_last4']}"
                            + ("" if same_name else f", but EPFO's name is {m['name']}"
                               f"{' (father ' + m['father_name'] + ')' if m['father_name'] else ''}: check before copying"))
                diffs.append(dict(worker=w, field=field, label=label, old=old, new=new, default=default_on, note=note,
                                  shown_old=_label(field, old), shown_new=_label(field, new)))
        if m["doj"] and w["doj"] and m["doj"] != w["doj"]:
            doj_diffs.append(dict(worker=w, app=w["doj"], epfo=m["doj"]))

    matched_uans = {m["uan"] for _, m in pairs}
    # members on EPFO that match no worker at all (whatever the company filter)
    every_uan = all_uans
    epfo_only = [m for m in members if m["uan"] not in every_uan and m["uan"] not in matched_uans]
    app_only = [w for w in workers if w["pf_applicable"] and not (w["dol"] or "") and
                not (w["uan"] and w["uan"] in by_member) and w["id"] not in suggested]
    no_nomination = [(w, m) for w, m in pairs if (m["nomination_filed"] or "").upper() != "YES"]
    return dict(imported_at=members[0]["imported_at"], members=len(members), matched=len(pairs),
                diffs=diffs, doj_diffs=doj_diffs, epfo_only=epfo_only, app_only=app_only,
                no_nomination=no_nomination, suggested=len(suggested),
                not_verified=[(w, m) for w, m in pairs if (m["aadhaar_verified"] or "").upper() != "YES"])


def _label(field, v):
    if v in (None, ""):
        return "(blank)"
    if field == "relation":
        return RELATION_LABEL.get(v, v)
    if field == "marital_status":
        return MARITAL_LABEL.get(v, v)
    if field == "dob":
        return dt.date.fromisoformat(v).strftime("%d-%m-%Y")
    return v


def apply(con, picks: list[tuple[int, str]]) -> int:
    """Copy the chosen EPFO values to workers. picks = [(worker_id, field)]."""
    done = 0
    for wid, field in picks:
        if field not in FIELDS:
            continue
        w = con.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
        if not w:
            continue
        if field == "uan":
            m = _suggest_for(con, dict(w))
        else:
            m = con.execute("SELECT * FROM epfo_members WHERE uan = ?", (w["uan"],)).fetchone() if w["uan"] else None
        if not m:
            continue
        new = m["uan"] if field == "uan" else m[field]
        if not new or new == w[field]:
            continue
        if field == "uan" and con.execute("SELECT 1 FROM workers WHERE uan = ? AND id <> ?", (new, wid)).fetchone():
            continue
        con.execute(f"UPDATE workers SET {field} = ?, updated_at = datetime('now','localtime') WHERE id = ?", (new, wid))
        if field == "uan" and m["member_id"]:
            con.execute("UPDATE workers SET pf_member_id = ? WHERE id = ?", (m["member_id"], wid))
        audit(con, "worker", wid, "update", {field: [w[field], new], "source": "EPFO active members"})
        done += 1
    return done


def _suggest_for(con, w):
    if w["uan"]:
        return None
    all_uans = {r["uan"] for r in con.execute("SELECT uan FROM workers WHERE uan IS NOT NULL AND uan <> ''")}
    last4 = (w["aadhaar"] or "")[-4:]
    if not last4:
        return None
    cands = [dict(m) for m in con.execute("SELECT * FROM epfo_members WHERE aadhaar_last4 = ?", (last4,))
             if m["uan"] not in all_uans and (_norm(m["name"]) == _norm(w["name"]) or m["dob"] == w["dob"]
                                              or m["doj"] == w["doj"])]
    return cands[0] if len(cands) == 1 else None


def status_for(con, uan):
    """EPFO status for a worker's profile."""
    if not uan:
        return None
    r = con.execute("SELECT * FROM epfo_members WHERE uan = ?", (uan,)).fetchone()
    return dict(r) if r else None
