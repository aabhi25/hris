"""Employee IDs, optional client codes, EPFO UAN registration file, schema upgrade."""
import os
import re
import sqlite3
from pathlib import Path

import pytest

from app import create_app
from app.db import connect, init_schema
from app.importer import import_workbook
from app.registrations import epfo_rows, epfo_text
from tests.test_workbook_match import WB

pytestmark = pytest.mark.skipif(not WB.exists(), reason="workbook not available")
# Optional: a real EPFO upload file (oct26.txt) to compare the generated file against.
SAMPLE = Path(os.environ.get("KJS_EPFO_SAMPLE", "/nonexistent"))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    app = create_app(data, testing=True)
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    import_workbook(con, str(WB), log=lambda *a: None)
    con.close()
    c = app.test_client()
    c.get("/setup")
    c.post("/setup", data={"username": "admin", "password": "Secret#2026", "password2": "Secret#2026",
                           "setup_code": (data / "setup-code.txt").read_text().strip()})
    c.post("/select", data={"month": "2026-10-01", "client": "all"})
    return c


def _db(client):
    return connect(client.application.config["DATABASE"])


def test_imported_workers_get_employee_ids(client):
    con = _db(client)
    ids = [r[0] for r in con.execute("SELECT emp_id FROM workers ORDER BY emp_id")]
    assert len(ids) == 78 and len(set(ids)) == 78
    assert ids[0] == "KJS00001" and all(re.match(r"^KJS\d{5}$", i) for i in ids)
    assert con.execute("SELECT code FROM workers WHERE emp_id = 'KJS00001'").fetchone()[0] == "690000532"


def test_worker_without_client_code(client):
    form = {"name": "NO CODE WORKER", "father_name": "F", "relation": "H", "gender": "Female", "dob": "1995-03-04",
            "marital_status": "M", "mobile": "9876501234", "aadhaar": "111122223333", "client_id": "1",
            "department": "QA", "designation": "UNSKILLED", "doj": "2026-11-03", "pf_applicable": "1",
            "esi_applicable": "1", "bank_account": "123456789099", "ifsc": "SBIN0001234", "basic": "12500",
            "vda": "634", "rate_from": "2026-11"}
    r = client.post("/workers/new", data=form, follow_redirects=True)
    page = r.data.decode()
    assert "employee ID KJS00079" in page
    con = _db(client)
    w = con.execute("SELECT * FROM workers WHERE emp_id = 'KJS00079'").fetchone()
    assert w["code"] is None and w["relation"] == "H" and w["marital_status"] == "M"
    # a ledger entry can be added with the employee ID
    r = client.post("/advances/add", data={"code": "kjs00079", "entry_type": "Advance Given", "amount": "500",
                                           "wage_month": "2026-11"}, follow_redirects=True)
    assert b"saved for NO CODE WORKER" in r.data
    # a second worker's client code may not repeat the first one's
    r = client.post("/workers/new", data={**form, "code": "690000532", "aadhaar": "999988887777"})
    assert b"already has this code" in r.data


def test_epfo_file_format(client):
    con = _db(client)
    rows = epfo_rows(con, "2026-10-01", None, "month")
    assert len(rows) == 40
    text = epfo_text(rows).decode()
    lines = text.split("\r\n")
    assert len(lines) == sum(r["ok"] for r in rows) and not text.endswith("\r\n")
    for ln in lines:
        f = ln.split("#~#")
        assert len(f) == 30
        assert re.match(r"^\d{2}/\d{2}/\d{4}$", f[3]) and re.match(r"^\d{2}/\d{2}/\d{4}$", f[4])
        assert f[10] == "INDIAN" and f[14] == "N" and f[19] == "N" and f[26] == ""
    # the screen and downloads work
    assert client.get("/registrations/").status_code == 200
    assert client.get("/registrations/?scope=month").status_code == 200
    assert client.get("/registrations/esic.xlsx").status_code == 404      # ESIC registration was removed
    assert client.get("/registrations/epfo.txt?scope=month").data == text.encode()
    assert client.get("/registrations/epfo.xlsx").data[:2] == b"PK"


@pytest.mark.skipif(not SAMPLE.exists(), reason="no EPFO sample file")
def test_epfo_matches_real_upload(client):
    con = _db(client)
    ours = {r["fields"][28]: r["fields"] for r in epfo_rows(con, "2026-10-01", None, "month")}
    theirs = [l.split("#~#") for l in SAMPLE.read_bytes().decode().split("\r\n")]
    # fields that come from the app's rules, not from worker data that may differ
    rule_cols = [1, 5, 7, 10, 11, 13, 14, 19, 26, 27]
    for t in theirs:
        if t[28] in ours:
            assert [ours[t[28]][i] for i in rule_cols] == [t[i] for i in rule_cols], t[2]


def test_default_list_is_workers_without_uan(client):
    con = _db(client)
    missing = epfo_rows(con, "2026-10-01", None)          # default scope: without a UAN
    expected = {r[0] for r in con.execute(
        "SELECT id FROM workers WHERE pf_applicable = 1 AND (uan IS NULL OR uan = '') AND (dol IS NULL OR dol = '')")}
    assert {r["worker"]["id"] for r in missing} == expected and len(expected) >= 8
    assert all(r["fields"][0] == "" for r in missing)       # nobody in the file has a UAN
    lines = client.get("/registrations/epfo.txt").data.decode().split("\r\n")
    assert len(lines) == sum(r["ok"] for r in missing)
    page = client.get("/registrations/").data.decode()
    assert "Workers without a UAN" in page and page.count('placeholder="Enter UAN"') == len(expected)


def test_mark_registered_and_enter_numbers(client):
    con = _db(client)
    wid = con.execute("SELECT id FROM workers WHERE emp_id = 'KJS00079'").fetchone()[0]
    client.post("/select", data={"month": "2026-11-01", "client": "all"})
    r = client.post("/registrations/epfo/mark", data={"wid": [str(wid)]}, follow_redirects=True)
    assert b"marked as uploaded to EPFO" in r.data
    r = client.post("/registrations/numbers", data={"kind": "uan", f"n_{wid}": "1234"}, follow_redirects=True)
    assert b"must be 12 digits" in r.data
    r = client.post("/registrations/numbers", data={"kind": "uan", f"n_{wid}": "101999888777"}, follow_redirects=True)
    assert b"1 UAN(s) saved" in r.data
    w = _db(client).execute("SELECT uan, epf_registered_on FROM workers WHERE id = ?", (wid,)).fetchone()
    assert w["uan"] == "101999888777" and w["epf_registered_on"]
    # the monthly ESIC contribution upload is unaffected
    assert client.get("/reports/esic-portal.xlsx").data[:2] == b"PK"
    # with a UAN the worker leaves the default list
    assert wid not in {r["worker"]["id"] for r in epfo_rows(_db(client), "2026-11-01", None)}


def test_upgrade_from_version_1(tmp_path):
    """A database from version 1 (client code required, no employee ID) upgrades in place."""
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta VALUES ('schema_version', '1');
        CREATE TABLE workers (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            register_sr INTEGER, created_at TEXT NOT NULL DEFAULT 'x', updated_at TEXT NOT NULL DEFAULT 'x');
        INSERT INTO workers (code, name, register_sr) VALUES ('690000002', 'B', 2), ('690000001', 'A', 1);
    """)
    con.commit()
    con.close()
    con = connect(db)
    init_schema(con)
    rows = [tuple(r) for r in con.execute("SELECT emp_id, code, name FROM workers ORDER BY emp_id")]
    assert rows == [("KJS00001", "690000001", "A"), ("KJS00002", "690000002", "B")]
    con.execute("INSERT INTO workers (emp_id, name) VALUES ('KJS00003', 'No code')")   # code is optional now
    assert con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "2"


def test_client_code_first_everywhere(client):
    """Reports and lists show the client's code; the KJS ID only when there is no client code."""
    from app.util import worker_code
    assert worker_code({"code": "690000532", "emp_id": "KJS00001"}) == "690000532"
    assert worker_code({"code": None, "emp_id": "KJS00079"}) == "KJS00079"
    assert worker_code({"code": "  ", "emp_id": "KJS00079"}) == "KJS00079"
    client.post("/select", data={"month": "2026-10-01", "client": "1"})
    workers = client.get("/workers/?status=all").data.decode()
    assert "690000532" in workers and ">KJS00001<" not in workers          # client code shown, KJS ID only on hover
    assert ">KJS00079<" in workers                                          # no client code: KJS ID shown
    register = client.get("/reports/workmen").data.decode()
    assert "690000532" in register and ">KJS00001<" not in register
    from app.payroll import calculate
    rows = {p.worker_id: p for p in calculate(_db(client), "2026-10-01")}
    assert all(p.code == (p.client_emp_code or p.emp_id) for p in rows.values())
    ecr = client.get("/reports/ecr.xlsx")
    assert ecr.status_code == 200
