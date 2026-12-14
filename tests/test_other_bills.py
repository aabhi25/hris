"""Bills made by hand (not from payroll): form, GST split, shared numbering, PDF, GST summary."""
import json

import pytest

from app import create_app
from app.db import connect
from app.security import reset_throttle

PW = "Secret#2026"


@pytest.fixture()
def app(tmp_path):
    reset_throttle()
    app = create_app(tmp_path, testing=True)
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    con.execute("UPDATE settings SET value = '5' WHERE key = 'state_code'")
    con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('state_code', '5')")
    con.execute("INSERT INTO clients(id, code, name, bill_to_name, bill_to_line1, gstin, state_code, location) "
                "VALUES (1, 'KJS/01', 'Test Industries', 'Test Industries Ltd', 'Plot 1, Sector 2', "
                "'05ABCDE1234F1Z5', 5, 'Haridwar')")
    con.execute("INSERT INTO workers(id, emp_id, code, name, client_id, doj) "
                "VALUES (1, 'KJS00001', '690000001', 'Asha Devi', 1, '2026-04-01')")
    con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda) VALUES (1, '2026-04-01', 12000, 1000)")
    con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (1, '2026-10-01', 1, ?)",
                (json.dumps(["P"] * 31),))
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


def _bill(**kw):
    d = {"client_id": "", "bill_to_name": "Some Buyer", "bill_to_address": "Street 1\nCity",
         "bill_to_gstin": "", "bill_to_state_code": "", "invoice_no": "", "invoice_date": "2026-11-20",
         "po_no": "", "po_date": "", "gst_rate": "0.18", "status": "Draft", "notes": "",
         "tds": "", "payment_date": "", "amount_received": "",
         "l_desc": ["Recruitment fee", "Uniforms", ""], "l_sac": ["998512", "", ""], "l_qty": ["", "10", ""],
         "l_unit": ["", "Nos", ""], "l_rate": ["", "450.50", ""], "l_amount": ["5000", "1", ""]}
    d.update(kw)
    return d


def _new(app, **kw):
    r = app.admin.post("/billing/other/new", data=_bill(**kw))
    assert r.status_code == 302, r.data.decode()[:2000]
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def test_create_bill_lines_and_intra_state_gst(app):
    c = app.admin
    page = c.get("/billing/other/new").data.decode()
    assert "Test Industries Ltd" in page and "KJS/2026-27/1" in page      # prefilled client, next number
    bid = _new(app)
    con = _db(app)
    lines = con.execute("SELECT * FROM other_bill_lines WHERE bill_id = ? ORDER BY sort", (bid,)).fetchall()
    assert [(x["description"], x["amount"]) for x in lines] == [("Recruitment fee", 5000), ("Uniforms", 4505)]
    page = c.get(f"/billing/other/{bid}").data.decode()
    assert "9,505.00" in page and "855.45" in page                          # taxable; CGST = SGST = 9% each
    assert "11,216" in page                                                  # 9505 + 1710.90, rounded
    listing = c.get("/billing/").data.decode()
    assert "Other bills" in listing and "Some Buyer" in listing and "New bill" in listing


def test_other_state_gets_igst(app):
    from app.other_bills import totals
    con = _db(app)
    settings = {"state_code": "5"}
    lines = [{"amount": 1000}]
    assert totals({"gst_rate": 0.18, "bill_to_gstin": "09ABCDE1234F1Z5"}, lines, settings)["igst"] == 180
    t = totals({"gst_rate": 0.18, "bill_to_gstin": "05ABCDE1234F1Z5"}, lines, settings)
    assert t["cgst"] == t["sgst"] == 90 and t["igst"] == 0
    assert totals({"gst_rate": 0.18, "bill_to_state_code": "07"}, lines, settings)["igst"] == 180
    assert totals({"gst_rate": 0.18}, lines, settings)["cgst"] == 90           # no state: within the state
    assert totals({"gst_rate": 0.0}, lines, settings)["total"] == 1000
    con.close()


def test_numbers_shared_with_payroll_invoices(app):
    c = app.admin
    c.post("/billing/1/2026-10-01", data={"invoice_no": "KJS/2026-27/7", "invoice_date": "2026-10-31",
                                          "status": "Sent"})
    assert "KJS/2026-27/8" in c.get("/billing/other/new").data.decode()
    r = c.post("/billing/other/new", data=_bill(invoice_no="KJS/2026-27/7"))
    assert r.status_code == 400 and "already used" in r.data.decode()
    bid = _new(app, invoice_no="KJS/2026-27/8", status="Sent")
    assert "KJS/2026-27/9" in c.get("/billing/1/2026-10-01").data.decode()
    r = c.post("/billing/1/2026-10-01", data={"invoice_no": "KJS/2026-27/8", "invoice_date": "2026-10-31"},
               follow_redirects=True)
    assert "already used" in r.data.decode()
    # saving the same bill again keeps its own number
    assert c.post(f"/billing/other/{bid}", data=_bill(invoice_no="KJS/2026-27/8")).status_code == 302


def test_validation_problems(app):
    c = app.admin
    r = c.post("/billing/other/new", data=_bill(bill_to_name=" ", l_desc=[""], l_qty=[""], l_rate=[""],
                                                l_amount=[""], l_sac=[""], l_unit=[""]))
    page = r.data.decode()
    assert r.status_code == 400 and "Enter who the bill is for" in page and "Add at least one line" in page
    r = c.post("/billing/other/new", data=_bill(bill_to_gstin="12345", invoice_no="X/1", invoice_date="",
                                                gst_rate="0.33", l_amount=["", "1"], l_desc=["Fee", "Uniforms"]))
    page = r.data.decode()
    assert r.status_code == 400
    for msg in ("GSTIN does not look right", "Choose a GST rate", "needs an invoice date", "Line 1: enter an amount"):
        assert msg in page
    assert _db(app).execute("SELECT COUNT(*) FROM other_bills").fetchone()[0] == 0


def test_pdfs_render(app):
    c = app.admin
    bid = _new(app, invoice_no="KJS/2026-27/1", bill_to_gstin="09ABCDE1234F1Z5", notes="For November",
               client_id="1")
    r = c.get(f"/billing/other/{bid}/invoice.pdf")
    assert r.status_code == 200 and r.data[:4] == b"%PDF" and "KJS-2026-27-1" in r.headers["Content-Disposition"]
    draft = _new(app)
    assert c.get(f"/billing/other/{draft}/invoice.pdf").data[:4] == b"%PDF"
    r = c.get("/billing/1/2026-10-01/invoice.pdf")                  # payroll invoice still renders
    assert r.status_code == 200 and r.data[:4] == b"%PDF"


def test_only_drafts_can_be_deleted(app):
    c = app.admin
    numbered = _new(app, invoice_no="KJS/2026-27/1")
    draft = _new(app)
    assert "cannot be deleted" in c.post(f"/billing/other/{numbered}/delete", follow_redirects=True).data.decode()
    c.post(f"/billing/other/{draft}/delete")
    con = _db(app)
    assert [r[0] for r in con.execute("SELECT id FROM other_bills")] == [numbered]
    assert con.execute("SELECT COUNT(*) FROM other_bill_lines WHERE bill_id = ?", (draft,)).fetchone()[0] == 0


def test_gst_summary_counts_numbered_bills(app):
    c = app.admin
    _new(app, invoice_no="KJS/2026-27/1", invoice_date="2026-11-20", status="Sent")
    _new(app, invoice_no="KJS/2026-27/2", invoice_date="2026-11-21", status="Cancelled")
    _new(app)                                                         # draft: not counted
    r = c.get("/billing/gst?format=xlsx")
    assert r.status_code == 200
    from openpyxl import load_workbook
    import io
    ws = load_workbook(io.BytesIO(r.data)).active
    rows = {row[0]: row for row in ws.iter_rows(min_row=2, values_only=True)}
    nov = next(v for k, v in rows.items() if k and str(k).startswith("Nov"))
    assert nov[1] == 1 and nov[2] == 9505 and nov[7] == 11216


def test_viewer_cannot_change_bills(app):
    c = app.admin
    bid = _new(app)
    c.post("/admin/users", data={"action": "add", "username": "clerk", "password": "Viewer#2026", "role": "viewer"})
    v = app.test_client()
    v.post("/login", data={"username": "clerk", "password": "Viewer#2026"})
    page = v.get(f"/billing/other/{bid}").data.decode()
    assert "Save bill" not in page and "disabled" in page
    assert v.post(f"/billing/other/{bid}", data=_bill(bill_to_name="Changed")).status_code == 403
    assert v.get("/billing/other/new").status_code == 403
    assert v.post(f"/billing/other/{bid}/delete").status_code == 403
    assert _db(app).execute("SELECT bill_to_name FROM other_bills").fetchone()[0] == "Some Buyer"
