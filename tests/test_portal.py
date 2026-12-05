"""Worker self-service app (/my): sign-in, first-time setup, pages, wage slips, admin view-as."""
import datetime as dt
import json

import pytest

from app import create_app
from app.db import connect
from app.payroll import lock_month
from app.security import reset_throttle

PW = "Secret#2026"


@pytest.fixture()
def app(tmp_path):
    reset_throttle()
    app = create_app(tmp_path, testing=True)
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    con.execute("INSERT INTO clients(id, code, name, location) VALUES (1, 'KJS/01', 'Test Industries', 'Haridwar')")
    workers = [
        # id, emp_id, client code, name, aadhaar, dol
        (1, "KJS00001", "690000001", "Asha Devi", "111122223333", None),
        (2, "KJS00002", None, "Ravi Kumar", "444455556666", None),
        (3, "KJS00003", "690000003", "No Aadhaar", None, None),
        (4, "KJS00004", "690000004", "Left Long Ago", "777788889999", "2026-01-15"),
        (5, "KJS00005", "690000005", "Left Recently", "121234345656",
         (dt.date.today() - dt.timedelta(days=10)).isoformat()),
    ]
    for wid, emp, code, name, aad, dol in workers:
        con.execute("INSERT INTO workers(id, emp_id, code, name, father_name, aadhaar, client_id, department, "
                    "designation, doj, dol, uan, bank_account, ifsc) VALUES (?,?,?,?,?,?,1,'Production','Worker',"
                    "'2026-04-01',?,'100200300400','123456789012','SBIN0001234')",
                    (wid, emp, code, name, "Father " + name, aad, dol))
        con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda) VALUES (?, '2026-04-01', 12000, 1000)",
                    (wid,))
    for month, days in (("2026-10-01", ["P"] * 25 + ["A", "WO", "P", "HF", "P", "P"]),
                        ("2026-11-01", ["P"] * 20 + ["A"] * 10)):
        for wid in (1, 2):
            con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (?,?,1,?)",
                        (wid, month, json.dumps(days)))
    con.execute("INSERT INTO overtime(worker_id, month, actual_hours) VALUES (1, '2026-10-01', 12)")
    con.commit()
    with app.test_request_context():
        lock_month(con, "2026-10-01", 1)          # October is final, November is not
    con.commit()
    con.close()
    admin = app.test_client()
    admin.get("/setup")
    admin.post("/setup", data={"username": "admin", "password": PW, "password2": PW,
                               "setup_code": (tmp_path / "setup-code.txt").read_text().strip()})
    app.admin = admin
    return app


def _db(app):
    return connect(app.config["DATABASE"])


def _login(c, code, password):
    return c.post("/my/login", data={"code": code, "password": password})


def _activate(c, aadhaar4, password="mypass2026", password2=None):
    return c.post("/my/activate", data={"aadhaar4": aadhaar4, "password": password,
                                        "password2": password2 or password})


def test_first_sign_in_needs_aadhaar_then_own_password(app):
    c = app.test_client()
    assert "First time" in c.get("/my/login").data.decode()
    assert "Wrong employee code or password" in _login(c, "690000001", "wrong").data.decode()
    assert c.get("/my/").headers["Location"].endswith("/my/login")

    r = _login(c, " 690000001 ", "690000001")
    assert r.status_code == 302 and r.headers["Location"].endswith("/my/activate")
    assert c.get("/my/").headers["Location"].endswith("/my/login")          # not signed in until activated
    assert "not the last 4 digits" in _activate(c, "1234").data.decode()
    assert "at least 8 digits" in _activate(c, "3333", "123456").data.decode()
    assert "employee code" in _activate(c, "3333", "x690000001").data.decode()
    assert "do not match" in _activate(c, "3333", "mypass2026", "other2026").data.decode()
    r = _activate(c, "3333")
    assert r.headers["Location"].endswith("/my/")
    page = c.get("/my/").data.decode()
    assert "Asha Devi" in page and "690000001" in page

    # from now on only the new password works; the code works in any case, and the KJS ID too
    c2 = app.test_client()
    assert "Wrong" in _login(c2, "690000001", "690000001").data.decode()
    assert _login(c2, "kjs00001", "mypass2026").headers["Location"].endswith("/my/")
    con = _db(app)
    lg = con.execute("SELECT activated_at, last_login, password_hash FROM worker_logins WHERE worker_id = 1").fetchone()
    assert lg[0] and lg[1] and lg[2].startswith(("scrypt", "pbkdf2"))


def test_worker_without_client_code_uses_kjs_id(app):
    c = app.test_client()
    assert _login(c, "KJS00002", "KJS00002").headers["Location"].endswith("/my/activate")


def test_no_aadhaar_cannot_finish_first_sign_in(app):
    c = app.test_client()
    _login(c, "690000003", "690000003")
    page = c.get("/my/activate").data.decode()
    assert "not in our records" in page and 'name="aadhaar4"' not in page


def test_worker_cannot_reach_admin_pages(app):
    c = app.test_client()
    _login(c, "690000001", "690000001")
    _activate(c, "3333")
    for url in ("/", "/workers/", "/workers/2", "/workers/2/photo.jpg", "/admin/worker-logins",
                "/reports/worker/2/slip/2026-10-01"):
        r = c.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"], url
    assert c.post("/workers/2/view-as").status_code == 302


def test_pages_attendance_and_details(app):
    c = app.test_client()
    _login(c, "690000001", "690000001")
    _activate(c, "3333")
    att = c.get("/my/attendance?month=2026-10").data.decode()
    assert "October 2026" in att and 'class="p-day c-HF' in att and "Half day" in att
    assert ">12<" in att                                                   # OT hours
    assert 'class="p-day c-A' in c.get("/my/attendance").data.decode()     # latest month by default
    det = c.get("/my/details").data.decode()
    assert "XXXX XXXX 3333" in det and "111122223333" not in det
    assert "XXXXXXXX9012" in det and "123456789012" not in det
    assert "100200300400" in det and "Haridwar" in det

    r = c.post("/my/details", data={"topic": "Date of birth", "message": "My DOB is 12-08-1996"})
    assert r.status_code == 302
    assert "With the office" in c.get("/my/details").data.decode()
    assert c.post("/my/details", data={"topic": "Bogus", "message": "x"}).status_code == 200
    con = _db(app)
    assert con.execute("SELECT COUNT(*) FROM worker_requests").fetchone()[0] == 1

    # the office sees it and marks it done
    page = app.admin.get("/admin/worker-logins").data.decode()
    assert "My DOB is 12-08-1996" in page
    rid = con.execute("SELECT id FROM worker_requests").fetchone()[0]
    app.admin.post(f"/admin/worker-requests/{rid}/done")
    assert "Corrected" in c.get("/my/details").data.decode()


def test_wage_slips_only_for_final_months(app):
    c = app.test_client()
    _login(c, "690000001", "690000001")
    _activate(c, "3333")
    page = c.get("/my/wage-slips").data.decode()
    assert "October 2026" in page and "November 2026: being prepared" in page
    pdf = c.get("/my/wage-slips/2026-10.pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF"
    assert c.get("/my/wage-slips/2026-11.pdf").status_code == 404
    assert "Net pay" in c.get("/my/").data.decode()


def test_admin_view_as_worker_is_read_only(app):
    admin = app.admin
    r = admin.post("/workers/1/view-as")
    assert r.headers["Location"].endswith("/my/")
    page = admin.get("/my/").data.decode()
    assert "Viewing as" in page and "Asha Devi" in page
    assert admin.get("/my/wage-slips/2026-10.pdf").data[:4] == b"%PDF"
    admin.post("/my/details", data={"topic": "Other", "message": "should not be saved"})
    admin.post("/my/password", data={"current": "x", "password": "newpass2026", "password2": "newpass2026"})
    con = _db(app)
    assert con.execute("SELECT COUNT(*) FROM worker_requests").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM worker_logins WHERE password_hash IS NOT NULL").fetchone()[0] == 0
    # leaving the view returns to the worker's profile, and the admin is still signed in
    r = admin.post("/my/logout")
    assert r.headers["Location"].endswith("/workers/1")
    assert admin.get("/workers/").status_code == 200
    assert admin.get("/my/").headers["Location"].endswith("/admin/worker-logins")
    assert "View as worker" in admin.get("/workers/1").data.decode()

    # an operator cannot use view-as
    con.execute("INSERT INTO users(username, full_name, password_hash, role) VALUES ('op', 'Op', ?, 'operator')",
                (__import__("werkzeug.security").security.generate_password_hash(PW),))
    con.commit()
    op = app.test_client()
    op.post("/login", data={"username": "op", "password": PW})
    assert op.post("/workers/1/view-as").status_code == 403


def test_reset_and_switch_off(app):
    c = app.test_client()
    _login(c, "690000001", "690000001")
    _activate(c, "3333")
    app.admin.post("/admin/worker-logins/1", data={"action": "reset"})
    c2 = app.test_client()
    assert _login(c2, "690000001", "690000001").headers["Location"].endswith("/my/activate")
    _activate(c2, "3333", "fresh2026x")
    app.admin.post("/admin/worker-logins/1", data={"action": "off"})
    assert c2.get("/my/").headers["Location"].endswith("/my/login")       # signed out at once
    assert "switched off" in _login(app.test_client(), "690000001", "fresh2026x").data.decode()
    app.admin.post("/admin/worker-logins/1", data={"action": "on"})
    assert _login(app.test_client(), "690000001", "fresh2026x").headers["Location"].endswith("/my/")
    page = app.admin.get("/admin/worker-logins?state=active").data.decode()
    assert "690000001" in page and "690000004" not in page


def test_workers_who_left(app):
    assert "access ended" in _login(app.test_client(), "690000004", "690000004").data.decode()
    assert _login(app.test_client(), "690000005", "690000005").headers["Location"].endswith("/my/activate")
    con = _db(app)
    con.execute("UPDATE settings SET value = '0' WHERE key = 'portal_exit_days'")
    con.commit()
    assert "access ended" in _login(app.test_client(), "690000005", "690000005").data.decode()


def test_wrong_attempts_are_blocked(app):
    c = app.test_client()
    for _ in range(5):
        _login(c, "690000001", "nope")
    r = _login(c, "690000001", "690000001")
    assert r.status_code == 429 and "Too many" in r.data.decode()
    reset_throttle()
