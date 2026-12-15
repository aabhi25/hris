"""KJS's own staff: payroll like any company, but not a client and never billed."""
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
    con.execute("UPDATE settings SET value = 'Test Staffing Pvt. Ltd.' WHERE key = 'company_name'")
    con.execute("INSERT INTO clients(id, code, name, service_charge, gstin) "
                "VALUES (1, 'KJS/01', 'Test Industries', 350, '05ABCDE1234F1Z5')")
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
    admin.post("/select", data={"month": "2026-10", "client": "1"})
    app.admin = admin
    return app


def _db(app):
    return connect(app.config["DATABASE"])


def _main(r):
    """The page without the top bar (whose company picker lists every company)."""
    return r.data.decode().split("<main", 1)[1]


def _set_up(app):
    r = app.admin.post("/clients/own-staff", follow_redirects=True)
    assert "KJS own staff is set up" in r.data.decode()
    return _db(app).execute("SELECT * FROM clients WHERE internal = 1").fetchone()


def _add_staff(app, own_id):
    con = _db(app)
    con.execute("INSERT INTO workers(id, emp_id, name, client_id, doj) VALUES (2, 'KJS00002', 'Office Clerk', ?, "
                "'2026-04-01')", (own_id,))
    con.execute("INSERT INTO wage_rates(worker_id, effective_from, basic, vda) VALUES (2, '2026-04-01', 15600, 0)")
    con.execute("INSERT INTO attendance(worker_id, month, client_id, days) VALUES (2, '2026-10-01', ?, ?)",
                (own_id, json.dumps(["P"] * 26 + ["WO"] * 5)))
    con.commit()


def test_set_up_once_and_kept_out_of_the_client_list(app):
    c = app.admin
    page = c.get("/clients/").data.decode()
    assert "Set up KJS own staff" in page
    own = _set_up(app)
    assert (own["code"], own["name"], own["service_charge"]) == ("KJS/STAFF", "KJS own staff", 0)
    assert own["principal_employer"].startswith("Test Staffing Pvt. Ltd.")
    page = c.get("/clients/").data.decode()
    table = page.split("<tbody>")[1].split("</tbody>")[0]
    assert "Test Industries" in table and "KJS own staff" not in table          # not a client row
    assert "Not a client" in page and "Set up KJS own staff" not in page
    # a second set-up does not make another
    c.post("/clients/own-staff")
    assert _db(app).execute("SELECT COUNT(*) FROM clients WHERE internal = 1").fetchone()[0] == 1
    # its details page has no billing fields, and saving keeps it internal
    form = c.get(f"/clients/{own['id']}").data.decode()
    assert "never billed" in form and "Service charge" not in form and "GSTIN" not in form
    c.post(f"/clients/{own['id']}", data={"code": "KJS/STAFF", "name": "KJS office staff", "active": "1",
                                          "location": "Head office"})
    row = _db(app).execute("SELECT * FROM clients WHERE id = ?", (own["id"],)).fetchone()
    assert (row["name"], row["location"], row["internal"], row["service_charge"]) == \
        ("KJS office staff", "Head office", 1, 0)
    # the top bar lists it apart from the clients; a new session still starts on a client
    top = c.get("/").data.decode()
    assert '<optgroup label="KJS · not billed">' in top and "KJS office staff" in top
    other = app.test_client()
    other.post("/login", data={"username": "admin", "password": PW})
    assert 'value="1" selected' in other.get("/").data.decode()


def test_payroll_runs_but_nothing_is_billed(app):
    c = app.admin
    own = _set_up(app)
    _add_staff(app, own["id"])
    c.post("/select", data={"month": "2026-10", "client": str(own["id"])})
    page = c.get("/payroll/").data.decode()
    assert "Office Clerk" in page and "Asha Devi" not in page
    from app.payroll import month_rows
    rows = month_rows(_db(app), "2026-10-01", own["id"])
    assert len(rows) == 1 and rows[0].basic_earned == 15600
    assert c.post("/payroll/lock", data={}).status_code in (200, 302)
    # home: no invoice step for own staff
    home = c.get("/").data.decode()
    assert "Raise the invoice" not in home and "Invoice total" not in home and "Pay salaries" in home
    # billing: no invoice section, no invoice page or PDF, not in GST summary or hand-made bill companies
    bill = c.get("/billing/").data.decode()
    assert "KJS own staff are not billed" in bill and "KJS/STAFF" not in bill
    assert c.get(f"/billing/{own['id']}/2026-10-01").status_code == 404
    assert c.get(f"/billing/{own['id']}/2026-10-01/invoice.pdf").status_code == 404
    c.post("/select", data={"client": "all"})
    bill = _main(c.get("/billing/"))
    assert "Test Industries" in bill and "KJS own staff" not in bill
    assert "KJS own staff" not in _main(c.get("/billing/other/new"))
    # the client's invoice counts only the client's workers
    from app.payroll import bill_for
    con = _db(app)
    client = dict(con.execute("SELECT * FROM clients WHERE id = 1").fetchone())
    assert bill_for(con, client, "2026-10-01")["qty"] == 1
    # salary payments and the worker form know the staff
    c.post("/select", data={"client": str(own["id"])})
    assert "Office Clerk" in c.get("/salary-payments/").data.decode()
    form = _main(c.get("/workers/new"))
    assert form.index("Test Industries") < form.index("KJS own staff")


def test_older_database_gets_the_column(tmp_path):
    from app.db import init_schema, migrate
    con = connect(tmp_path / "x.db")
    init_schema(con)
    con.execute("ALTER TABLE clients DROP COLUMN internal")
    con.execute("UPDATE meta SET value = '10' WHERE key = 'schema_version'")
    con.commit()
    migrate(con)
    assert "internal" in {r["name"] for r in con.execute("PRAGMA table_info(clients)")}
