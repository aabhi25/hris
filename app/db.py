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
    "emp_id_prefix": "KJS",
    "backup_keep": "30",
    "id_card_badge": "",
    "id_card_tagline": "",
    "id_card_label": "CONTRACT EMPLOYEE",
    "id_card_return_to": "",
    "portal_exit_days": "90",
    "bonus_rate": "8.33",
    "bonus_min_days": "30",
    "bonus_advice_place": "",
    "bonus_advice_type": "10",
    "salary_advice_scheme": "SALARY",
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
    migrate(con)


# ---------------------------------------------------------------- migrations

def _columns(con, table: str) -> set:
    return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}


def migrate(con) -> None:
    """Bring an older database up to the current schema. Safe to run every start-up."""
    version = int(con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()["value"])
    if version < 2:
        _migrate_v2(con)
        version = 2
    if version < 3:
        _migrate_v3(con)
        version = 3
    if version < 4:
        _migrate_v4(con)
        version = 4
    if version < 5:
        _migrate_v5(con)
        version = 5
    if version < 6:
        # v6: worker sign-in (worker_logins, worker_requests); the tables come from the schema.
        con.execute("UPDATE meta SET value = '6' WHERE key = 'schema_version'")
        con.commit()
        version = 6
    if version < 7:
        # v7: bills made by hand (other_bills, other_bill_lines); the tables come from the schema.
        con.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version'")
        con.commit()
        version = 7
    if version < 8:
        # v8: bonus registers, bank advices and payments; the tables come from the schema.
        con.execute("UPDATE meta SET value = '8' WHERE key = 'schema_version'")
        con.commit()
        version = 8
    if version < 9:
        # v9: monthly salary bank advices and payments; the tables come from the schema.
        con.execute("UPDATE meta SET value = '9' WHERE key = 'schema_version'")
        con.commit()
        version = 9
    if version < 10:
        # v10: bonus bank confirmation uploads (tables from the schema); payments remember their upload.
        if "upload_id" not in _columns(con, "bonus_payments"):
            con.execute("ALTER TABLE bonus_payments ADD COLUMN upload_id INTEGER "
                        "REFERENCES bonus_uploads(id) ON DELETE SET NULL")
        con.execute("UPDATE meta SET value = '10' WHERE key = 'schema_version'")
        con.commit()
        version = 10
    if version < 11:
        # v11: KJS's own staff run through payroll as an internal establishment that is not a client.
        if "internal" not in _columns(con, "clients"):
            con.execute("ALTER TABLE clients ADD COLUMN internal INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
        con.commit()


def _migrate_v2(con) -> None:
    """v2: automatic employee ID (emp_id); the client's code becomes optional; EPFO fields."""
    import re
    if "emp_id" not in _columns(con, "workers"):
        ddl = re.search(r"CREATE TABLE IF NOT EXISTS workers \((.*?)\n\);", SCHEMA.read_text(encoding="utf-8"), re.S).group(1)
        old_cols = _columns(con, "workers")
        con.commit()
        con.execute("PRAGMA foreign_keys = OFF")
        try:
            con.execute("BEGIN")
            con.execute(f"CREATE TABLE workers_v2 ({ddl}\n)")
            common = [c for c in _columns(con, "workers_v2") if c in old_cols]
            cols = ", ".join(common)
            con.execute(f"INSERT INTO workers_v2 ({cols}) SELECT {cols} FROM workers")
            con.execute("DROP TABLE workers")
            con.execute("ALTER TABLE workers_v2 RENAME TO workers")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.execute("PRAGMA foreign_keys = ON")
    for w in con.execute("SELECT id FROM workers WHERE emp_id IS NULL OR emp_id = '' "
                         "ORDER BY COALESCE(register_sr, 99999), id").fetchall():
        con.execute("UPDATE workers SET emp_id = ? WHERE id = ?", (next_emp_id(con), w["id"]))
    con.execute("UPDATE workers SET code = NULL WHERE code = ''")
    con.execute("UPDATE workers SET relation = 'F' WHERE relation IS NULL OR relation = ''")
    con.execute("UPDATE workers SET marital_status = 'U' WHERE marital_status IS NULL OR marital_status = ''")
    con.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    con.commit()


def _migrate_v3(con) -> None:
    """v3: PF Member ID on workers (the epfo_members table is created by the schema)."""
    if "pf_member_id" not in _columns(con, "workers"):
        con.execute("ALTER TABLE workers ADD COLUMN pf_member_id TEXT")
    con.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
    con.commit()


def _migrate_v4(con) -> None:
    """v4: EPFO exit reason code and upload date on workers."""
    cols = _columns(con, "workers")
    for c in ("exit_reason_code", "epf_exit_uploaded_on"):
        if c not in cols:
            con.execute(f"ALTER TABLE workers ADD COLUMN {c} TEXT")
    con.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
    con.commit()


def _migrate_v5(con) -> None:
    """v5: blood group and emergency contact (ID cards)."""
    cols = _columns(con, "workers")
    for c in ("blood_group", "emergency_contact"):
        if c not in cols:
            con.execute(f"ALTER TABLE workers ADD COLUMN {c} TEXT")
    con.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
    con.commit()


def next_emp_id(con) -> str:
    """Next automatic employee ID, e.g. KJS00079 (prefix from Settings)."""
    row = con.execute("SELECT value FROM settings WHERE key = 'emp_id_prefix'").fetchone()
    prefix = ((row["value"] if row else "") or "KJS").strip().upper()
    n = 0
    for r in con.execute("SELECT emp_id FROM workers WHERE emp_id LIKE ?", (prefix + "%",)):
        tail = (r["emp_id"] or "")[len(prefix):]
        if tail.isdigit():
            n = max(n, int(tail))
    return f"{prefix}{n + 1:05d}"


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
