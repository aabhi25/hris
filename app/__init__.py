"""KJS HRMS: web-based payroll, compliance and billing app."""
from __future__ import annotations

import datetime as dt
import os
import secrets
import threading
import time
from pathlib import Path

from flask import Flask, g
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db as dbm
from . import security

__version__ = "1.10.0"


def _env_flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def default_data_dir() -> Path:
    """KJS_DATA_DIR if set (the server uses /var/lib/kjs-hrms), else ./data next to the app."""
    env = os.environ.get("KJS_DATA_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data"


def create_app(data_dir: str | os.PathLike | None = None, testing: bool = False) -> Flask:
    data_dir = Path(data_dir or default_data_dir())
    for sub in ("", "documents", "backups", "tmp"):
        (data_dir / sub).mkdir(parents=True, exist_ok=True)

    app = Flask(__name__)
    key_file = data_dir / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        try:
            key_file.chmod(0o600)
        except OSError:
            pass
    behind_https = _env_flag("KJS_HTTPS")
    app.config.update(
        SECRET_KEY=key_file.read_text().strip(),
        DATABASE=str(data_dir / "kjs-hrms.db"),
        DATA_DIR=str(data_dir),
        DOCS_DIR=str(data_dir / "documents"),
        TMP_DIR=str(data_dir / "tmp"),
        BACKUP_DIR=str(data_dir / "backups"),
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        TESTING=testing,
        SESSION_COOKIE_NAME="kjs_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=behind_https,
        PERMANENT_SESSION_LIFETIME=dt.timedelta(hours=12),
        IDLE_MINUTES=int(os.environ.get("KJS_IDLE_MINUTES", "60")),
        CSRF_ENABLED=True,
    )
    if behind_https:
        # Caddy on the same server terminates HTTPS and forwards the request.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    con = dbm.connect(app.config["DATABASE"])
    dbm.init_schema(con)
    con.close()

    app.teardown_appcontext(dbm.close_db)
    app.jinja_env.globals["csrf_token"] = security.csrf_token
    app.jinja_env.globals["app_version"] = __version__
    app.after_request(security.security_headers)

    from . import filters
    filters.register(app)

    from .views import (core, workers, clients, attendance, ledger, payrun, reports, billing, admin, registrations,
                        portal, bonus, salary)
    for bp in (core.bp, workers.bp, clients.bp, attendance.bp, ledger.bp, payrun.bp, reports.bp,
               billing.bp, admin.bp, registrations.bp, portal.bp, bonus.bp, salary.bp):
        app.register_blueprint(bp)

    if not testing:
        _start_backup_thread(app)
    return app


def _start_backup_thread(app: Flask) -> None:
    """Back up the database at start-up and then once a day."""

    def loop():
        while True:
            try:
                con = dbm.connect(app.config["DATABASE"])
                keep = int(dbm.get_settings(con).get("backup_keep") or 30)
                con.close()
                dest = Path(app.config["BACKUP_DIR"])
                last = sorted(dest.glob("kjs-hrms_*.db"))
                if not last or time.time() - last[-1].stat().st_mtime > 20 * 3600:
                    dbm.backup(app.config["DATABASE"], dest, keep)
            except Exception as exc:  # never let backup failures stop the app
                app.logger.warning("Backup failed: %s", exc)
            time.sleep(3600)

    threading.Thread(target=loop, daemon=True, name="backup").start()
