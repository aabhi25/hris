"""Excel and PDF output."""
from __future__ import annotations

import io

import xlsxwriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A3, A4, landscape, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table as RLTable,
                                TableStyle)

from .util import fmt_date, inr, parse_date, rupees_in_words, month_label, worker_code

# ---------------------------------------------------------------- fonts (Poppins, SIL Open Font License)
from pathlib import Path as _Path
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.fonts import addMapping

_FONT_DIR = _Path(__file__).with_name("fonts")
try:
    for _name, _file in (("Poppins", "Poppins-Regular.ttf"), ("Poppins-Medium", "Poppins-Medium.ttf"),
                         ("Poppins-SemiBold", "Poppins-SemiBold.ttf"), ("Poppins-Bold", "Poppins-Bold.ttf")):
        pdfmetrics.registerFont(TTFont(_name, str(_FONT_DIR / _file)))
    addMapping("Poppins", 0, 0, "Poppins")
    addMapping("Poppins", 1, 0, "Poppins-SemiBold")
    addMapping("Poppins", 0, 1, "Poppins")
    addMapping("Poppins", 1, 1, "Poppins-SemiBold")
    FONT, FONT_B = "Poppins", "Poppins-SemiBold"
except Exception:  # fonts missing: fall back to the built-in PDF font
    FONT, FONT_B = "Helvetica", "Helvetica-Bold"

INK = colors.HexColor("#1f2937")
GRID = colors.HexColor("#b8bdc9")
BAND = colors.HexColor("#f4f5fa")
HEAD = colors.HexColor("#e9ebfb")


def _fmt(v, kind):
    if v in (None, ""):
        return ""
    if kind == "date":
        return fmt_date(v)
    if kind in ("num", "int"):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return str(v)
        return inr(f, 0 if f.is_integer() else 2)
    if kind in ("days", "hours"):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return str(v)
        return str(int(f)) if f.is_integer() else f"{f:g}"
    return str(v)


# ---------------------------------------------------------------- Excel

def table_xlsx(t) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(t.key[:30])
    title = wb.add_format({"bold": True, "font_size": 13})
    sub = wb.add_format({"italic": True, "font_color": "#555555"})
    hdr = wb.add_format({"bold": True, "bg_color": "#DBE4F0", "border": 1, "text_wrap": True, "valign": "top"})
    grp = wb.add_format({"bold": True, "bg_color": "#EEF2F7"})
    tot = wb.add_format({"bold": True, "top": 1, "num_format": "#,##0.##"})
    num = wb.add_format({"num_format": "#,##0.##"})
    dfmt = wb.add_format({"num_format": "dd-mm-yyyy"})
    txt = wb.add_format({"num_format": "@"})
    r = 0
    ws.write(r, 0, t.title, title)
    r += 1
    if t.form_ref:
        ws.write(r, 0, t.form_ref, sub)
        r += 1
    for label, value in t.header_lines:
        ws.write(r, 0, label, wb.add_format({"bold": True}))
        ws.write(r, 2, value)
        r += 1
    r += 1
    for j, c in enumerate(t.columns):
        ws.write(r, j, c.label, hdr)
        ws.set_column(j, j, max(6, min(40, c.width * 11)))
    ws.set_row(r, 32)
    head_row = r
    r += 1
    for g in t.groups:
        if g.title:
            ws.write(r, 0, g.title, grp)
            r += 1
        for row in g.rows:
            for j, c in enumerate(t.columns):
                v = row.get(c.key)
                if v in (None, ""):
                    continue
                if c.kind == "date":
                    d = parse_date(v)
                    if d:
                        ws.write_datetime(r, j, __import__("datetime").datetime(d.year, d.month, d.day), dfmt)
                elif c.kind in ("num", "int", "days", "hours") and isinstance(v, (int, float)):
                    ws.write_number(r, j, v, num)
                elif c.kind == "code":
                    ws.write_string(r, j, str(v), txt)
                else:
                    ws.write(r, j, v)
            r += 1
        if g.total and len(t.groups) > 1:
            ws.write(r, 0, "Total", tot)
            for j, c in enumerate(t.columns):
                if c.key in g.total:
                    ws.write_number(r, j, g.total[c.key], tot)
            r += 2
    if t.grand_total:
        ws.write(r, 0, "Grand total", tot)
        for j, c in enumerate(t.columns):
            if c.key in t.grand_total:
                ws.write_number(r, j, t.grand_total[c.key], tot)
        r += 1
    if t.footer:
        ws.write(r + 1, 0, t.footer, sub)
    ws.freeze_panes(head_row + 1, 3 if len(t.columns) > 8 else 0)
    ws.autofilter(head_row, 0, head_row, len(t.columns) - 1)
    ws.set_landscape()
    ws.fit_to_pages(1, 0)
    ws.repeat_rows(head_row)
    wb.close()
    return buf.getvalue()


def rows_xlsx(sheet: str, headers: list[str], rows: list[list]) -> bytes:
    """Plain export: one header row and data rows (used for portal templates)."""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(sheet[:30])
    hdr = wb.add_format({"bold": True})
    txt = wb.add_format({"num_format": "@"})
    for j, h in enumerate(headers):
        ws.write(0, j, h, hdr)
        ws.set_column(j, j, max(10, len(h) + 2))
    for i, row in enumerate(rows, 1):
        for j, v in enumerate(row):
            if isinstance(v, str):
                ws.write_string(i, j, v, txt)
            elif v is not None:
                ws.write(i, j, v)
    wb.close()
    return buf.getvalue()


# ---------------------------------------------------------------- PDF helpers

def _styles(size=8):
    return dict(
        title=ParagraphStyle("t", fontName=FONT_B, fontSize=13, leading=16, textColor=INK, alignment=TA_CENTER),
        sub=ParagraphStyle("s", fontName=FONT, fontSize=8.5, leading=11, textColor=INK, alignment=TA_CENTER),
        label=ParagraphStyle("l", fontName=FONT_B, fontSize=size, leading=size + 2.5, textColor=INK),
        body=ParagraphStyle("b", fontName=FONT, fontSize=size, leading=size + 2.5, textColor=INK),
        cell=ParagraphStyle("c", fontName=FONT, fontSize=size, leading=size + 1.6, textColor=INK),
        head=ParagraphStyle("h", fontName=FONT_B, fontSize=size, leading=size + 1.6, textColor=INK,
                            alignment=TA_CENTER),
        right=ParagraphStyle("r", fontName=FONT, fontSize=size, leading=size + 1.6, textColor=INK, alignment=TA_RIGHT),
        small=ParagraphStyle("sm", fontName=FONT, fontSize=7, leading=9, textColor=colors.HexColor("#4b5563")),
    )


def _esc(s):
    return (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _footer(company):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7)
        canvas.setFillColor(colors.HexColor("#6b7280"))
        w, _h = doc.pagesize
        canvas.drawString(doc.leftMargin, 8 * mm, company or "")
        canvas.drawRightString(w - doc.rightMargin, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()
    return draw


def _doc(buf, pagesize, title):
    return SimpleDocTemplate(buf, pagesize=pagesize, leftMargin=10 * mm, rightMargin=10 * mm, topMargin=10 * mm,
                             bottomMargin=14 * mm, title=title, author="KJS HRMS")


# ---------------------------------------------------------------- PDF: generic table

def table_pdf(t, company="") -> bytes:
    buf = io.BytesIO()
    base = A3 if t.page == "A3" else A4
    size = landscape(base) if t.landscape else portrait(base)
    doc = _doc(buf, size, t.title)
    st = _styles(t.font_size)
    story = [Paragraph(_esc(t.title.upper()), st["title"])]
    if t.form_ref:
        story.append(Paragraph(_esc(t.form_ref), st["sub"]))
    story.append(Spacer(1, 3 * mm))
    if t.header_lines:
        hl = [[Paragraph(_esc(a), st["label"]), Paragraph(_esc(b), st["body"])] for a, b in t.header_lines]
        ht = RLTable(hl, colWidths=[55 * mm, doc.width - 55 * mm])
        ht.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                                ("TOPPADDING", (0, 0), (-1, -1), 1)]))
        story += [ht, Spacer(1, 3 * mm)]

    total_w = sum(c.width for c in t.columns)
    widths = [doc.width * c.width / total_w for c in t.columns]
    numeric = {i for i, c in enumerate(t.columns) if c.kind in ("num", "int", "days", "hours")}
    data = [[Paragraph(_esc(c.label), st["head"]) for c in t.columns]]
    styles = [("GRID", (0, 0), (-1, -1), 0.35, GRID), ("BACKGROUND", (0, 0), (-1, 0), HEAD),
              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("FONTSIZE", (0, 0), (-1, -1), t.font_size), ("FONTNAME", (0, 0), (-1, -1), FONT),
              ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
              ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]

    def cells(row, bold=False):
        out = []
        for i, c in enumerate(t.columns):
            txt = _esc(_fmt(row.get(c.key), c.kind))
            if bold and txt:
                txt = f"<b>{txt}</b>"
            out.append(Paragraph(txt, st["right"] if i in numeric else st["cell"]))
        return out

    for g in t.groups:
        if g.title:
            data.append([Paragraph(f"<b>{_esc(g.title)}</b>", st["cell"])] + [""] * (len(t.columns) - 1))
            n = len(data) - 1
            styles += [("SPAN", (0, n), (-1, n)), ("BACKGROUND", (0, n), (-1, n), BAND)]
        for row in g.rows:
            data.append(cells(row))
        if g.total and len(t.groups) > 1:
            label = {t.columns[1].key: "Total"} if len(t.columns) > 1 else {}
            data.append(cells({**g.total, **label}, bold=True))
    if t.grand_total:
        label = {t.columns[1].key: "Grand total"} if len(t.columns) > 1 else {}
        data.append(cells({**t.grand_total, **label}, bold=True))
        styles.append(("BACKGROUND", (0, len(data) - 1), (-1, len(data) - 1), HEAD))
    tbl = RLTable(data, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle(styles))
    story.append(tbl)
    if t.footer:
        story += [Spacer(1, 3 * mm), Paragraph(_esc(t.footer), st["small"])]
    if t.signature_line:
        sig = RLTable([["Signature of contractor / authorised signatory",
                        "Certified by principal employer / representative"]],
                      colWidths=[doc.width / 2] * 2)
        sig.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("FONTSIZE", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 28),
                                 ("ALIGN", (1, 0), (1, 0), "RIGHT")]))
        story.append(sig)
    doc.build(story, onFirstPage=_footer(company), onLaterPages=_footer(company))
    return buf.getvalue()


# ---------------------------------------------------------------- PDF: wage slips

def _kv_table(rows, widths, st, header_bg=False):
    tbl = RLTable(rows, colWidths=widths)
    style = [("GRID", (0, 0), (-1, -1), 0.35, GRID), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
             ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
             ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
    tbl.setStyle(TableStyle(style))
    return tbl


def wage_slips_pdf(rows, settings, clients, pay_date=None, rates=None) -> bytes:
    """Two wage slips per A4 page (Form XIX / V / XVI)."""
    buf = io.BytesIO()
    doc = _doc(buf, A4, "Wage slips")
    st = _styles(7.4)
    W = doc.width
    story = []
    tight = TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1.1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.1)])
    slip_title = ParagraphStyle("st", parent=st["title"], fontSize=11, leading=13)
    slip_sub = ParagraphStyle("ss", parent=st["sub"], fontSize=7, leading=9)
    for i, p in enumerate(rows):
        c = clients.get(p.client_id) or {}
        L, B, R = st["label"], st["body"], st["right"]

        def kv(a, b, c_=None, d=None):
            return [Paragraph(_esc(a), L), Paragraph(_esc(b), B),
                    Paragraph(_esc(c_ or ""), L), Paragraph(_esc(d or ""), B)]

        w4 = [W * 0.24, W * 0.26, W * 0.22, W * 0.28]
        head = [
            Paragraph("WAGE SLIP", slip_title),
            Paragraph("Form XIX (CLRA) / Form V (Code on Wages) / Form XVI (OSH)", slip_sub),
            Spacer(1, 1.2 * mm),
        ]
        info = _kv_table([
            kv("Contractor", f"{settings.get('company_name', '')}, {settings.get('company_address', '')}"),
            kv("Principal employer", c.get("principal_employer") or c.get("name", "")),
            kv("Wage period", f"{fmt_date(p.month)} to {fmt_date(p.month[:8] + str(p.days_in_month))}",
               "Date of payment", fmt_date(pay_date) if pay_date else ""),
            kv("Name of workman", p.name, "Employee code", p.code),
            kv("Father's / husband's name", p.father_name, "Sr. in register", str(p.register_sr if p.register_sr != 9000 else "")),
            kv("Designation", p.designation, "Department", p.department),
            kv("UAN", p.uan, "ESIC IP no.", p.esic_ip),
            kv("Bank A/c no.", p.bank_account, "IFSC", p.ifsc),
            kv("Days worked + paid leave", f"{_fmt(p.working_days, 'days')} + {_fmt(p.leave_days, 'days')} = "
               f"{_fmt(p.total_days, 'days')}", "OT hours paid", _fmt(p.ot_paid_hours, "hours")),
            kv("Rate: Basic (per month)", inr(p.basic_rate), "Rate: VDA (per month)", inr(p.vda_rate)),
        ], w4, st)
        # merge the long value cells of the first two rows
        info.setStyle(TableStyle([("SPAN", (1, 0), (3, 0)), ("SPAN", (1, 1), (3, 1))]))
        info.setStyle(tight)
        money = [
            [Paragraph("<b>EARNINGS (Rs)</b>", B), "", Paragraph("<b>DEDUCTIONS (Rs)</b>", B), ""],
            [Paragraph("Basic", B), Paragraph(inr(p.basic_earned), R), Paragraph("Provident Fund (12%)", B), Paragraph(inr(p.pf), R)],
            [Paragraph("V.D.A.", B), Paragraph(inr(p.vda_earned), R), Paragraph("E.S.I. (0.75%)", B), Paragraph(inr(p.esi), R)],
            [Paragraph("Production incentive (OT)", B), Paragraph(inr(p.ot_amount), R), Paragraph("Bus deduction", B), Paragraph(inr(p.bus), R)],
            ["", "", Paragraph("Advance recovery", B), Paragraph(inr(p.advance_recovery), R)],
            ["", "", Paragraph("Fine / other", B), Paragraph(inr(p.other_deduction), R)],
            [Paragraph("<b>Gross wages</b>", B), Paragraph(f"<b>{inr(p.gross)}</b>", R),
             Paragraph("<b>Total deductions</b>", B), Paragraph(f"<b>{inr(p.total_deduction)}</b>", R)],
            [Paragraph("<b>NET WAGES PAID</b>", B), "", "", Paragraph(f"<b>{inr(p.net)}</b>", R)],
            [Paragraph(_esc(rupees_in_words(p.net)), B), "", "", ""],
        ]
        mt = _kv_table(money, w4, st)
        mt.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HEAD), ("SPAN", (0, 0), (1, 0)), ("SPAN", (2, 0), (3, 0)),
                                ("SPAN", (0, 7), (2, 7)), ("BACKGROUND", (0, 7), (-1, 7), BAND), ("SPAN", (0, 8), (3, 8))]))
        mt.setStyle(tight)
        sig = RLTable([["Signature / thumb impression of workman", "For " + (settings.get("company_name") or "")]],
                      colWidths=[W / 2] * 2)
        sig.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("FONTSIZE", (0, 0), (-1, -1), 7.5), ("TOPPADDING", (0, 0), (-1, -1), 12),
                                 ("ALIGN", (1, 0), (1, 0), "RIGHT")]))
        slip = KeepTogether(head + [info, Spacer(1, 1 * mm), mt, sig])
        story.append(slip)
        if i % 2 == 0 and i != len(rows) - 1:
            cut = RLTable([[""]], colWidths=[W], rowHeights=[5 * mm])
            cut.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, GRID, None, (2, 2))]))
            story += [cut, Spacer(1, 4 * mm)]
        elif i != len(rows) - 1:
            story.append(PageBreak())
    if not story:
        story.append(Paragraph("No workers for this selection.", st["body"]))
    doc.build(story, onFirstPage=_footer(settings.get("company_name")), onLaterPages=_footer(settings.get("company_name")))
    return buf.getvalue()


# ---------------------------------------------------------------- PDF: invoice

def invoice_pdf(settings, client, bill, inv) -> bytes:
    buf = io.BytesIO()
    doc = _doc(buf, A4, "Tax invoice")
    st = _styles(9)
    W = doc.width
    B, L, R = st["body"], st["label"], st["right"]
    story = [
        Paragraph(_esc((settings.get("company_name") or "").upper()), ParagraphStyle(
            "co", parent=st["title"], fontSize=15, leading=19)),
        Paragraph(_esc(f"Registered office: {settings.get('company_address', '')}"), st["sub"]),
        Paragraph(_esc(f"Email: {settings.get('email', '')}  |  Mobile: {settings.get('mobile', '')}"), st["sub"]),
        Spacer(1, 4 * mm),
        Paragraph("TAX INVOICE", st["title"]),
        Spacer(1, 3 * mm),
    ]
    inv_no = (inv or {}).get("invoice_no") or "(not yet numbered)"
    inv_date = fmt_date((inv or {}).get("invoice_date")) or ""
    left = [
        f"<b>From</b>", _esc(settings.get("company_name")), _esc(settings.get("company_address")),
        f"GSTIN: {_esc(settings.get('gstin'))}", f"State code: {_esc(settings.get('state_code'))}",
        f"PAN: {_esc(settings.get('pan'))}",
    ]
    right = [
        f"<b>Bill to</b>", _esc(client.get("bill_to_name") or client.get("name")), _esc(client.get("bill_to_line1")),
        _esc(client.get("bill_to_line2")), _esc(client.get("bill_to_line3")),
        f"GSTIN: {_esc(client.get('gstin'))}", f"State code: {_esc(client.get('state_code'))}",
    ]
    hdr = RLTable([
        [Paragraph(f"<b>Invoice no:</b> {_esc(inv_no)}", B), Paragraph(f"<b>Invoice date:</b> {inv_date}", B)],
        [Paragraph("<br/>".join(x for x in left if x), B), Paragraph("<br/>".join(x for x in right if x), B)],
        [Paragraph(f"<b>SAC code:</b> {_esc(settings.get('sac_code'))}", B),
         Paragraph(f"<b>PO no:</b> {_esc((inv or {}).get('po_no') or client.get('default_po') or '-')}"
                   f"   <b>PO date:</b> {fmt_date((inv or {}).get('po_date')) or '-'}", B)],
    ], colWidths=[W / 2, W / 2])
    hdr.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, GRID), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [hdr, Spacer(1, 4 * mm)]

    def m(v, d=0):
        return Paragraph(inr(v, d), R)

    def pct(v):
        return Paragraph(f"{float(v or 0) * 100:g}%", R)

    lines = [
        [Paragraph("<b>Description of services</b>", B), Paragraph("<b>Qty / rate</b>", R), Paragraph("<b>Taxable value (Rs)</b>", R)],
        [Paragraph(_esc(f"{client.get('service_description') or 'Labour'} charges for the month of {bill['month_label']}"), B),
         Paragraph(f"{_fmt(bill['mandays'], 'days')} man-days", R), ""],
        [Paragraph("Basic", B), "", m(bill["basic"])],
        [Paragraph("VDA", B), "", m(bill["vda"])],
        [Paragraph("Production incentive (OT)", B), Paragraph(f"{_fmt(bill['ot_hours'], 'hours')} hrs", R), m(bill["ot_amount"])],
        [Paragraph("<b>Total wages</b>", B), "", Paragraph(f"<b>{inr(bill['wages'])}</b>", R)],
        [Paragraph("EPF on wages", B), pct(bill["epf_rate"]), m(bill["epf"])],
        [Paragraph("ESIC on total wages", B), pct(bill["esic_rate"]), m(bill["esic"])],
        [Paragraph(f"Service charges (Rs {inr(bill['service_rate'])} per person per month)", B), "", m(bill["service"])],
        [Paragraph("<b>Total amount before tax</b>", B), "", Paragraph(f"<b>{inr(bill['taxable'])}</b>", R)],
        [Paragraph("Add: CGST", B), pct(bill["gst_rate"] / 2 if bill["same_state"] else 0), m(bill["cgst"], 2)],
        [Paragraph("Add: SGST", B), pct(bill["gst_rate"] / 2 if bill["same_state"] else 0), m(bill["sgst"], 2)],
        [Paragraph("Add: IGST", B), pct(0 if bill["same_state"] else bill["gst_rate"]), m(bill["igst"], 2)],
        [Paragraph("Total GST", B), "", m(bill["gst"], 2)],
        [Paragraph("<b>Total amount after tax (rounded)</b>", B), "", Paragraph(f"<b>{inr(bill['total'])}</b>", R)],
        [Paragraph(f"<b>In words:</b> {_esc(rupees_in_words(bill['total']))}", B), "", ""],
    ]
    lt = RLTable(lines, colWidths=[W * 0.6, W * 0.17, W * 0.23])
    lt.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, GRID), ("BACKGROUND", (0, 0), (-1, 0), HEAD),
                            ("BACKGROUND", (0, 14), (-1, 14), BAND), ("SPAN", (0, 15), (2, 15)),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 3),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [lt, Spacer(1, 5 * mm)]
    bank = (f"<b>Bank details:</b> {_esc(settings.get('bank_name'))}, {_esc(settings.get('bank_branch'))}<br/>"
            f"A/c no. {_esc(settings.get('bank_account'))}   IFSC {_esc(settings.get('bank_ifsc'))}")
    story.append(Paragraph(bank, B))
    story.append(Spacer(1, 14 * mm))
    story.append(Paragraph(f"For {_esc(settings.get('company_name'))}", ParagraphStyle("sg", parent=B, alignment=TA_RIGHT)))
    story.append(Spacer(1, 12 * mm))
    story.append(Paragraph("Authorised signatory", ParagraphStyle("sg2", parent=B, alignment=TA_RIGHT)))
    doc.build(story)
    return buf.getvalue()


# ---------------------------------------------------------------- PDF: employment card / service certificate

def _card(settings, w, client, title, form, rows_extra, history=None, remarks=None, cert=False) -> bytes:
    buf = io.BytesIO()
    doc = _doc(buf, A4, title)
    st = _styles(9.5)
    W = doc.width
    L, B = st["label"], st["body"]
    story = [Paragraph(title.upper(), st["title"]), Paragraph(form, st["sub"]), Spacer(1, 5 * mm)]
    lic = " / ".join(x for x in [settings.get("licence_no"), settings.get("lin")] if x) or "-"
    rate = rows_extra.pop("rate", None)
    base = [
        ("Name and address of contractor", f"{settings.get('company_name', '')}, {settings.get('company_address', '')}"),
        ("Contractor licence no. / LIN", lic),
        ("Name of establishment / principal employer", (client or {}).get("principal_employer") or (client or {}).get("name", "")),
        ("Nature and location of work", f"{(client or {}).get('service_description') or ''}, {(client or {}).get('location') or ''}"),
        ("Sl. no. in register of workmen", str(w.get("register_sr") or "")),
        ("Employee code", worker_code(w)),
        ("Name of workman", w.get("name")), ("Father's / husband's name", w.get("father_name")),
        ("Date of birth", fmt_date(w.get("dob"))),
    ]
    if cert:
        base.append(("Identification marks", w.get("identification_marks") or ""))
    base += [("Designation / nature of employment", w.get("designation")),
             ("Date of employment", fmt_date(w.get("doj")))]
    base += list(rows_extra.items())
    base += [("Rate of wages (monthly Basic + VDA, Rs)", inr(rate) if rate else ""),
             ("Wage period", settings.get("wage_period") or "Monthly")]
    t = RLTable([[Paragraph(_esc(a), L), Paragraph(_esc(b), B)] for a, b in base], colWidths=[W * 0.42, W * 0.58])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, GRID), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [t, Spacer(1, 5 * mm)]
    if history is not None:
        data = [[Paragraph("<b>Month</b>", B), Paragraph("<b>Days worked</b>", B), Paragraph("<b>Wages paid (Rs)</b>", B),
                 Paragraph("<b>Contractor's initials</b>", B)]]
        for m, days, net in history:
            data.append([month_label(m), _fmt(days, "days") if days is not None else "", inr(net) if net is not None else "", ""])
        ht = RLTable(data, colWidths=[W * 0.25] * 4)
        ht.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, GRID), ("BACKGROUND", (0, 0), (-1, 0), HEAD),
                                ("FONTNAME", (0, 0), (-1, -1), FONT), ("FONTSIZE", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 3)]))
        story += [ht, Spacer(1, 5 * mm)]
    if cert:
        story.append(Paragraph("<b>Remarks / conduct:</b> " + _esc(remarks or ""), B))
        story.append(Spacer(1, 4 * mm))
        story.append(Paragraph("This is to certify that the above-named workman was employed through the undersigned "
                               "contractor for the period stated above.", B))
    story.append(Spacer(1, 16 * mm))
    sig = RLTable([["Signature of workman" if not cert else "Date: ____________",
                    "Signature of contractor\n" + (settings.get("signatory") or "")]], colWidths=[W / 2] * 2)
    sig.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                             ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(sig)
    doc.build(story)
    return buf.getvalue()


def employment_card_pdf(settings, w, client, rate, history) -> bytes:
    return _card(settings, w, client, "Employment Card", "Form XIV (Contract Labour Rules)", {"rate": rate}, history)


def service_certificate_pdf(settings, w, client, rate, total_days, remarks) -> bytes:
    extra = {"Date of termination": fmt_date(w.get("dol")) or "(not left)",
             "Reason for termination": w.get("leaving_reason") or "",
             "Total days worked": _fmt(total_days, "days"), "rate": rate}
    return _card(settings, w, client, "Service Certificate", "Form XV (Contract Labour Rules)", extra,
                 remarks=remarks, cert=True)


# ---------------------------------------------------------------- PDF: ID cards

CARD_W, CARD_H = 54 * mm, 85.6 * mm          # standard ID-1 card, portrait
BRAND = colors.HexColor("#4f46e5")
BRAND_SOFT = colors.HexColor("#eef0ff")


def _fit(c, text, font, size, max_w, min_size=4.5):
    """Shrink the font until the text fits; cut it with an ellipsis as a last resort."""
    text = str(text or "")
    while size > min_size and pdfmetrics.stringWidth(text, font, size) > max_w:
        size -= 0.25
    while text and pdfmetrics.stringWidth(text, font, size) > max_w:
        text = text[:-2] + "…"
    return text, size


def _wrap(text, font, size, max_w, max_lines=3):
    words, lines, cur = str(text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if pdfmetrics.stringWidth(t, font, size) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def _photo(path, box_w, box_h):
    """The worker's photo cropped to fill the box, or None."""
    if not path:
        return None
    try:
        from PIL import Image, ImageOps
        from reportlab.lib.utils import ImageReader
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        target = box_w / box_h
        w, h = im.size
        if w / h > target:
            nw = int(h * target)
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:
            nh = int(w / target)
            im = im.crop((0, max(0, (h - nh) // 3), w, max(0, (h - nh) // 3) + nh))
        im.thumbnail((600, 740))
        return ImageReader(im)
    except Exception:
        return None


def _card_front(c, x, y, card, settings):
    c.saveState()
    c.translate(x, y)
    c.setFillColor(colors.white)
    c.setStrokeColor(GRID)
    c.setLineWidth(0.4)
    c.roundRect(0, 0, CARD_W, CARD_H, 3 * mm, stroke=1, fill=1)
    # header band
    p = c.beginPath()
    p.roundRect(0, CARD_H - 17 * mm, CARD_W, 17 * mm, 3 * mm)
    c.clipPath(p, stroke=0, fill=0)
    c.setFillColor(BRAND)
    c.rect(0, CARD_H - 17 * mm, CARD_W, 17 * mm, stroke=0, fill=1)
    c.restoreState()
    c.saveState()
    c.translate(x, y)
    c.setFillColor(BRAND)
    c.rect(0, CARD_H - 17 * mm, CARD_W, 4 * mm, stroke=0, fill=1)          # square off the band's lower corners
    c.setFillColor(colors.white)
    lines = _wrap((settings.get("company_name") or "").upper(), FONT_B, 6.6, CARD_W - 8 * mm, 2)
    ty = CARD_H - 6.5 * mm if len(lines) > 1 else CARD_H - 8 * mm
    for ln in lines:
        c.setFont(FONT_B, 6.6)
        c.drawCentredString(CARD_W / 2, ty, ln)
        ty -= 2.9 * mm
    c.setFont(FONT, 4.8)
    c.drawCentredString(CARD_W / 2, CARD_H - 14.8 * mm, "EMPLOYEE IDENTITY CARD")
    # photo
    pw, ph = 22 * mm, 27 * mm
    px, py = (CARD_W - pw) / 2, CARD_H - 17 * mm - 3 * mm - ph
    img = _photo(card.get("photo"), pw, ph)
    c.setFillColor(BRAND_SOFT)
    c.setStrokeColor(colors.HexColor("#c7cbe8"))
    c.roundRect(px, py, pw, ph, 1.5 * mm, stroke=1, fill=1)
    if img:
        c.drawImage(img, px, py, pw, ph)
        c.roundRect(px, py, pw, ph, 1.5 * mm, stroke=1, fill=0)
    else:
        initials = "".join(w[0] for w in (card.get("name") or "?").split()[:2]).upper()
        c.setFillColor(BRAND)
        c.setFont(FONT_B, 18)
        c.drawCentredString(CARD_W / 2, py + ph / 2 - 6, initials)
        c.setFont(FONT, 4.5)
        c.drawCentredString(CARD_W / 2, py + 2 * mm, "Paste photo")
    # name and code
    c.setFillColor(INK)
    name, size = _fit(c, (card.get("name") or "").upper(), FONT_B, 8.6, CARD_W - 6 * mm)
    c.setFont(FONT_B, size)
    c.drawCentredString(CARD_W / 2, py - 4.6 * mm, name)
    c.setFillColor(BRAND)
    c.setFont(FONT_B, 6.4)
    c.drawCentredString(CARD_W / 2, py - 7.8 * mm, f"Code: {card.get('code') or ''}")
    # details
    rows = [("Designation", card.get("designation")), ("Department", card.get("department")),
            ("Site", card.get("client")), ("Joined", fmt_date(card.get("doj")))]
    yy = py - 12.6 * mm
    for label, value in rows:
        c.setFillColor(colors.HexColor("#6b7280"))
        c.setFont(FONT, 5.2)
        c.drawString(4.5 * mm, yy, label)
        c.setFillColor(INK)
        v, s = _fit(c, value or "-", FONT_B, 5.6, CARD_W - 22 * mm)
        c.setFont(FONT_B, s)
        c.drawString(19.5 * mm, yy, v)
        yy -= 3.5 * mm
    # footer
    c.setFillColor(BRAND_SOFT)
    c.rect(0, 0, CARD_W, 5 * mm, stroke=0, fill=1)
    c.setFillColor(BRAND)
    c.setFont(FONT, 4.6)
    c.drawCentredString(CARD_W / 2, 1.8 * mm, f"Issued {card.get('issued')}  ·  Not transferable")
    c.setStrokeColor(GRID)
    c.roundRect(0, 0, CARD_W, CARD_H, 3 * mm, stroke=1, fill=0)
    c.restoreState()


def _card_back(c, x, y, card, settings):
    c.saveState()
    c.translate(x, y)
    c.setFillColor(colors.white)
    c.setStrokeColor(GRID)
    c.setLineWidth(0.4)
    c.roundRect(0, 0, CARD_W, CARD_H, 3 * mm, stroke=1, fill=1)
    pad = 4.5 * mm
    yy = CARD_H - 7 * mm
    # blood group badge
    c.setFillColor(colors.HexColor("#fff0f3"))
    c.roundRect(pad, yy - 6 * mm, CARD_W - 2 * pad, 9 * mm, 2 * mm, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#9f1239"))
    c.setFont(FONT, 5.2)
    c.drawString(pad + 2.5 * mm, yy - 1.2 * mm, "BLOOD GROUP")
    c.setFont(FONT_B, 11)
    c.drawRightString(CARD_W - pad - 2.5 * mm, yy - 3.4 * mm, card.get("blood_group") or "-")
    yy -= 12 * mm

    def row(label, value):
        nonlocal yy
        c.setFillColor(colors.HexColor("#6b7280"))
        c.setFont(FONT, 5.2)
        c.drawString(pad, yy, label)
        yy -= 2.9 * mm
        c.setFillColor(INK)
        for ln in _wrap(value or "-", FONT_B, 6, CARD_W - 2 * pad, 2):
            c.setFont(FONT_B, 6)
            c.drawString(pad, yy, ln)
            yy -= 2.8 * mm
        yy -= 1.4 * mm

    row("Emergency contact", card.get("emergency"))
    row("Mobile", card.get("mobile"))
    row("UAN (PF)", card.get("uan"))
    row("ESIC IP number", card.get("esic_ip"))
    # return address
    c.setStrokeColor(colors.HexColor("#e5e7eb"))
    c.line(pad, yy + 0.5 * mm, CARD_W - pad, yy + 0.5 * mm)
    yy -= 3 * mm
    c.setFillColor(colors.HexColor("#6b7280"))
    c.setFont(FONT, 5)
    c.drawString(pad, yy, "If found, please return to:")
    yy -= 2.8 * mm
    c.setFillColor(INK)
    c.setFont(FONT_B, 5.6)
    c.drawString(pad, yy, _fit(c, settings.get("company_name") or "", FONT_B, 5.6, CARD_W - 2 * pad)[0])
    yy -= 2.6 * mm
    for ln in _wrap(settings.get("company_address") or "", FONT, 5, CARD_W - 2 * pad, 3):
        c.setFont(FONT, 5)
        c.drawString(pad, yy, ln)
        yy -= 2.4 * mm
    phone = (settings.get("mobile") or "").split(",")[0].strip()
    if phone:
        c.drawString(pad, yy, f"Phone: {phone}")
    # signature
    c.setStrokeColor(INK)
    c.setLineWidth(0.3)
    c.line(CARD_W - pad - 22 * mm, 9.5 * mm, CARD_W - pad, 9.5 * mm)
    c.setFillColor(INK)
    c.setFont(FONT_B, 5.2)
    c.drawRightString(CARD_W - pad, 6.8 * mm, settings.get("signatory") or "")
    c.setFont(FONT, 4.8)
    c.drawRightString(CARD_W - pad, 4.3 * mm, "Authorised signatory")
    c.restoreState()


def id_cards_pdf(cards: list[dict], settings: dict) -> bytes:
    """Front and back of each card side by side, three cards per A4 page, with cut lines."""
    from reportlab.pdfgen import canvas as rl_canvas
    buf = io.BytesIO()
    page_w, page_h = A4
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setTitle("ID cards")
    c.setAuthor("KJS HRMS")
    gap_x, gap_y = 6 * mm, 9 * mm
    x0 = (page_w - (2 * CARD_W + gap_x)) / 2
    top = page_h - 14 * mm
    per_page = 3
    if not cards:
        c.setFont(FONT, 11)
        c.drawString(20 * mm, page_h - 30 * mm, "No workers in this selection.")
    for i, card in enumerate(cards):
        slot = i % per_page
        if i and slot == 0:
            c.showPage()
        if slot == 0:
            c.setFont(FONT, 7)
            c.setFillColor(colors.HexColor("#6b7280"))
            c.drawString(x0, page_h - 9 * mm, "Cut along the card edges. Front on the left, back on the right: "
                                              "fold or laminate them back to back.")
        y = top - (slot + 1) * CARD_H - slot * gap_y
        _card_front(c, x0, y, card, settings)
        _card_back(c, x0 + CARD_W + gap_x, y, card, settings)
    c.showPage()
    c.save()
    return buf.getvalue()
