"""Salary payments: bank advices only for workers still to be paid, for locked months; Pending / In advice / Paid."""
import io
import json

import openpyxl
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
    con.execute("INSERT INTO clients(id, code, name) VALUES (1, 'KJS/01', 'Test Industries')")
    for wid, code, name, acc, ifsc in [(1, "690000001", "Asha Devi", "123456789012", "SBIN0001234"),
                                       (2, "690000002", "Ravi Kumar", "555566667777", "HDFC0000001"),
                                       (3, "690000003", "No Bank", None, None)]:
        con.execute("INSERT INTO workers(id, emp_id, code, name, client_id, doj, bank_account, ifsc) "
                    "VALUES (?,?,?,?,1,'2026-04-01',?,?)", (wid, f"KJS{wid:05d}", code, name, acc, ifsc))
        con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda) VALUES (?, '2026-04-01', 12000, 1000)",
                    (wid,))
        for month in ("2026-10-01", "2026-11-01"):
            con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (?,?,1,?)",
                        (wid, month, json.dumps(["P"] * 26 + ["WO"] * 4 + (["WO"] if month == "2026-10-01" else []))))
    con.commit()
    with app.test_request_context():
        lock_month(con, "2026-10-01", 1)          # October is final, November is not
    con.commit()
    con.close()
    admin = app.test_client()
    admin.get("/setup")
    admin.post("/setup", data={"username": "admin", "password": PW, "password2": PW,
                               "setup_code": (tmp_path / "setup-code.txt").read_text().strip()})
    admin.post("/select", data={"month": "2026-10", "client": "1"})
    app.admin = admin
    return app


def _db(app):
    return connect(app.config["DATABASE"])


def _rows(app, month="2026-10-01"):
    from app import salary_pay as sp
    with app.app_context():
        con = _db(app)
        return {r["worker_id"]: r for r in sp.rows(con, month, 1)}


def _advise(app, wids, pay_date="2026-11-05", **kw):
    d = {"wid": [str(w) for w in wids], "pay_date": pay_date, "month": "2026-10-01"}
    d.update(kw)
    return app.admin.post("/salary-payments/advice", data=d)


def _aid(r):
    return int(r.headers["Location"].rsplit("/", 1)[1])


def test_lists_net_pay_and_only_pending_workers(app):
    c = app.admin
    rows = _rows(app)
    assert all(r["status"] == "Pending" and r["due"] == r["net"] > 0 for r in rows.values())
    page = c.get("/salary-payments/?tab=advice").data.decode()
    assert "Asha Devi" in page and 'name="wid" value="1"' in page and 'name="wid" value="3"' not in page
    assert "No bank details" in page
    r = c.post("/salary-payments/advice", data={"wid": ["3"], "pay_date": "2026-11-05", "month": "2026-10-01"},
               follow_redirects=True)
    assert "no bank account" in r.data.decode()


def test_unlocked_month_cannot_go_to_the_bank(app):
    c = app.admin
    c.post("/select", data={"month": "2026-11"})
    page = c.get("/salary-payments/?tab=advice").data.decode()
    assert "is not locked" in page and 'name="wid"' not in page
    r = c.post("/salary-payments/advice", data={"wid": ["1"], "pay_date": "2026-12-05", "month": "2026-11-01"},
               follow_redirects=True)
    assert "lock the payroll" in r.data.decode()


def test_advice_paid_and_no_double_payment(app):
    c = app.admin
    net = _rows(app)[1]["net"]
    r = _advise(app, [1, 2], debit_account="0001112223", place="Haridwar")
    assert r.status_code == 302
    aid = _aid(r)
    rows = _rows(app)
    assert rows[1]["status"] == rows[2]["status"] == "In advice"
    assert 'name="wid" value="1"' not in c.get("/salary-payments/?tab=advice").data.decode()
    r = c.post("/salary-payments/advice", data={"wid": ["1"], "pay_date": "2026-11-06", "month": "2026-10-01"},
               follow_redirects=True)
    assert "cannot be paid again" in r.data.decode()                          # no second advice
    assert "open bank advice" in c.post("/salary-payments/worker/1/2026-10-01/payment",
                                        data={"amount": "100", "paid_on": "2026-11-05"},
                                        follow_redirects=True).data.decode()
    ws = openpyxl.load_workbook(io.BytesIO(c.get(f"/salary-payments/advice/{aid}.xlsx").data)).active
    assert ws.title == "5 NOV 26(OCT-26 SAL)"
    assert [x.value for x in ws[2]] == [net, "0001112223", "SBIN0001234", "123456789012", "10", "ASHA DEVI",
                                        "Haridwar", "SALARY", 1]
    # Ravi returned by the bank: back to pending; Asha paid and out of the list for good
    line = _db(app).execute("SELECT id FROM salary_advice_rows WHERE advice_id = ? AND worker_id = 1",
                            (aid,)).fetchone()[0]
    r = c.post(f"/salary-payments/advice/{aid}/paid", data={"line": [str(line)], "paid_on": "2026-11-06"},
               follow_redirects=True)
    assert "1 workers marked paid" in r.data.decode() and "1 not paid by the bank" in r.data.decode()
    rows = _rows(app)
    assert rows[1]["status"] == "Paid" and rows[1]["payments"][0]["paid_on"] == "2026-11-06"
    assert rows[2]["status"] == "Pending"
    page = c.get("/salary-payments/?tab=advice").data.decode()
    assert 'name="wid" value="1"' not in page and 'name="wid" value="2"' in page
    assert "already paid in full" in c.post("/salary-payments/worker/1/2026-10-01/payment",
                                            data={"amount": "100", "paid_on": "2026-11-07"},
                                            follow_redirects=True).data.decode()
    # the closed advice's file lists only who was paid
    ws = openpyxl.load_workbook(io.BytesIO(c.get(f"/salary-payments/advice/{aid}.xlsx").data)).active
    assert ws.max_row == 2
    # November is a separate month: Asha is pending there
    assert _rows(app, "2026-11-01")[1]["status"] == "Pending"


def test_cancel_cheque_and_admin_undo(app):
    c = app.admin
    aid = _aid(_advise(app, [2]))
    c.post(f"/salary-payments/advice/{aid}/cancel")
    assert _rows(app)[2]["status"] == "Pending"
    net = _rows(app)[3]["net"]
    r = c.post("/salary-payments/worker/3/2026-10-01/payment", data={"amount": str(net + 500), "paid_on": "2026-11-05",
                                                                     "mode": "Cash"}, follow_redirects=True)
    assert "more than the balance" in r.data.decode()
    c.post("/salary-payments/worker/3/2026-10-01/payment", data={"amount": "1000", "paid_on": "2026-11-05",
                                                                 "mode": "Cash"})
    r3 = _rows(app)[3]
    assert r3["status"] == "Part paid" and r3["balance"] == net - 1000
    c.post("/salary-payments/worker/3/2026-10-01/payment", data={"amount": str(net - 1000), "paid_on": "2026-11-06",
                                                                 "mode": "Cheque"})
    assert _rows(app)[3]["status"] == "Paid"
    pid = _db(app).execute("SELECT id FROM salary_payments WHERE worker_id = 3 ORDER BY id DESC").fetchone()[0]
    c.post(f"/salary-payments/payment/{pid}/delete")
    assert _rows(app)[3]["status"] == "Part paid"
    assert "Pay salaries" in c.get("/").data.decode()


def test_viewer_can_look_but_not_pay(app):
    c = app.admin
    c.post("/admin/users", data={"action": "add", "username": "clerk", "password": "Viewer#2026", "role": "viewer"})
    v = app.test_client()
    v.post("/login", data={"username": "clerk", "password": "Viewer#2026"})
    v.post("/select", data={"month": "2026-10", "client": "1"})
    assert v.get("/salary-payments/").status_code == 200
    assert v.get("/salary-payments/worker/1/2026-10-01").status_code == 200
    assert v.post("/salary-payments/advice", data={"wid": ["1"], "pay_date": "2026-11-05",
                                                   "month": "2026-10-01"}).status_code == 403
    assert v.post("/salary-payments/worker/1/2026-10-01/payment",
                  data={"amount": "1", "paid_on": "2026-11-05"}).status_code == 403
