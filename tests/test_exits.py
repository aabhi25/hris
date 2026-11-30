"""Workers missing from the latest attendance sheet, marking exits, the EPFO bulk exit file."""
import json

import pytest

from app import create_app
from app.db import connect
from app.exits import last_working_day, missing_workers, exit_file_rows, exit_text
from app.importer import import_workbook
from tests.test_workbook_match import WB

pytestmark = pytest.mark.skipif(not WB.exists(), reason="workbook not available")


def test_last_working_day():
    days = ["P"] * 10 + ["WO", "P", "HL", "A", "A"] + [""] * 16
    assert last_working_day(days, "2026-09-01") == "2026-09-12"          # last P, not the holiday after it
    assert last_working_day(["A", "HL", "A"], "2026-09-01") == "2026-09-02"   # nothing worked: last paid day
    assert last_working_day(["A", "WO"], "2026-09-01") is None
    assert last_working_day(["P"] * 31, "2026-09-01") == "2026-09-30"


@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path, testing=True)
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    import_workbook(con, str(WB), log=lambda *a: None)
    con.close()
    c = app.test_client()
    c.get("/setup")
    c.post("/setup", data={"username": "admin", "password": "Secret#2026", "password2": "Secret#2026",
                           "setup_code": (tmp_path / "setup-code.txt").read_text().strip()})
    c.post("/select", data={"month": "2026-10-01", "client": "all"})
    return c


def _db(c):
    return connect(c.application.config["DATABASE"])


def test_exit_flow(client):
    con = _db(client)
    # take two September workers off the October sheet: they should be listed as missing
    gone = [r[0] for r in con.execute(
        "SELECT a.worker_id FROM attendance a JOIN attendance b ON b.worker_id = a.worker_id AND b.month = '2026-10-01' "
        "JOIN workers w ON w.id = a.worker_id WHERE a.month = '2026-09-01' AND w.uan IS NOT NULL AND w.uan <> '' "
        "ORDER BY a.worker_id LIMIT 2")]
    con.execute(f"DELETE FROM attendance WHERE month = '2026-10-01' AND worker_id IN ({gone[0]}, {gone[1]})")
    con.commit()
    m = missing_workers(con)
    assert m["latest"] == "2026-10-01" and m["previous"] == "2026-09-01"
    listed = {r["worker"]["id"]: r for r in m["rows"]}
    assert set(gone) <= set(listed)
    days = json.loads(con.execute("SELECT days FROM attendance WHERE worker_id = ? AND month = '2026-09-01'",
                                  (gone[0],)).fetchone()[0])
    assert listed[gone[0]]["last_day"] == last_working_day(days, "2026-09-01")

    page = client.get("/workers/exits").data.decode()
    assert "Missing from the latest attendance sheet" in page and "Mark exit" in page
    assert "Exits" in client.get("/workers/").data.decode()

    # mark one as left, with the date shown
    r = client.post("/workers/exits/mark", data={"wid": gone[0], "dol": listed[gone[0]]["last_day"], "code": "C"},
                    follow_redirects=True)
    assert b"marked as left" in r.data
    con = _db(client)
    w = con.execute("SELECT * FROM workers WHERE id = ?", (gone[0],)).fetchone()
    assert w["dol"] == listed[gone[0]]["last_day"] and w["exit_reason_code"] == "C"
    assert gone[0] not in {r["worker"]["id"] for r in missing_workers(con)["rows"]}

    # the EPFO exit file: UAN#~#DD/MM/YYYY#~#C, no header, CRLF between lines, nothing after the last
    rows = exit_file_rows(con)
    assert [r["worker"]["id"] for r in rows] == [gone[0]]
    d = listed[gone[0]]["last_day"]
    expected = f"{w['uan']}#~#{d[8:10]}/{d[5:7]}/{d[:4]}#~#C"
    assert exit_text(rows).decode() == expected
    assert client.get("/workers/exits/epfo.txt").data.decode() == expected
    assert client.get("/workers/exits/epfo.xlsx").data[:2] == b"PK"

    # after upload it leaves the file
    r = client.post("/workers/exits/uploaded", data={"wid": [str(gone[0])]}, follow_redirects=True)
    assert b"recorded as uploaded" in r.data
    assert exit_file_rows(_db(client)) == []

    # leaving from the profile also uses an EPFO reason code
    client.post(f"/workers/{gone[1]}/leave", data={"dol": "2026-09-20", "code": "S", "reason": "Retired early"})
    w2 = _db(client).execute("SELECT * FROM workers WHERE id = ?", (gone[1],)).fetchone()
    assert w2["exit_reason_code"] == "S" and w2["leaving_reason"] == "Retired early"
    assert exit_text(exit_file_rows(_db(client))).decode().endswith("#~#20/09/2026#~#S")


def test_exited_tab(client):
    con = _db(client)
    wid, uan = con.execute("SELECT id, uan FROM workers WHERE uan IS NOT NULL AND uan <> '' LIMIT 1").fetchone()
    nouan = con.execute("SELECT id FROM workers WHERE pf_applicable = 1 AND (uan IS NULL OR uan = '') LIMIT 1").fetchone()[0]
    client.post("/workers/exits/mark", data={"wid": wid, "dol": "2026-09-25", "code": "C"})
    client.post("/workers/exits/mark", data={"wid": nouan, "dol": "2026-09-20", "code": "C"})
    page = client.get("/workers/exited").data.decode()
    assert "Exited workers" in page and "25-09-2026" in page and "Waiting" in page and "No UAN" in page
    client.post("/workers/exits/uploaded", data={"wid": [str(wid)]})
    assert "Uploaded" in client.get("/workers/exited").data.decode()
    # the old Left tab goes to Exited; tabs are on every workers page
    assert client.get("/workers/?status=left").headers["Location"].endswith("/workers/exited")
    for url in ("/workers/", "/workers/exits", "/workers/exited"):
        assert 'href="/workers/exited"' in client.get(url).data.decode()
    # undo returns the worker to working and leaves the Exited list
    r = client.post(f"/workers/{wid}/leave", data={"undo": "1", "next": "/workers/exited"})
    assert r.headers["Location"].endswith("/workers/exited")
    w = _db(client).execute("SELECT dol, exit_reason_code, epf_exit_uploaded_on FROM workers WHERE id = ?", (wid,)).fetchone()
    assert w["dol"] is None and w["exit_reason_code"] is None and w["epf_exit_uploaded_on"] is None


def test_name_from_client_sheet(client):
    con = _db(client)
    w = dict(con.execute("SELECT * FROM workers WHERE emp_id = 'KJS00001'").fetchone())
    # a new attendance sheet prints the worker under a different name
    text = ("Monthly Attendance Report from : 1st Nov 2026 : To : 30th Nov 2026\n"
            "Sr.No\tCode\tName\t" + "\t".join(f"{i:02d}" for i in range(1, 31)) + "\tPresent\n"
            f"1\t{w['code']}\tSHEET NAME ONE\t" + "\t".join(["P"] * 30) + "\t26\n")
    r = client.post("/attendance/import/attendance", data={"text": text})
    client.post(r.headers["Location"])
    con = _db(client)
    assert con.execute("SELECT client_name_alias FROM workers WHERE id = ?", (w["id"],)).fetchone()[0] == "SHEET NAME ONE"
    client.post("/select", data={"month": "2026-11-01", "client": "all"})
    # screens and the muster show the sheet name; the worker's own name stays on statutory documents
    lst = client.get("/workers/").data.decode()
    assert "<b>SHEET NAME ONE</b>" in lst and f'title="{w["name"]}"' in lst      # own name only on hover
    assert "SHEET NAME ONE" in client.get("/attendance/").data.decode()
    assert "SHEET NAME ONE" in client.get("/payroll/").data.decode()
    assert "SHEET NAME ONE" in client.get("/reports/muster").data.decode()
    wages = client.get("/reports/wages").data.decode()
    assert w["name"] in wages and "SHEET NAME ONE" not in wages
    from app.payroll import calculate
    p = [x for x in calculate(con, "2026-11-01") if x.worker_id == w["id"]][0]
    assert p.name == w["name"] and p.sheet_name == "SHEET NAME ONE"
    assert b"SHEET NAME ONE" in client.get(f"/workers/{w['id']}").data
