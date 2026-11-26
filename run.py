"""Run KJS HRMS.

On the server this is started by systemd (see deploy/). For development:

    python run.py --data ./data                     http://127.0.0.1:8765
    python run.py --data ./data --import FILE.xlsx  import the Excel workbook into an empty database
    python run.py --data ./data --setup-code        show the one-time code for creating the first admin
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import create_app, default_data_dir, __version__  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="KJS HRMS")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", help="data folder (default: $KJS_DATA_DIR or ./data)")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--import", dest="workbook", help="import the Excel payroll workbook, then exit")
    ap.add_argument("--setup-code", action="store_true", help="print the one-time setup code, then exit")
    args = ap.parse_args()

    data_dir = Path(args.data) if args.data else default_data_dir()

    if args.setup_code:
        import secrets
        from app.db import connect
        app = create_app(data_dir, testing=True)
        con = connect(app.config["DATABASE"])
        if con.execute("SELECT 1 FROM users").fetchone():
            print("An administrator already exists; no setup code is needed.")
            return
        code_file = data_dir / "setup-code.txt"
        if not code_file.exists():
            code_file.write_text(secrets.token_hex(4).upper() + "\n")
        print(code_file.read_text().strip())
        return

    if args.workbook:
        from app.db import connect
        from app.importer import import_workbook
        app = create_app(data_dir, testing=True)
        con = connect(app.config["DATABASE"])
        if con.execute("SELECT 1 FROM workers").fetchone():
            sys.exit("The database already has workers. Import is only for a new, empty database.")
        report = import_workbook(con, args.workbook)
        con.close()
        print(f"Imported {report['workers']} workers, {report['attendance']['saved']} attendance rows, "
              f"{report['overtime']['saved']} OT rows, {report['ledger']['saved']} deductions, "
              f"{report['invoices']} invoices.")
        return

    app = create_app(data_dir)
    print(f"KJS HRMS {__version__} on http://{args.host}:{args.port}/  (data: {data_dir.resolve()})", flush=True)
    from waitress import serve
    serve(app, host=args.host, port=args.port, threads=args.threads, ident="KJS HRMS",
          max_request_body_size=30 * 1024 * 1024)


if __name__ == "__main__":
    main()
