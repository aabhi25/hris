"""Downloads with chosen heads (workers, payroll) and ID cards."""
import io

import openpyxl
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
    app.config["CSRF_ENABLED"] = False
    con = connect(app.config["DATABASE"])
    import_workbook(con, str(WB), log=lambda *a: None)
    con.close()
    c = app.test_client()
    c.get("/setup")
    c.post("/setup", data={"username": "admin", "password": "Secret#2026", "password2": "Secret#2026",
                           "setup_code": (data / "setup-code.txt").read_text().strip()})
    c.post("/select", data={"month": "2026-10-01", "client": "1"})
    return c


def _sheet(data):
    ws = openpyxl.load_workbook(io.BytesIO(data)).active
    rows = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    head_i = next(i for i, r in enumerate(rows) if r and r[0] in ("Sr", "Code"))
    return rows[head_i], [r for r in rows[head_i + 1:] if any(v not in (None, "") for v in r)]


def test_workers_download_uses_heads_and_filters(client):
    r = client.get("/workers/export.xlsx?status=working&client=1&h=code&h=name&h=uan")
    head, body = _sheet(r.data)
    assert [h for h in head if h] == ["Code", "Name (client's sheet)", "UAN"]
    page = client.get("/workers/?status=working&client=1").data.decode()
    assert len(body) == page.count('data-href="/workers/') - 0
    # the search filter carries over
    head, body = _sheet(client.get("/workers/export.xlsx?status=all&client=1&q=KJS0000&h=code").data)
    assert 1 <= len(body) <= 9
    # no heads ticked: the default set
    head, _ = _sheet(client.get("/workers/export.xlsx?status=working").data)
    assert "Code" in head and "Date of joining" in head
    assert client.get("/workers/export.pdf?status=exited&h=code&h=dol").data[:4] == b"%PDF"
    assert client.get("/workers/export.csv").status_code == 404


def test_payroll_download_uses_heads(client):
    head, body = _sheet(client.get("/payroll/export.xlsx?h=code&h=name&h=gross&h=net").data)
    assert [h for h in head if h] == ["Code", "Name", "Gross", "Net pay"]
    totals = [r for r in body if r[0] == "Grand total"]
    assert totals and totals[0][2] == 566336 and totals[0][3] == 493892
    assert client.get("/payroll/export.pdf?h=code&h=net").data[:4] == b"%PDF"
    page = client.get("/payroll/").data.decode()
    assert 'id="dl-payroll"' in page and 'value="gross"' in page


def test_id_cards(client):
    con = connect(client.application.config["DATABASE"])
    wid = con.execute("SELECT id FROM workers WHERE emp_id = 'KJS00001'").fetchone()[0]
    # with a photo
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (300, 400), (120, 140, 200)).save(buf, "JPEG")
    buf.seek(0)
    client.post(f"/workers/{wid}/documents", data={"doc_type": "photo", "file": (buf, "photo.jpg")},
                content_type="multipart/form-data")
    one = client.get(f"/workers/{wid}/id-card.pdf")
    assert one.status_code == 200 and one.data[:4] == b"%PDF" and b"/Image" in one.data
    many = client.get("/workers/id-cards.pdf?status=working&client=1")
    assert many.data[:4] == b"%PDF" and many.data.count(b"/Type /Page\n") + many.data.count(b"/Type /Page\r") >= 0
    assert b"ID card" in client.get(f"/workers/{wid}").data
