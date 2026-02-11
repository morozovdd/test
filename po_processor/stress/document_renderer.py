"""Render realistic PO documents from Scenario definitions.

Three renderers with 3 visual templates each (selected by scenario ID hash):
- PNG via PIL ImageDraw: standard, order confirmation, compact
- PDF via reportlab: standard, formal, minimal
- DOCX via python-docx: standard, letterhead, simple list
"""

from __future__ import annotations

import zlib
from pathlib import Path

from po_processor.stress.scenarios import Scenario


def _pick_template(scenario_id: str) -> int:
    """Return a template index (0, 1, or 2) based on the scenario ID.

    Uses CRC32 instead of hash() for deterministic results across processes
    (Python's hash() is randomized per process via PYTHONHASHSEED).
    """
    return zlib.crc32(scenario_id.encode()) % 3


# ── PNG Templates ────────────────────────────────────────────


def _png_standard(scenario: Scenario, draw, img, font, font_sm, width: int) -> None:
    """Template 0: Standard PO layout — 'Purchase Order' header, simple table."""
    y = 20

    draw.text((20, y), "Purchase Order", fill="black", font=font)
    y += 30
    draw.text((20, y), f"PO Ref: {scenario.po_reference}", fill="black", font=font_sm)
    if scenario.sales_order_number:
        draw.text((300, y), f"SO: {scenario.sales_order_number}", fill="black", font=font_sm)
    y += 25
    if scenario.terms:
        draw.text((20, y), f"Terms: {scenario.terms}", fill="black", font=font_sm)
    if scenario.external_reference:
        draw.text((300, y), f"Ext Ref: {scenario.external_reference}", fill="black", font=font_sm)
    y += 30

    cols = [20, 120, 350, 470, 560, 680]
    headers = ["SKU", "Title", "Qty", "Date", "Total Price"]
    for i, h in enumerate(headers):
        draw.text((cols[i], y), h, fill="black", font=font_sm)

    y += 20
    draw.line([(20, y), (width - 20, y)], fill="black", width=1)
    y += 5

    for item in scenario.line_items:
        draw.text((cols[0], y), item.sku_raw, fill="black", font=font_sm)
        draw.text((cols[1], y), (item.title or "-")[:25], fill="black", font=font_sm)
        draw.text((cols[2], y), str(item.quantity) if item.quantity is not None else "-", fill="black", font=font_sm)
        draw.text((cols[3], y), item.delivery_date or "-", fill="black", font=font_sm)
        draw.text((cols[4], y), f"{item.total_price:.2f}" if item.total_price is not None else "-", fill="black", font=font_sm)
        y += 30

    draw.line([(20, y), (width - 20, y)], fill="black", width=1)


def _png_order_confirmation(scenario: Scenario, draw, img, font, font_sm, width: int) -> None:
    """Template 1: Order Confirmation — dark blue banner, alternating row shading."""
    # Banner
    draw.rectangle([(0, 0), (width, 50)], fill="#1a3a5c")
    draw.text((20, 12), "ACME TRADING CO.", fill="white", font=font)

    y = 60
    draw.text((20, y), "ORDER CONFIRMATION", fill="#1a3a5c", font=font)
    y += 30

    # Meta info — PO ref + SO on right, terms on left
    if scenario.terms:
        draw.text((20, y), f"Terms: {scenario.terms}", fill="black", font=font_sm)
    draw.text((400, y), f"PO Ref: {scenario.po_reference}", fill="black", font=font_sm)
    y += 20
    if scenario.sales_order_number:
        draw.text((400, y), f"SO: {scenario.sales_order_number}", fill="black", font=font_sm)
    if scenario.external_reference:
        draw.text((20, y), f"Ext Ref: {scenario.external_reference}", fill="black", font=font_sm)
    y += 30

    # Table header with light blue background
    cols = [20, 60, 160, 400, 490, 580, 690]
    headers = ["#", "Product Code", "Description", "Quantity", "Unit Price", "Delivery"]
    draw.rectangle([(15, y - 2), (width - 15, y + 18)], fill="#d0e4f5")
    for i, h in enumerate(headers):
        draw.text((cols[i], y), h, fill="#1a3a5c", font=font_sm)
    y += 22

    # Alternating rows
    for idx, item in enumerate(scenario.line_items):
        if idx % 2 == 1:
            draw.rectangle([(15, y - 2), (width - 15, y + 18)], fill="#f0f4f8")
        draw.text((cols[0], y), str(idx + 1), fill="black", font=font_sm)
        draw.text((cols[1], y), item.sku_raw, fill="black", font=font_sm)
        draw.text((cols[2], y), (item.title or "-")[:28], fill="black", font=font_sm)
        draw.text((cols[3], y), str(item.quantity) if item.quantity is not None else "-", fill="black", font=font_sm)
        draw.text((cols[4], y), f"{item.total_price:.2f}" if item.total_price is not None else "-", fill="black", font=font_sm)
        draw.text((cols[5], y), item.delivery_date or "-", fill="black", font=font_sm)
        y += 24


def _png_compact(scenario: Scenario, draw, img, font, font_sm, width: int) -> None:
    """Template 2: Compact Invoice — no big header, dense layout, total row."""
    y = 15

    # Compact header: PO ref left, date right
    draw.text((20, y), f"PO #{scenario.po_reference}", fill="black", font=font)
    if scenario.sales_order_number:
        draw.text((width - 200, y), f"SO: {scenario.sales_order_number}", fill="#555555", font=font_sm)
    y += 25

    draw.line([(20, y), (width - 20, y)], fill="black", width=2)
    y += 8

    if scenario.terms:
        draw.text((20, y), f"Terms: {scenario.terms}", fill="#555555", font=font_sm)
    if scenario.external_reference:
        draw.text((250, y), f"Ext: {scenario.external_reference}", fill="#555555", font=font_sm)
    y += 20

    # Table header
    cols = [20, 110, 300, 400, 490, 590, 700]
    headers = ["Code", "Item", "Qty", "Price", "Date", "UOM"]
    for i, h in enumerate(headers):
        draw.text((cols[i], y), h, fill="#333333", font=font_sm)
    y += 18

    draw.line([(20, y), (width - 20, y)], fill="#999999", width=1)
    y += 4

    total = 0.0
    for item in scenario.line_items:
        draw.text((cols[0], y), item.sku_raw[:12], fill="black", font=font_sm)
        draw.text((cols[1], y), (item.title or "-")[:22], fill="black", font=font_sm)
        draw.text((cols[2], y), str(item.quantity) if item.quantity is not None else "-", fill="black", font=font_sm)
        draw.text((cols[3], y), f"{item.total_price:.2f}" if item.total_price is not None else "-", fill="black", font=font_sm)
        draw.text((cols[4], y), item.delivery_date or "-", fill="black", font=font_sm)
        draw.text((cols[5], y), item.unit_of_measure or "-", fill="black", font=font_sm)
        if item.total_price is not None:
            total += item.total_price
        y += 22

    # Total row
    draw.line([(20, y), (width - 20, y)], fill="black", width=1)
    y += 5
    draw.text((cols[2], y), "TOTAL:", fill="black", font=font)
    draw.text((cols[3], y), f"{total:,.2f}", fill="black", font=font)


def render_po_png(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a PNG image using PIL, selecting from 3 templates."""
    from PIL import Image, ImageDraw, ImageFont

    template = _pick_template(scenario.id)
    width, height = 800, 220 + len(scenario.line_items) * 40
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)

    try:
        font = ImageFont.load_default(size=16)
        font_sm = ImageFont.load_default(size=13)
    except TypeError:
        font = ImageFont.load_default()
        font_sm = font

    _PNG_TEMPLATES[template](scenario, draw, img, font, font_sm, width)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "PNG")
    return output_path


_PNG_TEMPLATES = {
    0: _png_standard,
    1: _png_order_confirmation,
    2: _png_compact,
}


# ── PDF Templates ────────────────────────────────────────────


def _pdf_standard(scenario: Scenario, doc, styles, elements) -> None:
    """Template 0: Standard — Title style, grey header row."""
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle, Paragraph, Spacer

    elements.append(Paragraph("Purchase Order", styles["Title"]))
    header_info = f"PO Ref: {scenario.po_reference}"
    if scenario.sales_order_number:
        header_info += f" | SO: {scenario.sales_order_number}"
    if scenario.terms:
        header_info += f" | Terms: {scenario.terms}"
    elements.append(Paragraph(header_info, styles["Normal"]))
    elements.append(Spacer(1, 10 * mm))

    data = [["SKU", "Title", "Qty", "Date", "Total Price"]]
    for item in scenario.line_items:
        data.append([
            item.sku_raw,
            (item.title or "-")[:40],
            str(item.quantity) if item.quantity is not None else "-",
            item.delivery_date or "-",
            f"{item.total_price:.2f}" if item.total_price is not None else "-",
        ])

    table = Table(data, colWidths=[60, 180, 50, 80, 70])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.grey),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
    ]))
    elements.append(table)


def _pdf_formal(scenario: Scenario, doc, styles, elements) -> None:
    """Template 1: Formal — company address block, blue header, bordered table, footer."""
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle, Paragraph, Spacer

    # Company address block
    elements.append(Paragraph("ACME Trading Co.", styles["Heading1"]))
    elements.append(Paragraph("123 Commerce Street, Suite 400<br/>Business City, BC 10001", styles["Normal"]))
    elements.append(Spacer(1, 6 * mm))

    elements.append(Paragraph("PURCHASE ORDER", styles["Heading2"]))
    elements.append(Spacer(1, 4 * mm))

    meta = f"Reference: PO-{scenario.po_reference}"
    if scenario.sales_order_number:
        meta += f"&nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;SO: {scenario.sales_order_number}"
    if scenario.terms:
        meta += f"&nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;Terms: {scenario.terms}"
    if scenario.currency:
        meta += f"&nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;Currency: {scenario.currency}"
    elements.append(Paragraph(meta, styles["Normal"]))
    elements.append(Spacer(1, 8 * mm))

    data = [["SKU", "Description", "Quantity", "Unit Price", "Delivery Date", "Amount"]]
    for item in scenario.line_items:
        data.append([
            item.sku_raw,
            (item.title or "-")[:45],
            str(item.quantity) if item.quantity is not None else "-",
            "-",
            item.delivery_date or "-",
            f"{item.total_price:.2f}" if item.total_price is not None else "-",
        ])

    table = Table(data, colWidths=[55, 170, 55, 60, 80, 60])
    blue = colors.HexColor("#2a5da8")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), blue),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    elements.append(table)

    # Footer
    elements.append(Spacer(1, 6 * mm))
    if scenario.terms:
        elements.append(Paragraph(f"Payment Terms: {scenario.terms}", styles["Normal"]))
    if scenario.external_reference:
        elements.append(Paragraph(f"External Reference: {scenario.external_reference}", styles["Normal"]))


def _pdf_minimal(scenario: Scenario, doc, styles, elements) -> None:
    """Template 2: Minimal — left-aligned heading, no header background, small font."""
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle, Paragraph, Spacer

    elements.append(Paragraph(f"PO-{scenario.po_reference}", styles["Heading2"]))
    elements.append(Spacer(1, 4 * mm))

    data = [["Code", "Item", "Qty", "Price", "Date"]]
    for item in scenario.line_items:
        data.append([
            item.sku_raw,
            (item.title or "-")[:35],
            str(item.quantity) if item.quantity is not None else "-",
            f"{item.total_price:.2f}" if item.total_price is not None else "-",
            item.delivery_date or "-",
        ])

    table = Table(data, colWidths=[55, 180, 50, 65, 75])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.black),
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, colors.grey),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    elements.append(table)

    # Extra info as paragraph below
    elements.append(Spacer(1, 5 * mm))
    extra = []
    if scenario.sales_order_number:
        extra.append(f"SO: {scenario.sales_order_number}")
    if scenario.terms:
        extra.append(f"Terms: {scenario.terms}")
    if scenario.external_reference:
        extra.append(f"Ext Ref: {scenario.external_reference}")
    if extra:
        elements.append(Paragraph(" | ".join(extra), styles["Normal"]))


def render_po_pdf(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a PDF using reportlab, selecting from 3 templates."""
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate
    from reportlab.lib.styles import getSampleStyleSheet

    template = _pick_template(scenario.id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(output_path), pagesize=A4)
    styles = getSampleStyleSheet()
    elements: list = []

    _PDF_TEMPLATES[template](scenario, doc, styles, elements)

    doc.build(elements)
    return output_path


_PDF_TEMPLATES = {
    0: _pdf_standard,
    1: _pdf_formal,
    2: _pdf_minimal,
}


# ── DOCX Templates ──────────────────────────────────────────


def _docx_standard(scenario: Scenario, doc) -> None:
    """Template 0: Standard — Heading 1, Table Grid."""
    doc.add_heading("Purchase Order", level=1)

    header_text = f"PO Ref: {scenario.po_reference}"
    if scenario.sales_order_number:
        header_text += f" | SO: {scenario.sales_order_number}"
    if scenario.terms:
        header_text += f" | Terms: {scenario.terms}"
    doc.add_paragraph(header_text)

    headers = ["SKU", "Title", "Qty", "Date", "Total Price"]
    table = doc.add_table(rows=1 + len(scenario.line_items), cols=5)
    table.style = "Table Grid"

    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h

    for row_idx, item in enumerate(scenario.line_items, start=1):
        table.rows[row_idx].cells[0].text = item.sku_raw
        table.rows[row_idx].cells[1].text = (item.title or "-")[:40]
        table.rows[row_idx].cells[2].text = str(item.quantity) if item.quantity is not None else "-"
        table.rows[row_idx].cells[3].text = item.delivery_date or "-"
        table.rows[row_idx].cells[4].text = f"{item.total_price:.2f}" if item.total_price is not None else "-"


def _docx_letterhead(scenario: Scenario, doc) -> None:
    """Template 1: Letterhead — right-aligned 'PURCHASE ORDER', company block, shaded table."""
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    # Right-aligned title
    title_para = doc.add_paragraph()
    title_para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = title_para.add_run("PURCHASE ORDER")
    run.bold = True
    run.font.size = Pt(20)

    # Company + date block
    company_para = doc.add_paragraph()
    company_para.add_run("ACME Trading Co.").bold = True
    company_para.add_run(f"\nPO Reference: PO-{scenario.po_reference}")
    if scenario.sales_order_number:
        company_para.add_run(f"\nSales Order: {scenario.sales_order_number}")

    headers = ["#", "SKU", "Description", "Qty", "Date", "Amount"]
    table = doc.add_table(rows=1 + len(scenario.line_items), cols=6)
    try:
        table.style = "Medium Shading 1"
    except KeyError:
        table.style = "Table Grid"

    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h

    for row_idx, item in enumerate(scenario.line_items, start=1):
        table.rows[row_idx].cells[0].text = str(row_idx)
        table.rows[row_idx].cells[1].text = item.sku_raw
        table.rows[row_idx].cells[2].text = (item.title or "-")[:40]
        table.rows[row_idx].cells[3].text = str(item.quantity) if item.quantity is not None else "-"
        table.rows[row_idx].cells[4].text = item.delivery_date or "-"
        table.rows[row_idx].cells[5].text = f"{item.total_price:.2f}" if item.total_price is not None else "-"

    if scenario.terms:
        doc.add_paragraph(f"Terms: {scenario.terms}")


def _docx_simple_list(scenario: Scenario, doc) -> None:
    """Template 2: Simple List — Heading 2, bullet meta, plain table."""
    doc.add_heading(f"PO: {scenario.po_reference}", level=2)

    # Meta as bullet list
    meta_items = []
    if scenario.sales_order_number:
        meta_items.append(f"SO: {scenario.sales_order_number}")
    if scenario.terms:
        meta_items.append(f"Terms: {scenario.terms}")
    if scenario.external_reference:
        meta_items.append(f"Ext Ref: {scenario.external_reference}")
    if scenario.currency:
        meta_items.append(f"Currency: {scenario.currency}")
    for m in meta_items:
        doc.add_paragraph(m, style="List Bullet")

    headers = ["Code", "Item", "Qty", "Price", "Date"]
    table = doc.add_table(rows=1 + len(scenario.line_items), cols=5)
    try:
        table.style = "Light List"
    except KeyError:
        table.style = "Table Grid"

    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h

    for row_idx, item in enumerate(scenario.line_items, start=1):
        table.rows[row_idx].cells[0].text = item.sku_raw
        table.rows[row_idx].cells[1].text = (item.title or "-")[:35]
        table.rows[row_idx].cells[2].text = str(item.quantity) if item.quantity is not None else "-"
        table.rows[row_idx].cells[3].text = f"{item.total_price:.2f}" if item.total_price is not None else "-"
        table.rows[row_idx].cells[4].text = item.delivery_date or "-"


def render_po_docx(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a DOCX using python-docx, selecting from 3 templates."""
    from docx import Document

    template = _pick_template(scenario.id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()

    _DOCX_TEMPLATES[template](scenario, doc)

    doc.save(str(output_path))
    return output_path


_DOCX_TEMPLATES = {
    0: _docx_standard,
    1: _docx_letterhead,
    2: _docx_simple_list,
}


# ── Public API ───────────────────────────────────────────────

_RENDERERS = {
    "png": render_po_png,
    "pdf": render_po_pdf,
    "docx": render_po_docx,
}


def render_document(scenario: Scenario, output_dir: Path) -> Path:
    """Render a PO document in the scenario's requested format."""
    fmt = scenario.document_format
    renderer = _RENDERERS.get(fmt)
    if renderer is None:
        raise ValueError(f"Unsupported document format: {fmt}")

    ext = fmt
    output_path = output_dir / f"{scenario.id}.{ext}"
    return renderer(scenario, output_path)
