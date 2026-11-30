"""The workbook import runs in the background and reports progress and time left."""
import time

import pytest

from app import create_app
from tests.test_workbook_match import WB

pytestmark = pytest.mark.skipif(not WB.exists(), reason="workbook not available")


@pytest.fixture()
def admin(tmp_path):
    app = create_app(tmp_path, testing=True)
    app.config["CSRF_ENABLED"] = False
    c = app.test_client()
    c.get("/setup")
    code = (tmp_path / "setup-code.txt").read_text().strip()
    c.post("/setup", data={"username": "admin", "password": "Secret#2026", "password2": "Secret#2026",
                           "setup_code": code})
    return c


def test_background_import_with_progress(admin):
    with open(WB, "rb") as f:
        r = admin.post("/admin/import-workbook", data={"file": (f, "KJS.xlsx")},
                       headers={"X-Requested-With": "fetch"}, content_type="multipart/form-data")
    assert r.status_code == 200
    status_url = r.get_json()["status_url"]
    seen = []
    for _ in range(600):
        s = admin.get(status_url).get_json()
        seen.append(s)
        if s["state"] != "running":
            break
        time.sleep(0.05)
    assert seen[-1]["state"] == "done", seen[-1]
    assert seen[-1]["fraction"] == 1.0
    assert all(0 <= s["fraction"] <= 1 for s in seen)
    page = admin.get(seen[-1]["done_url"], follow_redirects=True).data.decode()
    assert "Workbook imported in" in page and "78" in page
    # a second import is refused: the database now has workers
    with open(WB, "rb") as f:
        r = admin.post("/admin/import-workbook", data={"file": (f, "KJS.xlsx")},
                       headers={"X-Requested-With": "fetch"}, content_type="multipart/form-data")
    assert r.status_code == 400 and "already has workers" in r.get_json()["error"]


def test_bad_file_reports_error(admin, tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a workbook")
    with open(bad, "rb") as f:
        r = admin.post("/admin/import-workbook", data={"file": (f, "bad.xlsx")},
                       headers={"X-Requested-With": "fetch"}, content_type="multipart/form-data")
    url = r.get_json()["status_url"]
    for _ in range(600):
        s = admin.get(url).get_json()
        if s["state"] != "running":
            break
        time.sleep(0.05)
    assert s["state"] == "error" and s["error"]
    assert admin.get("/admin/import-workbook/status/nope").status_code == 404
