"""Bonus: the sheet's calculation, reading the bonus sheet, bank advices only for workers still to be paid."""
import datetime as dt
import io
import json

import openpyxl
import pytest

from app import create_app
from app.db import connect
from app.security import reset_throttle

PW = "Secret#2026"
MONTH_DATES = [dt.datetime(2025, 4, 25), dt.datetime(2025, 5, 26), dt.datetime(2025, 6, 27), dt.datetime(2025, 7, 25),
               dt.datetime(2025, 8, 26), dt.datetime(2025, 9, 27), dt.datetime(2025, 10, 25), dt.datetime(2025, 11, 26),
               dt.datetime(2025, 12, 27), dt.datetime(2026, 1, 28), dt.datetime(2026, 2, 25), dt.datetime(2026, 3, 30)]


def bonus_sheet(rows, title="ASS Bonus", paid_dates=(dt.datetime(2026, 11, 4), dt.datetime(2026, 11, 17))):
    """A workbook laid out like the bonus sheet: rows = (sr, code, name, father, desig, dept, rate, 12 days, pays)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    r2 = [None] * 6 + ["Wages"] + MONTH_DATES[:6] + ["TOTAL"] + MONTH_DATES[6:] + ["Total", "G.TOTAL", "WAGES",
                                                                                 "Bonus 8.33%", None, "Paid On"]
    r3 = ["SI. No.", "Employee's Code", "Name", "Father Name", "Designation", "Department", "Rate"] + ["Days"] * 6 + \
         ["DAYS"] + ["Days"] * 6 + ["Days", "DAYS", "Amount", "Amount", None] + list(paid_dates) + ["Extra paid"]
    ws.append([])
    ws.append(r2)
    ws.append(r3)
    for sr, code, name, father, desig, dept, rate, days, pays in rows:
        x = ws.max_row + 1
        line = [sr, code, name, father, desig, dept, rate] + days[:6] + [f"=SUM(H{x}:M{x})"] + days[6:] + \
               [f"=SUM(O{x}:T{x})", f"=N{x}+U{x}", f"=ROUND(G{x}/26*V{x},0.5)", f"=W{x}*8.33%", "Eligible"] + \
               [pays.get(d) for d in list(paid_dates) + ["extra"]]
        ws.append(line)
    ws.append([None] * 7)                                        # totals row: no code, no name -> end
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


ROWS = [
    # sr, code, name, father, designation, department, rate, days Apr..Mar, payments
    (1, 690000001, "ASHA DEVI", "RAM", "UnSkilled", "Production", 12500, [22, 8] + [0] * 10, {}),
    (2, 690000002, "RAVI KUMAR", "\xa0", "Skilled", "Production", 13365, [0, 13, 21.5] + [0] * 9, {}),
    (3, 690000003, "SUNIL", "MOHAN", "UnSkilled", "Production", 12500, [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 15.5],
     {dt.datetime(2026, 11, 4): 9430.6}),
    (4, 690000004, "NOT IN APP", "X", "UnSkilled", "Production", 12500, [25] * 6 + [0] * 6,
     {dt.datetime(2026, 11, 4): 6000, dt.datetime(2026, 11, 17): 6000}),
    (5, 690000005, "TOO FEW DAYS", "Y", "UnSkilled", "Production", 12500, [10, 9] + [0] * 10, {}),
]


@pytest.fixture()
def app(tmp_path):
    reset_throttle()
    app = create_app(tmp_path, testing=True)
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    con.execute("INSERT INTO clients(id, code, name) VALUES (1, 'KJS/01', 'Test Industries')")
    for wid, code, name, acc, ifsc in [(1, "690000001", "Asha Devi", "123456789012", "SBIN0001234"),
                                       (2, "690000002", "Ravi Kumar", "", ""),
                                       (3, "690000003", "Sunil", "998877665544", "HDFC0000001"),
                                       (5, "690000005", "Too Few Days", "111122223333", "SBIN0001234")]:
        con.execute("INSERT INTO workers(id, emp_id, code, name, client_id, doj, bank_account, ifsc, designation, "
                    "department) VALUES (?,?,?,?,1,'2025-04-01',?,?,'UNSKILLED','Production')",
                    (wid, f"KJS{wid:05d}", code, name, acc or None, ifsc or None))
        con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda) VALUES (?, '2025-04-01', 12500, 518)",
                    (wid,))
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


def _import(app, data=None, **form):
    d = {"source": "excel", "fy": "2025", "client_id": "1", "bonus_rate": "8.33", "min_days": "30", "name": ""}
    d.update(form)
    d["file"] = (io.BytesIO(data or bonus_sheet(ROWS)), "bonus.xlsx")
    return app.admin.post("/bonus/new", data=d, content_type="multipart/form-data")


def _rows(app, rid=1):
    from app import bonus as bn
    con = _db(app)
    reg = bn.get_register(con, rid)
    return {r["code"]: r for r in bn.rows_with_status(con, reg)}


def test_calculation_matches_the_sheet():
    from app.bonus import calc
    reg = dict(bonus_rate=0.0833, min_days=30)
    r = calc(dict(rate=12500, days=json.dumps([22, 8] + [0] * 10)), reg)
    assert (r["total_days"], r["wages"], r["bonus"], r["due"]) == (30, 14423, 1201.4359, 1201)
    r = calc(dict(rate=14093, days=[20] * 12 + [0], eligible=None), dict(bonus_rate=0.0833, min_days=30))
    assert r["wages"] == 130089 and r["due"] == 10836                  # 14093/26*240 = 130089.23; x 8.33% = 10836.41
    r = calc(dict(rate=12500, days=[10, 9] + [0] * 10), reg)
    assert not r["eligible"] and r["due"] == 0 and r["wages"] == 9135   # under 30 days
    assert calc(dict(rate=12500, days=[10, 9] + [0] * 10, eligible="yes"), reg)["due"] == xround_bonus(9135)
    assert calc(dict(rate=12500, days=[22, 8] + [0] * 10, eligible="no"), reg)["due"] == 0
    assert calc(dict(rate=13365, days=[0, 13, 21.5] + [0] * 9), reg)["wages"] == 17734   # 34.5 days, skilled


def xround_bonus(w):
    from app.util import xround
    return xround(w * 0.0833)


def test_reading_the_bonus_sheet_with_payments_already_made(app):
    r = _import(app)
    assert r.status_code == 302
    page = app.admin.get(r.headers["Location"], follow_redirects=True).data.decode()
    assert "5 workers read" in page and "4 matched" in page and "3 payments" in page
    con = _db(app)
    reg = con.execute("SELECT * FROM bonus_registers").fetchone()
    assert (reg["name"], reg["fy"], reg["client_id"]) == ("ASS", 2025, 1)
    rows = _rows(app)
    assert rows["690000001"]["status"] == "Pending" and rows["690000001"]["due"] == 1201
    assert rows["690000003"]["status"] == "Paid"                    # 9430.60 paid for 9431: paise do not count
    nia = rows["690000004"]
    assert nia["worker_id"] is None and nia["due"] == 6007 and nia["paid"] == 12000 and nia["excess"] == 5993
    assert rows["690000005"]["status"] == "Not eligible"
    assert rows["690000002"]["father_name"] is None                 # the sheet's non-breaking space
    # the same sheet again is skipped, not doubled
    _import(app)
    assert con.execute("SELECT COUNT(*) FROM bonus_registers").fetchone()[0] == 1


def test_bank_advice_only_for_pending_and_no_double_payment(app):
    _import(app)
    c = app.admin
    page = c.get("/bonus/1?tab=advice").data.decode()
    assert "ASHA DEVI" in page and "SUNIL" not in page and "TOO FEW DAYS" not in page and "NOT IN APP" not in page
    assert "No bank details" in page                                # Ravi Kumar has none: cannot be ticked
    rows = _rows(app)
    asha, ravi, sunil = rows["690000001"]["id"], rows["690000002"]["id"], rows["690000003"]["id"]
    # paid or no bank details: refused
    r = c.post("/bonus/1/advice", data={"rid": [str(sunil)], "pay_date": "2026-12-01"}, follow_redirects=True)
    assert "cannot be paid again" in r.data.decode()
    r = c.post("/bonus/1/advice", data={"rid": [str(ravi)], "pay_date": "2026-12-01"}, follow_redirects=True)
    assert "no bank account" in r.data.decode()
    r = c.post("/bonus/1/advice", data={"rid": [str(asha)], "pay_date": "2026-12-01", "debit_account": "0001112223",
                                        "place": "Haridwar"})
    assert r.status_code == 302 and "/bonus/advice/" in r.headers["Location"]
    aid = int(r.headers["Location"].rsplit("/", 1)[1])
    assert _rows(app)["690000001"]["status"] == "In advice"
    assert "ASHA DEVI" not in c.get("/bonus/1?tab=advice").data.decode()          # out of the pending list
    r = c.post("/bonus/1/advice", data={"rid": [str(asha)], "pay_date": "2026-12-02"}, follow_redirects=True)
    assert "cannot be paid again" in r.data.decode()                               # no second advice
    assert "open bank advice" in c.post(f"/bonus/row/{asha}/payment", data={"amount": "1201", "paid_on": "2026-12-01"},
                                        follow_redirects=True).data.decode()
    # the bank file, in the bank's format
    x = c.get(f"/bonus/advice/{aid}.xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(x.data)).active
    assert ws.title == "1 DEC 26(ASS)"
    assert [c.value for c in ws[1]] == ["AMOUNT", "DEBIT A/C", "IFSC CODE", "BENIFICIARY BANK A/C NO", "TYPE",
                                        "NAME OF THE BENEFICIARIES", "PLACE", "SCHEME", "SR NO"]
    assert [c.value for c in ws[2]] == [1201, "0001112223", "SBIN0001234", "123456789012", "10", "ASHA DEVI",
                                        "Haridwar", "BONUS", 1]
    # the bank pays: marked paid, stays out of the list
    c.post(f"/bonus/advice/{aid}/paid", data={"line": [str(l) for l in _line_ids(app, aid)], "paid_on": "2026-12-03"})
    r = _rows(app)["690000001"]
    assert r["status"] == "Paid" and r["paid"] == 1201 and r["payments"][0]["paid_on"] == "2026-12-03"
    assert "ASHA DEVI" not in c.get("/bonus/1?tab=advice").data.decode()
    r = c.post(f"/bonus/row/{asha}/payment", data={"amount": "1201", "paid_on": "2026-12-05"}, follow_redirects=True)
    assert "already paid in full" in r.data.decode() and _rows(app)["690000001"]["paid"] == 1201


def _line_ids(app, aid):
    return [r[0] for r in _db(app).execute("SELECT id FROM bonus_advice_rows WHERE advice_id = ?", (aid,))]


def test_returned_and_cancelled_go_back_to_pending(app):
    _import(app)
    c = app.admin
    con = _db(app)
    con.execute("UPDATE workers SET bank_account = '555566667777', ifsc = 'SBIN0001234' WHERE id = 2")
    con.commit()
    rows = _rows(app)
    ids = [rows["690000001"]["id"], rows["690000002"]["id"]]
    r = c.post("/bonus/1/advice", data={"rid": [str(i) for i in ids], "pay_date": "2026-12-01"})
    aid = int(r.headers["Location"].rsplit("/", 1)[1])
    first = _db(app).execute("SELECT id FROM bonus_advice_rows WHERE advice_id = ? AND row_id = ?",
                             (aid, ids[0])).fetchone()[0]
    c.post(f"/bonus/advice/{aid}/paid", data={"line": [str(first)]})      # Ravi returned by the bank
    rows = _rows(app)
    assert rows["690000001"]["status"] == "Paid" and rows["690000002"]["status"] == "Pending"
    assert "RAVI KUMAR" in c.get("/bonus/1?tab=advice").data.decode()
    r = c.post("/bonus/1/advice", data={"rid": [str(ids[1])], "pay_date": "2026-12-08"})
    aid2 = int(r.headers["Location"].rsplit("/", 1)[1])
    c.post(f"/bonus/advice/{aid2}/cancel")
    assert _rows(app)["690000002"]["status"] == "Pending"
    # the closed advice's file lists only who was paid
    ws = openpyxl.load_workbook(io.BytesIO(c.get(f"/bonus/advice/{aid}.xlsx").data)).active
    assert ws.max_row == 2 and ws["F2"].value == "ASHA DEVI"


def test_register_download_keeps_the_sheet_layout(app):
    _import(app)
    x = app.admin.get("/bonus/1/register.xlsx")
    wb = openpyxl.load_workbook(io.BytesIO(x.data))
    ws = wb.active
    assert ws["B3"].value == "Employee's Code" and ws["H3"].value == "Days" and ws["N2"].value == "TOTAL"
    assert ws["W4"].value == "=ROUND(G4/26*V4,0)" and ws["X4"].value == "=W4*8.33%" and ws["V4"].value == "=N4+U4"
    assert ws["H2"].value.month == 4 and ws["T2"].value.month == 3
    heads = [c.value for c in ws[3]]
    assert dt.datetime(2026, 11, 4) in heads and "Extra / no date" not in heads
    wv = openpyxl.load_workbook(io.BytesIO(x.data), data_only=True).active
    assert wv["W4"].value == 14423 and wv["C4"].value == "ASHA DEVI"


def test_from_payroll_and_by_hand(app):
    c = app.admin
    con = _db(app)
    for month, days in (("2026-04-01", ["P"] * 26 + ["WO"] * 4), ("2026-05-01", ["P"] * 20 + ["A"] * 11)):
        con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (1, ?, 1, ?)",
                    (month, json.dumps(days)))
    con.commit()
    r = c.post("/bonus/new", data={"source": "payroll", "fy": "2026", "client_id": "1", "name": "Main",
                                   "bonus_rate": "8.33", "min_days": "30"})
    assert r.status_code == 302
    rid = int(r.headers["Location"].rstrip("/").rsplit("/", 1)[1])
    rows = _rows(app, rid)
    assert list(rows) == ["690000001"]
    a = rows["690000001"]
    assert a["days"][:2] == [26, 20] and a["rate"] == 12500 and a["eligible"]
    # add someone by hand who is not in the app, then fill in days and bank
    r = c.post(f"/bonus/{rid}/rows", data={"code": "777", "name": "Old Worker"})
    row_id = int(r.headers["Location"].rsplit("/", 1)[1])
    form = {f"d{i}": "0" for i in range(12)}
    form.update(d0="25", d1="25", rate="12500", name="Old Worker", bank_account="12345678901", ifsc="sbin0001234")
    c.post(f"/bonus/row/{row_id}", data=form)
    rows = _rows(app, rid)
    assert rows["777"]["due"] == 2002 and rows["777"]["has_bank"] and rows["777"]["bank_ifsc"] == "SBIN0001234"
    assert "IFSC does not look right" in c.post(f"/bonus/row/{row_id}", data=dict(form, ifsc="XX"),
                                                follow_redirects=True).data.decode()
    # more payroll later: only months with payroll are replaced
    con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (1, '2026-06-01', 1, ?)",
                (json.dumps(["P"] * 10 + ["A"] * 20),))
    con.commit()
    c.post(f"/bonus/{rid}/refresh")
    assert _rows(app, rid)["690000001"]["days"][:3] == [26, 20, 10]
    assert _rows(app, rid)["777"]["days"][:2] == [25, 25]


def test_cheque_payment_and_admin_undo(app):
    _import(app)
    c = app.admin
    rid = _rows(app)["690000001"]["id"]
    r = c.post(f"/bonus/row/{rid}/payment", data={"amount": "1201", "paid_on": "2026-12-01", "mode": "Cheque",
                                                  "note": "Chq 123"}, follow_redirects=True)
    assert "Payment recorded" in r.data.decode()
    assert _rows(app)["690000001"]["status"] == "Paid"
    pid = _db(app).execute("SELECT id FROM bonus_payments WHERE row_id = ?", (rid,)).fetchone()[0]
    c.post(f"/bonus/payment/{pid}/delete")
    assert _rows(app)["690000001"]["status"] == "Pending"


def test_viewer_can_look_but_not_pay(app):
    _import(app)
    c = app.admin
    c.post("/admin/users", data={"action": "add", "username": "clerk", "password": "Viewer#2026", "role": "viewer"})
    v = app.test_client()
    v.post("/login", data={"username": "clerk", "password": "Viewer#2026"})
    assert v.get("/bonus/").status_code == 200 and v.get("/bonus/1").status_code == 200
    assert v.get("/bonus/1/register.xlsx").status_code == 200
    rid = _rows(app)["690000001"]["id"]
    assert v.post("/bonus/1/advice", data={"rid": [str(rid)], "pay_date": "2026-12-01"}).status_code == 403
    assert v.post(f"/bonus/row/{rid}/payment", data={"amount": "1", "paid_on": "2026-12-01"}).status_code == 403
    assert v.post(f"/bonus/row/{rid}", data={"rate": "1"}).status_code == 403
    assert v.get("/bonus/new").status_code == 403


def test_bad_file_and_delete(app):
    c = app.admin
    r = c.post("/bonus/new", data={"source": "excel", "fy": "2025", "file": (io.BytesIO(b"not excel"), "x.xlsx")},
               content_type="multipart/form-data")
    assert r.status_code == 400 and "No bonus sheet found" in r.data.decode()
    _import(app)
    rid = _rows(app)["690000001"]["id"]
    c.post("/bonus/1/advice", data={"rid": [str(rid)], "pay_date": "2026-12-01"})
    assert "cannot be deleted" in c.post("/bonus/1/delete", follow_redirects=True).data.decode()


def test_bank_details_pasted_from_excel(app):
    _import(app)
    c = app.admin
    text = "Employee's Code\tA/c\tIFSC\n690000002\t5555 6666 7777\tsbin0001234\n123\t999\tHDFC0000001\n690000005\tbad\tbad\n"
    r = c.post("/bonus/1/bank-details", data={"text": text}, follow_redirects=True).data.decode()
    assert "saved for 1 workers" in r and "Not in this register: 123" in r and "no valid IFSC" in r
    rv = _rows(app)["690000002"]
    assert rv["has_bank"] and rv["account"] == "555566667777" and rv["bank_ifsc"] == "SBIN0001234"
    assert 'value="' + str(rv["id"]) + '"' in c.get("/bonus/1?tab=advice").data.decode()   # now tickable
