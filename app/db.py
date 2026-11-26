"""SQLite access: one database file, opened per request."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import datetime as dt
from pathlib import Path

from flask import current_app, g, has_request_context

SCHEMA = Path(__file__).with_name("schema.sql")

DEFAULT_SETTINGS = {
    "company_name": "",
    "company_address": "",
    "gstin": "",
    "pan": "",
    "tan": "",
    "epf_code": "",
    "esic_code": "",
    "licence_no": "",
    "licence_valid_till": "",
    "lin": "",
    "signatory": "",
    "wage_period": "Monthly",
    "state_of_work": "",
    "email": "",
    "mobile": "",
    "sac_code": "998519",
    "state_code": "",
    "bank_name": "",
    "bank_account": "",
    "bank_ifsc": "",
    "bank_branch": "",
    "invoice_prefix": "KJS",
    "backup_keep": "30",
}

DEFAULT_RATES = dict(
    effective_from="2000-01-01", epf_rate=0.12, pf_cap=0, eps_rate=0.0833, edli_rate=0.005,
    esi_ee_rate=0.0075, esi_er_rate=0.0325, pf_ceiling=15000, eps_ceiling=15000,
    esi_ceiling=21000, basis_days=26, ot_multiple=2, ot_divisor=1, ot_step=0.5,
    credit_p=1, credit_hl=1, credit_hf=0.5, credit_od=1, credit_pl=1, default_gst=0.18,
)


def connect(path: str | os.PathLike) -> sqlite3.Connection:
    con = sqlite3.connect(path, detect_types=0, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def init_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    for k, v in DEFAULT_SETTINGS.items():
        con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    if not con.execute("SELECT 1 FROM statutory_rates").fetchone():
        cols = ",".join(DEFAULT_RATES)
        con.execute(f"INSERT INTO statutory_rates({cols}) VALUES ({','.join('?' * len(DEFAULT_RATES))})",
                    list(DEFAULT_RATES.values()))
    con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
    con.commit()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    con = g.pop("db", None)
    if con is not None:
        con.close()


# ---------------------------------------------------------------- settings

def get_settings(con) -> dict:
    return {r["key"]: r["value"] or "" for r in con.execute("SELECT key, value FROM settings")}


def set_setting(con, key: str, value) -> None:
    con.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, "" if value is None else str(value)))


def rates_for(con, month: str) -> dict:
    """Statutory rates in force for a month."""
    row = con.execute("SELECT * FROM statutory_rates WHERE effective_from <= ? "
                      "ORDER BY effective_from DESC LIMIT 1", (month,)).fetchone()
    if row is None:
        row = con.execute("SELECT * FROM statutory_rates ORDER BY effective_from LIMIT 1").fetchone()
    return dict(row)


# ---------------------------------------------------------------- audit

def current_user() -> str:
    if has_request_context():
        u = g.get("user")
        if u:
            return u["username"]
    return "system"


def audit(con, entity: str, entity_id, action: str, details=None) -> None:
    con.execute("INSERT INTO audit_log(username, entity, entity_id, action, details) VALUES (?,?,?,?,?)",
                (current_user(), entity, None if entity_id is None else str(entity_id), action,
                 json.dumps(details, default=str, ensure_ascii=False) if details is not None else None))


def diff(old: dict, new: dict) -> dict:
    """Changed fields only: {field: [old, new]}."""
    out = {}
    for k, v in new.items():
        o = old.get(k)
        if (o or None) != (v or None) and str(o) != str(v):
            out[k] = [o, v]
    return out


# ---------------------------------------------------------------- backup

def backup(db_path: str | os.PathLike, dest_dir: str | os.PathLike, keep: int = 30) -> Path:
    """Consistent copy of the live database using SQLite's backup API."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    target = dest_dir / f"kjs-hrms_{stamp}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    copies = sorted(dest_dir.glob("kjs-hrms_*.db"))
    for old in copies[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return target


def restore(db_path: str | os.PathLike, backup_file: str | os.PathLike) -> None:
    """Replace the live database with a backup (a safety copy is kept first)."""
    db_path = Path(db_path)
    safety = db_path.with_suffix(".before-restore.db")
    if db_path.exists():
        shutil.copy2(db_path, safety)
    src = sqlite3.connect(backup_file)
    dst = sqlite3.connect(db_path)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
