"""Smoke test: every screen, report and download renders without errors."""
import re

import pytest

from app import create_app
from app.db import connect
from app.importer import import_workbook
from tests.test_workbook_match import WB

pytestmark = pytest.mark.skipif(not WB.exists(), reason="workbook not available")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    app = create_app(data, testing=True)
    con = connect(app.config["DATABASE"])
    import_workbook(con, str(WB), log=lambda *a: None)
    con.close()
    app.config["CSRF_ENABLED"] = False   # the security tests below check it with CSRF on
    c = app.test_client()
    c.get("/setup")
    code = (data / "setup-code.txt").read_text().strip()
    r = c.post("/setup", data={"username": "admin", "password": "Secret#2026", "password2": "Secret#2026",
                               "full_name": "Admin", "setup_code": code})
    assert r.status_code == 302
    c.post("/select", data={"month": "2026-10-01", "client": "1"})
    return c


PAGES = ["/", "/workers/", "/workers/?status=fix", "/workers/?status=all", "/workers/new", "/workers/exits", "/workers/exited", "/clients/",
         "/clients/1", "/clients/new", "/attendance/", "/attendance/import/attendance", "/attendance/import/overtime",
         "/advances/", "/advances/?scope=all", "/advances/import", "/payroll/", "/reports/", "/billing/",
         "/billing/gst", "/billing/1/2026-10-01", "/billing/1/2026-09-01", "/admin/settings", "/admin/rates",
         "/admin/lists", "/admin/users", "/admin/backups", "/admin/log", "/admin/import-workbook",
         "/admin/password", "/search?q=kumar"]


@pytest.mark.parametrize("url", PAGES)
def test_pages(client, url):
    r = client.get(url)
    assert r.status_code == 200, url
    assert b"Traceback" not in r.data


@pytest.mark.parametrize("key", ["wages", "muster", "overtime", "advances", "entries", "workmen", "bank", "ecr", "esic"])
@pytest.mark.parametrize("month", ["2026-09-01", "2026-10-01"])
def test_reports(client, key, month):
    client.post("/select", data={"month": month, "client": "1"})
    assert client.get(f"/reports/{key}").status_code == 200
    r = client.get(f"/reports/{key}.pdf")
    assert r.status_code == 200 and r.data[:4] == b"%PDF"
    r = client.get(f"/reports/{key}.xlsx")
    assert r.status_code == 200 and r.data[:2] == b"PK"


def test_all_companies_view(client):
    client.post("/select", data={"month": "2026-10-01", "client": "all"})
    for url in ["/", "/payroll/", "/reports/wages", "/billing/", "/attendance/"]:
        assert client.get(url).status_code == 200, url
    client.post("/select", data={"month": "2026-10-01", "client": "1"})


def test_downloads(client):
    client.post("/select", data={"month": "2026-10-01", "client": "1"})
    ecr = client.get("/reports/ecr.txt").data.decode()
    first = ecr.splitlines()[0].split("#~#")
    assert len(first) == 11
    assert client.get("/reports/esic-portal.xlsx").data[:2] == b"PK"
    slips = client.get("/reports/wage-slips?pay_date=2026-11-06")
    assert slips.data[:4] == b"%PDF"
    assert client.get("/billing/1/2026-10-01/invoice.pdf").data[:4] == b"%PDF"
    assert client.get("/billing/gst?format=xlsx").data[:2] == b"PK"


def test_worker_pages(client):
    html = client.get("/workers/?status=all").data.decode()
    ids = sorted(set(re.findall(r'/workers/(\d+)"', html)), key=int)[:5]
    assert ids
    for wid in ids:
        assert client.get(f"/workers/{wid}").status_code == 200
        assert client.get(f"/workers/{wid}/edit").status_code == 200
        assert client.get(f"/reports/worker/{wid}/employment-card.pdf").data[:4] == b"%PDF"
        assert client.get(f"/reports/worker/{wid}/service-certificate.pdf").data[:4] == b"%PDF"
        assert client.get(f"/attendance/edit/{wid}/2026-10-01").status_code == 200
    r = client.get(f"/payroll/worker/{ids[0]}/2026-10-01")
    assert r.status_code == 200
    assert client.get(f"/reports/worker/{ids[0]}/slip/2026-10-01").data[:4] == b"%PDF"


def test_lock_and_reopen(client):
    client.post("/select", data={"month": "2026-09-01", "client": "1"})
    # September has blocking problems (missing UANs) - an admin can lock anyway
    r = client.post("/payroll/lock", data={"override": "1"}, follow_redirects=True)
    assert b"Payroll locked" in r.data
    assert b"Locked" in client.get("/payroll/").data
    r = client.post("/payroll/unlock", data={"reason": "test"}, follow_redirects=True)
    assert b"reopened" in r.data


def test_paste_import_and_edit(client):
    from app.db import connect
    code = connect(client.application.config["DATABASE"]).execute(
        "SELECT code FROM workers WHERE emp_id = 'KJS00038'").fetchone()[0]
    text = ("Monthly Attendance Report from : 1st Nov 2026 : To : 30th Nov 2026\n"
            "Sr.No\tCode\tName\t" + "\t".join(f"{i:02d}" for i in range(1, 31)) + "\tPresent\n"
            "1\t" + code + "\tWORKER ONE\t" + "\t".join(["P"] * 30) + "\t26\n"
            "2\t999999999\tNOBODY\t" + "\t".join(["P"] * 30) + "\t26\n")
    r = client.post("/attendance/import/attendance", data={"text": text})
    assert r.status_code == 302
    preview = client.get(r.headers["Location"])
    assert b"999999999" in preview.data
    r = client.post(r.headers["Location"], follow_redirects=True)
    assert b"1 attendance row(s) saved" in r.data


def test_write_actions(client):
    client.post("/select", data={"month": "2026-11-01", "client": "1"})
    # add a worker
    form = {
        "code": "690123456", "name": "TEST WORKER", "father_name": "FATHER", "gender": "Male", "dob": "1990-05-05",
        "mobile": "9876543210", "aadhaar": "123412341234", "client_id": "1", "department": "QA",
        "designation": "UNSKILLED", "doj": "2026-11-02", "pf_applicable": "1", "esi_applicable": "1",
        "uan": "100000000001", "esic_ip": "1000000001", "bank_account": "123456789012", "ifsc": "SBIN0001234"}
    r = client.post("/workers/new", data={**form, "basic": "12500", "vda": "634", "rate_from": "2026-11"},
                    follow_redirects=False)
    assert r.status_code == 302
    wid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    page = client.get(f"/workers/{wid}").data.decode()
    assert "TEST WORKER" in page and "13,134" in page
    # duplicate code is refused
    r = client.post("/workers/new", data={"code": "690123456", "name": "X", "client_id": "1", "basic": "1"})
    assert b"already has this code" in r.data
    # edit, rate change, leave
    r = client.post(f"/workers/{wid}/edit", data={**form, "department": "Store"}, follow_redirects=True)
    assert b"Changes saved" in r.data
    assert b"Store" in client.get(f"/workers/{wid}").data
    r = client.post(f"/workers/{wid}/rate", data={"effective_from": "2026-12", "basic": "13000", "vda": "700"},
                    follow_redirects=True)
    assert b"Wage rate saved" in r.data
    # attendance by hand + OT + ledger
    days = {f"d{i}": "P" for i in range(1, 27)}
    r = client.post(f"/attendance/edit/{wid}/2026-11-01", data={**days, "ot_hours": "9"}, follow_redirects=True)
    assert b"Attendance saved" in r.data
    r = client.post("/advances/add", data={"code": "690123456", "entry_type": "Advance Given", "amount": "1000",
                                           "wage_month": "2026-11", "entry_date": "2026-11-05"}, follow_redirects=True)
    assert b"saved for TEST WORKER" in r.data
    client.post("/advances/add", data={"code": "690123456", "entry_type": "Advance Recovery", "amount": "400",
                                       "wage_month": "2026-11"})
    calc = client.get(f"/payroll/worker/{wid}/2026-11-01").data.decode()
    # 26 days, rate 13,134: basic 12,500, VDA 634; OT 9 -> 4.5 paid hrs -> 13134/26/4*4.5 = 568.29 -> 568
    assert "12,500" in calc and "568" in calc and "0 + 1,000 − 400 = <b>600</b>" in calc
    from app.payroll import calculate
    from app.db import connect
    con = connect(client.application.config["DATABASE"])
    p = [x for x in calculate(con, "2026-11-01") if x.worker_id == wid][0]
    assert (p.basic_earned, p.vda_earned, p.ot_paid_hours, p.ot_amount) == (12500, 634, 4.5, 568)
    assert p.gross == 13702 and p.pf == 1576 and p.esi == 103
    assert p.advance_recovery == 400 and p.advance_closing == 600 and p.net == 13702 - 1576 - 103 - 400
    con.close()
    r = client.post(f"/workers/{wid}/leave", data={"dol": "2026-11-30", "reason": "Resigned"}, follow_redirects=True)
    assert b"Marked as left" in r.data
    # invoice details
    r = client.post("/billing/1/2026-11-01", data={"invoice_no": "KJS/2026-27/3", "invoice_date": "2026-11-30",
                                                  "status": "Sent", "tds": "100"}, follow_redirects=True)
    assert b"Invoice details saved" in r.data
    r = client.post("/billing/1/2026-11-01", data={"invoice_no": "KJS/2026-27/2"}, follow_redirects=True)
    assert b"already used" in r.data
    # settings, rates, lists, users, backup
    assert b"Settings saved" in client.post("/admin/settings", data={"company_name": "KJS Secure Staff Pvt. Ltd.",
                                                                     "bank_name": "SBI"}, follow_redirects=True).data
    rates = {"effective_from": "2027-04", "epf_rate": "12", "pf_cap": "0", "eps_rate": "8.33", "edli_rate": "0.5",
             "esi_ee_rate": "0.75", "esi_er_rate": "3.25", "pf_ceiling": "25000", "eps_ceiling": "25000",
             "esi_ceiling": "21000", "default_gst": "18", "basis_days": "26", "ot_multiple": "2", "ot_divisor": "2",
             "ot_step": "0.5", "credit_p": "1", "credit_hl": "1", "credit_hf": "0.5", "credit_od": "0", "credit_pl": "1"}
    assert b"Rates saved" in client.post("/admin/rates", data=rates, follow_redirects=True).data
    client.post("/admin/lists", data={"kind": "department", "name": "Security"})
    assert b"Security" in client.get("/admin/lists").data
    r = client.post("/admin/users", data={"action": "add", "username": "clerk", "password": "Viewer#2026",
                                          "role": "viewer"}, follow_redirects=True)
    assert b"User added" in r.data
    assert b"Backup saved" in client.post("/admin/backups", data={"action": "now"}, follow_redirects=True).data
    import io
    client.post(f"/workers/{wid}/documents", data={"doc_type": "pan", "file": (io.BytesIO(b"%PDF-1.4 test"), "pan.pdf")},
                content_type="multipart/form-data")
    z = client.get("/admin/backups/documents.zip")
    assert z.status_code == 200 and z.data[:2] == b"PK" and b"690123456/" in z.data
    assert b"690123456" in client.get("/admin/log").data or b"worker" in client.get("/admin/log").data


def test_viewer_cannot_write(client):
    viewer = client.application.test_client()
    viewer.post("/login", data={"username": "clerk", "password": "Viewer#2026"})
    assert viewer.get("/workers/").status_code == 200
    assert viewer.get("/workers/new").status_code == 403
    assert viewer.post("/advances/add", data={"code": "KJS00001", "amount": "5"}).status_code == 403
    assert viewer.get("/admin/settings").status_code == 403
