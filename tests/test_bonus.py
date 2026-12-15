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
    assert "open bank advice" in c.post(f"/bonus/row/{asha}/payment", data={"amount": "1201", "paid_on": "2026-12-01",
                                                                          "mode": "Cheque"},
                                        follow_redirects=True).data.decode()
    # the bank file, in the bank's format
    x = c.get(f"/bonus/advice/{aid}.xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(x.data)).active
    assert ws.title == "1 DEC 26(ASS)"
    assert [c.value for c in ws[1]] == ["AMOUNT", "DEBIT A/C", "IFSC CODE", "BENIFICIARY BANK A/C NO", "TYPE",
                                        "NAME OF THE BENEFICIARIES", "PLACE", "SCHEME", "SR NO"]
    assert [c.value for c in ws[2]] == [1201, "0001112223", "SBIN0001234", "123456789012", "10", "ASHA DEVI",
                                        "Haridwar", "BONUS", 1]
    # the advice alone pays nobody; a bank payment cannot be typed in by hand either
    assert _rows(app)["690000001"]["paid"] == 0
    r = c.post(f"/bonus/row/{asha}/payment", data={"amount": "1201", "paid_on": "2026-12-01", "mode": "Bank"},
               follow_redirects=True)
    assert "uploading the bank" in r.data.decode() and _rows(app)["690000001"]["paid"] == 0
    # the bank confirms: the same file uploaded back marks her paid, and she stays out of the list
    uid = _confirm(app, x.data, "2026-12-03")
    r = _rows(app)["690000001"]
    assert r["status"] == "Paid" and r["paid"] == 1201 and r["payments"][0]["paid_on"] == "2026-12-03"
    assert _db(app).execute("SELECT status FROM bonus_advices WHERE id = ?", (aid,)).fetchone()[0] == "Paid"
    assert _db(app).execute("SELECT upload_id FROM bonus_payments WHERE row_id = ?", (asha,)).fetchone()[0] == uid
    assert "ASHA DEVI" not in c.get("/bonus/1?tab=advice").data.decode()
    r = c.post(f"/bonus/row/{asha}/payment", data={"amount": "1201", "paid_on": "2026-12-05", "mode": "Cash"},
               follow_redirects=True)
    assert "already paid in full" in r.data.decode() and _rows(app)["690000001"]["paid"] == 1201


def _upload(app, data, name="bank.xlsx", client=None):
    return (client or app.admin).post("/bonus/1/upload", data={"file": (io.BytesIO(data), name)},
                                      content_type="multipart/form-data")


def _confirm(app, data, paid_on):
    """Upload a confirmed bank sheet and apply it; returns the upload id."""
    r = _upload(app, data)
    assert r.status_code == 302 and "/bonus/upload/" in r.headers["Location"], r.data
    uid = int(r.headers["Location"].rsplit("/", 1)[1])
    app.admin.post(f"/bonus/upload/{uid}/apply", data={"paid_on": paid_on})
    return uid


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
    # the bank paid Asha only: her line alone comes back in the confirmed sheet
    wb = openpyxl.load_workbook(io.BytesIO(c.get(f"/bonus/advice/{aid}.xlsx").data))
    wb.active.delete_rows(3)
    buf = io.BytesIO()
    wb.save(buf)
    uid = _confirm(app, buf.getvalue(), "2026-12-02")
    up = _db(app).execute("SELECT * FROM bonus_uploads WHERE id = ?", (uid,)).fetchone()
    assert (up["status"], up["paid_n"], up["returned_n"]) == ("Applied", 1, 1)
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


# ---------------------------------------------------------------- bank confirmation upload

HEADS = ["AMOUNT", "DEBIT A/C", "IFSC CODE", "BENIFICIARY BANK A/C NO", "TYPE", "NAME OF THE BENEFICIARIES", "PLACE",
         "SCHEME", "SR NO"]


def advice_sheet(lines, title="10 DEc 26", code=False):
    """Like the bank file sent to the bank: lines = (amount, ifsc, account, name, sr[, code]); a SUM row at the end."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    ws.append(HEADS + (["EMP CODE"] if code else []))
    for ln in lines:
        amount, ifsc, acc, name, sr = ln[:5]
        ws.append([amount, "0001112223", ifsc, acc, "10", name, "Site", "SALARY", sr] + ([ln[5]] if code else []))
    ws.append([f"=SUM(A2:A{len(lines) + 1})"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _setup_banks(app):
    con = _db(app)
    con.execute("UPDATE workers SET bank_account = '0012300000001', ifsc = 'BARB0TESTXX' WHERE id = 2")   # Ravi
    con.commit()


def test_confirmation_upload_reviews_before_marking_paid(app):
    _import(app)
    _setup_banks(app)
    c = app.admin
    data = advice_sheet([
        (1201, "SBIN0001234", "123456789012", "Asha Devi", 1),          # ready
        (500, "SBIN0000001", "40404040404", "Stranger", 9),             # no such account
        (9431, "HDFC0000001", "998877665544", "SUNIL", 3),              # already paid
        (1000, "SBIN0001234", "111122223333", "Too Few Days", 5),       # not eligible
        (1477, "BARB0TESTXX", "0012300000001", "RAVI KUMAR", 2),        # the same account twice
        (1477, "BARB0TESTXX", "0012300000001", "RAVI KUMAR", 2),
    ])
    r = _upload(app, data, "bank_advice_10_Dec_26.xlsx")
    uid = int(r.headers["Location"].rsplit("/", 1)[1])
    page = c.get(f"/bonus/upload/{uid}").data.decode()
    assert "Waiting for review" in page and "Ready to mark paid · 1" in page and "Problems · 5" in page
    assert "No worker in this register has account 40404040404" in page
    assert "Already paid" in page and "Not counted again" in page
    assert "not eligible for bonus" in page and "on rows 6, 7 of the sheet" in page
    assert 'value="2026-12-10"' in page                       # the date in the sheet's name
    # nothing is paid until the review is confirmed
    rows = _rows(app)
    assert rows["690000001"]["paid"] == 0 and rows["690000002"]["paid"] == 0
    r = c.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-10"}, follow_redirects=True).data.decode()
    assert "1 worker marked paid, ₹1,201" in r and "5 lines were not marked paid" in r
    rows = _rows(app)
    assert rows["690000001"]["status"] == "Paid" and rows["690000002"]["status"] == "Pending"
    assert rows["690000003"]["paid"] == 9430.6                # not paid twice
    up = _db(app).execute("SELECT * FROM bonus_uploads WHERE id = ?", (uid,)).fetchone()
    assert (up["status"], up["lines_n"], up["total"], up["paid_n"], up["paid_amount"], up["problems_n"]) == \
        ("Applied", 6, 15086, 1, 1201, 5)
    assert up["sheet"] == "10 DEc 26" and up["sheet_date"] == "2026-12-10"
    # the history, the review report and the file as uploaded
    hist = c.get("/bonus/1?tab=confirm").data.decode()
    assert "bank_advice_10_Dec_26.xlsx" in hist and "15,086" in hist and "Applied" in hist
    ws = openpyxl.load_workbook(io.BytesIO(c.get(f"/bonus/upload/{uid}/report.xlsx").data)).active
    results = [ws.cell(row=i, column=10).value for i in range(4, 10)]
    assert results == ["Marked paid", "No matching worker", "Already paid", "Not eligible", "Duplicate in the sheet",
                       "Duplicate in the sheet"]
    assert c.get(f"/bonus/upload/{uid}/file").data == data
    # applying twice is refused; the same file again finds Asha already paid
    assert "already been dealt with" in c.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-10"},
                                               follow_redirects=True).data.decode()
    r = _upload(app, data)
    uid2 = int(r.headers["Location"].rsplit("/", 1)[1])
    page = c.get(f"/bonus/upload/{uid2}").data.decode()
    assert "This same file was already uploaded" in page and "Ready to mark paid · 0" in page
    assert "No line in this sheet can be marked paid" in c.post(f"/bonus/upload/{uid2}/apply",
                                                                data={"paid_on": "2026-12-10"},
                                                                follow_redirects=True).data.decode()
    assert _rows(app)["690000001"]["paid"] == 1201


def test_confirmation_matching_by_code_and_account(app):
    _import(app)
    _setup_banks(app)
    c = app.admin
    data = advice_sheet([
        (1000, "SBIN0001234", 123456789012, "A DEVI", 1, 690000001),      # account as a number; part payment
        (1477, "BARB0OTHER1", 12300000001, "Ravi", 2, "KJS00002"),       # leading zero lost; KJS ID; IFSC differs
        (500, "SBIN0001234", "111122223333", "X", 5, 690000003),          # code is Sunil, account is someone else's
        (50, "HDFC0000001", "", "NOT IN APP", 4, 690000004),             # code only: already overpaid
    ], code=True)
    uid = int(_upload(app, data).headers["Location"].rsplit("/", 1)[1])
    page = c.get(f"/bonus/upload/{uid}").data.decode()
    assert "Ready to mark paid · 2" in page and "Need a look · 2" in page and "Problems · 2" in page
    assert "Part payment: ₹201 will still be due" in page
    assert "IFSC in the sheet is BARB0OTHER1" in page and "Name in the sheet is" not in page
    assert "Code 690000003 is SUNIL, but account 111122223333 is TOO FEW DAYS" in page
    c.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-11"})
    rows = _rows(app)
    assert rows["690000001"]["status"] == "Part paid" and rows["690000001"]["balance"] == 201
    assert rows["690000002"]["status"] == "Paid" and rows["690000002"]["payments"][0]["mode"] == "Bank"
    # the balance can go in the next advice; more than the balance is refused
    assert 'name="rid" value="' + str(rows["690000001"]["id"]) + '"' in c.get("/bonus/1?tab=advice").data.decode()
    uid = int(_upload(app, advice_sheet([(500, "SBIN0001234", "123456789012", "ASHA DEVI", 1)])).headers["Location"]
              .rsplit("/", 1)[1])
    assert "more than the ₹201 still due" in c.get(f"/bonus/upload/{uid}").data.decode()
    # the same account on two workers: SR NO tells them apart
    con = _db(app)
    con.execute("UPDATE bonus_rows SET bank_account = '123456789012', ifsc = 'SBIN0001234' WHERE code = '690000004'")
    con.commit()
    uid = int(_upload(app, advice_sheet([(201, "SBIN0001234", "123456789012", "ASHA DEVI", 1)]))
              .headers["Location"].rsplit("/", 1)[1])
    assert "Ready to mark paid · 1" in c.get(f"/bonus/upload/{uid}").data.decode()
    uid = int(_upload(app, advice_sheet([(201, "SBIN0001234", "123456789012", "SOMEONE", "")]))
              .headers["Location"].rsplit("/", 1)[1])
    assert "belongs to ASHA DEVI, NOT IN APP" in c.get(f"/bonus/upload/{uid}").data.decode()


def test_confirmation_discard_viewer_and_bad_files(app):
    _import(app)
    c = app.admin
    r = c.post("/bonus/1/upload", data={"file": (io.BytesIO(b"not excel"), "x.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "could not be read" in r.data.decode()
    r = c.post("/bonus/1/upload", data={"file": (io.BytesIO(bonus_sheet(ROWS)), "x.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "No bank advice sheet found" in r.data.decode()
    data = advice_sheet([(1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1),
                         (1477, "SBIN0001234", "70707070707", "Ravi Kumar", 2)])
    uid = int(_upload(app, data).headers["Location"].rsplit("/", 1)[1])
    assert "RAVI KUMAR (SI 2) has no bank account recorded" in c.get(f"/bonus/upload/{uid}").data.decode()
    c.post(f"/bonus/upload/{uid}/discard")
    assert _rows(app)["690000001"]["paid"] == 0
    page = c.get(f"/bonus/upload/{uid}").data.decode()
    assert "Discarded" in page and "has no bank account recorded" in page and "Not applied" in page
    assert "Discarded" in c.get("/bonus/1?tab=confirm").data.decode()
    assert "cannot be deleted" not in c.post("/bonus/1/delete", follow_redirects=True).data.decode()   # nothing applied
    # a viewer sees the history but cannot upload or apply
    _import(app)
    uid = int(_upload(app, data).headers["Location"].rsplit("/", 1)[1])
    c.post("/admin/users", data={"action": "add", "username": "clerk", "password": "Viewer#2026", "role": "viewer"})
    v = app.test_client()
    v.post("/login", data={"username": "clerk", "password": "Viewer#2026"})
    assert v.get(f"/bonus/upload/{uid}").status_code == 200
    assert _upload(app, data, client=v).status_code == 403
    assert v.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-10"}).status_code == 403
    assert v.post(f"/bonus/upload/{uid}/discard").status_code == 403
    c.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-10"})
    assert "cannot be deleted" in c.post("/bonus/1/delete", follow_redirects=True).data.decode()   # ids are reused


def test_database_from_before_uploads_gets_the_column(tmp_path):
    from app.db import init_schema, migrate
    con = connect(tmp_path / "x.db")
    init_schema(con)
    con.execute("ALTER TABLE bonus_payments DROP COLUMN upload_id")
    con.execute("UPDATE meta SET value = '9' WHERE key = 'schema_version'")
    con.commit()
    migrate(con)
    assert "upload_id" in {r["name"] for r in con.execute("PRAGMA table_info(bonus_payments)")}


def test_problem_lines_stay_in_the_advice_until_corrected(app):
    _import(app)
    _setup_banks(app)
    c = app.admin
    rows = _rows(app)
    asha, ravi = rows["690000001"]["id"], rows["690000002"]["id"]
    r = c.post("/bonus/1/advice", data={"rid": [str(asha), str(ravi)], "pay_date": "2026-12-01"})
    aid = int(r.headers["Location"].rsplit("/", 1)[1])
    # the sheet has Asha twice (a mistake) and not Ravi (the bank did not pay him)
    bad = advice_sheet([(1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1),
                        (1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1)])
    uid = int(_upload(app, bad).headers["Location"].rsplit("/", 1)[1])
    assert "Ready to mark paid · 0" in c.get(f"/bonus/upload/{uid}").data.decode()     # nothing to apply
    c.post(f"/bonus/upload/{uid}/discard")
    # a sheet with Ravi paid and Asha twice: Ravi paid, Asha held in the advice, nobody back to pending
    mixed = advice_sheet([(1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1),
                          (1477, "BARB0TESTXX", "0012300000001", "RAVI KUMAR", 2),
                          (1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1)])
    uid = int(_upload(app, mixed).headers["Location"].rsplit("/", 1)[1])
    page = c.get(f"/bonus/upload/{uid}").data.decode()
    assert "1 with a problem in this sheet" in page and "ASHA DEVI" in page
    r = c.post(f"/bonus/upload/{uid}/apply", data={"paid_on": "2026-12-02"}, follow_redirects=True).data.decode()
    assert "1 worker marked paid" in r and "stay in the advice until a corrected sheet" in r
    rows = _rows(app)
    assert rows["690000002"]["status"] == "Paid" and rows["690000001"]["status"] == "In advice"
    assert _db(app).execute("SELECT status FROM bonus_advices WHERE id = ?", (aid,)).fetchone()[0] == "Open"
    assert 'name="rid" value="' + str(asha) + '"' not in c.get("/bonus/1?tab=advice").data.decode()   # not twice
    # the corrected sheet closes the advice
    _confirm(app, advice_sheet([(1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1)]), "2026-12-02")
    assert _rows(app)["690000001"]["status"] == "Paid"
    assert _db(app).execute("SELECT status FROM bonus_advices WHERE id = ?", (aid,)).fetchone()[0] == "Paid"
    assert "(₹2,678 paid)" in c.get(f"/bonus/advice/{aid}").data.decode()


def test_cancelling_a_part_confirmed_advice_keeps_the_paid(app):
    _import(app)
    _setup_banks(app)
    c = app.admin
    rows = _rows(app)
    asha, ravi = rows["690000001"]["id"], rows["690000002"]["id"]
    aid = int(c.post("/bonus/1/advice", data={"rid": [str(asha), str(ravi)], "pay_date": "2026-12-01"})
              .headers["Location"].rsplit("/", 1)[1])
    _confirm(app, advice_sheet([(1477, "BARB0TESTXX", "0012300000001", "RAVI KUMAR", 2),
                                (1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1),
                                (1201, "SBIN0001234", "123456789012", "ASHA DEVI", 1)]), "2026-12-02")
    c.post(f"/bonus/advice/{aid}/cancel")
    rows = _rows(app)
    assert rows["690000002"]["status"] == "Paid" and rows["690000001"]["status"] == "Pending"
    out = dict(_db(app).execute("SELECT row_id, outcome FROM bonus_advice_rows WHERE advice_id = ?", (aid,)).fetchall())
    assert out == {asha: "returned", ravi: "paid"}
