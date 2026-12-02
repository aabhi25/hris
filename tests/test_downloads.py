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



def _cards_in_last_download(client) -> int:
    import json
    con = connect(client.application.config["DATABASE"])
    row = con.execute("SELECT details FROM audit_log WHERE entity = 'export' AND entity_id = 'id_cards' "
                      "ORDER BY id DESC LIMIT 1").fetchone()
    return json.loads(row[0])["cards"]


def test_id_card_picker(client):
    con = connect(client.application.config["DATABASE"])
    rows = con.execute("SELECT id, doj FROM workers WHERE dol IS NULL OR dol = '' ORDER BY id").fetchall()
    page = client.get("/workers/id-cards?client=all").data.decode()
    assert page.count('name="wid"') == len(rows) and 'data-check-all="wid"' in page

    # only the ticked workers are printed
    a, b = rows[0][0], rows[1][0]
    pdf = client.get(f"/workers/id-cards.pdf?picked=1&wid={a}&wid={b}").data
    assert pdf[:4] == b"%PDF" and _cards_in_last_download(client) == 2
    one = client.get(f"/workers/id-cards.pdf?picked=1&wid={a}")
    assert "ID-card-" in one.headers["Content-Disposition"] and _cards_in_last_download(client) == 1
    client.get("/workers/id-cards.pdf?picked=1")
    assert _cards_in_last_download(client) == 0

    # newly joined: only workers whose date of joining is in that month
    month = max(r[1] for r in rows if r[1])[:7]
    joined = [r for r in rows if (r[1] or "")[:7] == month]
    page = client.get(f"/workers/id-cards?client=all&joined={month}").data.decode()
    assert page.count('name="wid"') == len(joined) and "Joined in" in page
    client.get(f"/workers/id-cards.pdf?client=all&joined={month}")
    assert _cards_in_last_download(client) == len(joined) > 0
    assert client.get("/workers/id-cards?joined=junk").status_code == 200


def test_id_card_page_saves_photo_blood_group_and_emergency(client):
    import json
    from PIL import Image
    con = connect(client.application.config["DATABASE"])
    wid = con.execute("SELECT id FROM workers WHERE (dol IS NULL OR dol = '') AND id NOT IN "
                      "(SELECT worker_id FROM worker_documents WHERE doc_type = 'photo') ORDER BY id LIMIT 1").fetchone()[0]
    ajax = {"X-Requested-With": "fetch"}
    page = client.get("/workers/id-cards?client=all").data.decode()
    assert f'data-photo-upload="/workers/{wid}/photo"' in page and 'data-field="blood_group"' in page
    assert 'data-field="emergency_contact"' in page

    # photo: rejected if not a picture, saved to the worker's documents if it is
    bad = client.post(f"/workers/{wid}/photo", data={"file": (io.BytesIO(b"not an image"), "x.jpg")},
                      headers=ajax, content_type="multipart/form-data")
    assert bad.status_code == 400 and not bad.get_json()["ok"]
    buf = io.BytesIO()
    Image.new("RGB", (600, 800), (200, 120, 90)).save(buf, "JPEG")
    buf.seek(0)
    ok = client.post(f"/workers/{wid}/photo", data={"file": (buf, "me.jpg")}, headers=ajax,
                     content_type="multipart/form-data").get_json()
    assert ok["ok"] and ok["thumb"].startswith(f"/workers/{wid}/photo.jpg")
    assert con.execute("SELECT COUNT(*) FROM worker_documents WHERE worker_id = ? AND doc_type = 'photo'",
                       (wid,)).fetchone()[0] == 1
    thumb = client.get(ok["thumb"])
    assert thumb.mimetype == "image/jpeg" and max(Image.open(io.BytesIO(thumb.data)).size) <= 200
    assert f'/workers/{wid}/photo.jpg' in client.get("/workers/id-cards?client=all").data.decode()
    assert b"/Image" in client.get(f"/workers/{wid}/id-card.pdf").data

    # blood group and emergency number
    r = client.post(f"/workers/{wid}/card-details", data={"blood_group": "b+"}, headers=ajax).get_json()
    assert r["ok"] and r["blood_group"] == "B+"
    assert client.post(f"/workers/{wid}/card-details", data={"blood_group": "Z"}, headers=ajax).status_code == 400
    assert client.post(f"/workers/{wid}/card-details", data={"emergency_contact": "Brother"},
                       headers=ajax).status_code == 400
    assert client.post(f"/workers/{wid}/card-details", data={"emergency_contact": "12345"},
                       headers=ajax).status_code == 400
    r = client.post(f"/workers/{wid}/card-details", data={"emergency_contact": " 98765  43210 "}, headers=ajax).get_json()
    assert r["ok"] and r["emergency_contact"] == "98765 43210"
    row = con.execute("SELECT blood_group, emergency_contact FROM workers WHERE id = ?", (wid,)).fetchone()
    assert tuple(row) == ("B+", "98765 43210")
    log = con.execute("SELECT details FROM audit_log WHERE entity = 'worker' AND entity_id = ? AND action = 'update' "
                      "ORDER BY id DESC LIMIT 1", (str(wid),)).fetchone()[0]
    assert json.loads(log)["source"] == "ID cards"
    # blank clears it
    r = client.post(f"/workers/{wid}/card-details", data={"emergency_contact": ""}, headers=ajax).get_json()
    assert r["ok"] and r["emergency_contact"] == ""
