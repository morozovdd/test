"""Tests for format router module."""

import pytest

from po_processor.pipeline.email_parser import Attachment
from po_processor.pipeline.format_router import route_attachments


def test_route_png_attachment():
    att = Attachment(
        filename="PO.png",
        content_type="image/png",
        data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 100,
    )
    result = route_attachments([att])
    assert len(result) == 1
    assert result[0].content_type == "image/png"
    assert result[0].file_path.exists()
    assert result[0].was_converted is False


def test_route_pdf_attachment():
    att = Attachment(
        filename="PO.pdf",
        content_type="application/pdf",
        data=b"%PDF-1.4" + b"\x00" * 100,
    )
    result = route_attachments([att])
    assert len(result) == 1
    assert result[0].content_type == "application/pdf"
    assert result[0].file_path.suffix == ".pdf"


def test_route_jpeg_attachment():
    att = Attachment(
        filename="scan.jpg",
        content_type="image/jpeg",
        data=b"\xff\xd8\xff\xe0" + b"\x00" * 100,
    )
    result = route_attachments([att])
    assert len(result) == 1
    assert result[0].file_path.suffix == ".jpg"


def test_route_unsupported_type():
    att = Attachment(
        filename="readme.txt",
        content_type="text/plain",
        data=b"some text",
    )
    result = route_attachments([att])
    assert len(result) == 0


def test_route_multiple_attachments():
    atts = [
        Attachment(filename="PO1.png", content_type="image/png", data=b"\x89PNG\r\n\x1a\n"),
        Attachment(filename="PO2.pdf", content_type="application/pdf", data=b"%PDF"),
        Attachment(filename="notes.txt", content_type="text/plain", data=b"notes"),
    ]
    result = route_attachments(atts)
    assert len(result) == 2  # txt should be filtered out
