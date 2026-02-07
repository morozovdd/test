"""Render realistic PO documents from Scenario definitions.

Three renderers:
- PNG via PIL ImageDraw
- PDF via reportlab
- DOCX via python-docx
"""

from __future__ import annotations

from pathlib import Path

from po_processor.stress.scenarios import Scenario


def render_po_png(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a PNG image using PIL."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 800, 200 + len(scenario.line_items) * 40
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)

    try:
        font = ImageFont.load_default(size=16)
        font_sm = ImageFont.load_default(size=13)
    except TypeError:
        font = ImageFont.load_default()
        font_sm = font

    y = 20

    # Header
    draw.text((20, y), f"Purchase Order", fill="black", font=font)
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

    # Table header
    cols = [20, 120, 350, 470, 560, 680]
    headers = ["SKU", "Title", "Qty", "Date", "Total Price"]
    for i, h in enumerate(headers):
        draw.text((cols[i], y), h, fill="black", font=font_sm)

    # Header line
    y += 20
    draw.line([(20, y), (width - 20, y)], fill="black", width=1)
    y += 5

    # Table rows
    for item in scenario.line_items:
        draw.text((cols[0], y), item.sku_raw, fill="black", font=font_sm)
        draw.text((cols[1], y), (item.title or "-")[:25], fill="black", font=font_sm)
        draw.text((cols[2], y), str(item.quantity) if item.quantity is not None else "-", fill="black", font=font_sm)
        draw.text((cols[3], y), item.delivery_date or "-", fill="black", font=font_sm)
        draw.text((cols[4], y), f"{item.total_price:.2f}" if item.total_price is not None else "-", fill="black", font=font_sm)
        y += 30

    # Bottom line
    draw.line([(20, y), (width - 20, y)], fill="black", width=1)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "PNG")
    return output_path


def render_po_pdf(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a PDF using reportlab."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(output_path), pagesize=A4)
    styles = getSampleStyleSheet()
    elements = []

    # Header
    elements.append(Paragraph("Purchase Order", styles["Title"]))
    header_info = f"PO Ref: {scenario.po_reference}"
    if scenario.sales_order_number:
        header_info += f" | SO: {scenario.sales_order_number}"
    if scenario.terms:
        header_info += f" | Terms: {scenario.terms}"
    elements.append(Paragraph(header_info, styles["Normal"]))
    elements.append(Spacer(1, 10 * mm))

    # Table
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

    doc.build(elements)
    return output_path


def render_po_docx(scenario: Scenario, output_path: Path) -> Path:
    """Render a PO as a DOCX using python-docx."""
    from docx import Document

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()

    doc.add_heading("Purchase Order", level=1)

    header_text = f"PO Ref: {scenario.po_reference}"
    if scenario.sales_order_number:
        header_text += f" | SO: {scenario.sales_order_number}"
    if scenario.terms:
        header_text += f" | Terms: {scenario.terms}"
    doc.add_paragraph(header_text)

    # Table
    headers = ["SKU", "Title", "Qty", "Date", "Total Price"]
    table = doc.add_table(rows=1 + len(scenario.line_items), cols=5)
    table.style = "Table Grid"

    # Header row
    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h

    # Data rows
    for row_idx, item in enumerate(scenario.line_items, start=1):
        table.rows[row_idx].cells[0].text = item.sku_raw
        table.rows[row_idx].cells[1].text = (item.title or "-")[:40]
        table.rows[row_idx].cells[2].text = str(item.quantity) if item.quantity is not None else "-"
        table.rows[row_idx].cells[3].text = item.delivery_date or "-"
        table.rows[row_idx].cells[4].text = f"{item.total_price:.2f}" if item.total_price is not None else "-"

    doc.save(str(output_path))
    return output_path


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
