"""Acceptance test: the app must reproduce the workbook's payroll to the rupee.

Set KJS_WORKBOOK to the workbook path (defaults to data/source/KJS_Payroll_FY2026-27.xlsx).
"""
import os
import datetime as dt
from pathlib import Path

import openpyxl
import pytest

from app.db import connect, init_schema
from app.importer import import_workbook
from app.payroll import calculate, bill_for

ROOT = Path(__file__).resolve().parents[1]
WB = Path(os.environ.get("KJS_WORKBOOK", ROOT / "data/source/KJS_Payroll_FY2026-27.xlsx"))

pytestmark = pytest.mark.skipif(not WB.exists(), reason="workbook not available")

# Payroll Data column -> PayRow field
COLS = {"W": "total_days", "AA": "total_rate", "AB": "basic_earned", "AC": "vda_earned", "AD": "pf_wages",
        "AE": "ot_actual", "AF": "ot_paid_hours", "AG": "ot_amount", "AH": "gross", "AI": "pf", "AJ": "esi",
        "AK": "bus", "AL": "advance_recovery", "AM": "other_deduction", "AN": "total_deduction", "AO": "net",
        "AQ": "eps", "AR": "er_epf", "AS": "er_esi", "AT": "advance_opening", "AU": "advance_given",
        "AV": "advance_closing"}


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    db = tmp_path_factory.mktemp("db") / "t.db"
    con = connect(db)
    init_schema(con)
    report = import_workbook(con, str(WB), log=lambda *a: None)
    wb = openpyxl.load_workbook(WB, data_only=True, read_only=True)
    expected = {}
    pd = wb["Payroll Data"]
    hdr = None
    for i, row in enumerate(pd.iter_rows(min_row=4, max_row=2404, values_only=True)):
        if i == 0:
            hdr = row
            continue
        if row[3] != 1:
            continue
        month = row[1].date().isoformat()
        rec = {}
        for col, f in COLS.items():
            idx = openpyxl.utils.column_index_from_string(col) - 1
            rec[f] = row[idx] or 0
        expected[(month, str(row[2]))] = rec
    bills = {}
    for row in wb["Client Billing"].iter_rows(min_row=5, max_row=604, values_only=True):
        if row[3]:
            bills[(row[0], row[2].date().isoformat())] = row
    yield con, report, expected, bills
    con.close()


def test_import_counts(loaded):
    con, report, expected, _ = loaded
    assert report["workers"] == 78
    assert report["attendance"]["unknown"] == []
    assert report["attendance"]["ignored"] == []
    assert report["attendance"]["saved"] == sum(1 for k in expected)


@pytest.mark.parametrize("month", ["2026-09-01", "2026-10-01"])
def test_every_worker_matches(loaded, month):
    con, _, expected, _ = loaded
    rows = {p.code: p for p in calculate(con, month)}
    exp = {code: v for (m, code), v in expected.items() if m == month}
    assert set(rows) == set(exp)
    mismatches = []
    for code, e in exp.items():
        p = rows[code]
        for f, v in e.items():
            if abs((getattr(p, f) or 0) - v) > 0.001:
                mismatches.append((code, f, getattr(p, f), v))
    assert mismatches == []


@pytest.mark.parametrize("month,gross,net,invoice", [
    ("2026-09-01", 318407, 279271, 444576),
    ("2026-10-01", 566336, 493892, 794416),
])
def test_month_totals_and_invoice(loaded, month, gross, net, invoice):
    con, _, _, bills = loaded
    rows = calculate(con, month)
    assert sum(p.gross for p in rows) == gross
    assert sum(p.net for p in rows) == net
    client = dict(con.execute("SELECT * FROM clients WHERE code = 'KJS/01'").fetchone())
    b = bill_for(con, client, month, rows)
    assert b["total"] == invoice
    wbrow = bills[("KJS/01", month)]
    # D..R: qty, mandays, basic, vda, OT amt, OT hrs, wages, EPF, ESIC, service, taxable, CGST, SGST, IGST, total
    got = [b["qty"], b["mandays"], b["basic"], b["vda"], b["ot_amount"], b["ot_hours"], b["wages"], b["epf"],
           b["esic"], b["service"], b["taxable"], b["cgst"], b["sgst"], b["igst"], b["total"]]
    for g, w in zip(got, wbrow[3:18]):
        assert abs(g - (w or 0)) < 0.01
