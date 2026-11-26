"""Security checks for running on the internet."""
import re

import pytest

from app import create_app
from app.security import password_problem, reset_throttle


@pytest.fixture()
def app(tmp_path):
    reset_throttle()
    return create_app(tmp_path, testing=True)


def _token(client, path="/login"):
    html = client.get(path).data.decode()
    m = re.search(r'name="(?:_csrf|csrf-token)"\s+(?:value|content)="([^"]+)"', html)
    assert m, "no CSRF token on page"
    return m.group(1)


def _setup(app, client):
    tok = _token(client, "/setup")
    code = (app.config["DATA_DIR"] and open(f"{app.config['DATA_DIR']}/setup-code.txt").read().strip())
    return client.post("/setup", data={"_csrf": tok, "setup_code": code, "username": "admin",
                                       "password": "Secret#2026", "password2": "Secret#2026"})


def test_setup_needs_code(app):
    c = app.test_client()
    tok = _token(c, "/setup")
    r = c.post("/setup", data={"_csrf": tok, "setup_code": "WRONG", "username": "admin",
                               "password": "Secret#2026", "password2": "Secret#2026"})
    assert b"setup code is wrong" in r.data
    assert _setup(app, c).status_code == 302
    # the code is used up and setup is closed
    assert c.get("/setup").status_code == 302


def test_post_without_token_is_refused(app):
    c = app.test_client()
    _setup(app, c)
    assert c.post("/select", data={"month": "2026-10-01"}).status_code == 400
    tok = _token(c, "/")
    assert c.post("/select", data={"month": "2026-10-01", "_csrf": tok}).status_code == 302
    assert c.post("/select", data={"month": "2026-10-01", "_csrf": "forged"}).status_code == 400


def test_login_throttling(app):
    c = app.test_client()
    _setup(app, c)
    c.post("/logout", data={"_csrf": _token(c, "/")})
    for _ in range(5):
        r = c.post("/login", data={"_csrf": _token(c), "username": "admin", "password": "wrong"})
        assert b"Wrong username or password" in r.data
    r = c.post("/login", data={"_csrf": _token(c), "username": "admin", "password": "Secret#2026"})
    assert r.status_code == 429 and b"Too many wrong attempts" in r.data
    reset_throttle()
    r = c.post("/login", data={"_csrf": _token(c), "username": "admin", "password": "Secret#2026"})
    assert r.status_code == 302


def test_idle_signout(app):
    c = app.test_client()
    _setup(app, c)
    assert c.get("/").status_code == 200
    with c.session_transaction() as s:
        s["_seen"] = s["_seen"] - 2 * 3600
    r = c.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_headers_and_logout(app):
    c = app.test_client()
    _setup(app, c)
    r = c.get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert c.get("/logout").status_code == 405          # sign-out only by the form button
    c.post("/logout", data={"_csrf": _token(c, "/")})
    assert c.get("/").status_code == 302


def test_https_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("KJS_HTTPS", "1")
    a = create_app(tmp_path, testing=True)
    assert a.config["SESSION_COOKIE_SECURE"] is True
    c = a.test_client()
    r = c.get("/setup", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "1.2.3.4"})
    assert "Strict-Transport-Security" in r.headers


@pytest.mark.parametrize("pw,ok", [("short1", False), ("allletters", False), ("12345678", False),
                                   ("admin2026x", False), ("Secret#2026", True), ("kjs payroll 9", True)])
def test_password_rules(pw, ok):
    assert (password_problem(pw, "admin") is None) == ok
