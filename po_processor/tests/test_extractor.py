"""Tests for Gemini extractor module."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from po_processor.config import Settings
from po_processor.exceptions import ExtractionError
from po_processor.models.extraction import ExtractionResult
from po_processor.pipeline.extractor import extract, _build_contents
from po_processor.pipeline.format_router import ProcessedAttachment


MOCK_EXTRACTION_RESPONSE = {
    "header": {
        "sales_order_number": "SO-C-123",
        "purchasing_reference": "12",
        "external_reference": "43123",
        "terms": "DAP",
    },
    "line_items": [
        {
            "line_number": 1,
            "sku_raw": "SKU-13",
            "title": "PRODUCT ONE version 3",
            "quantity": 15000,
            "delivery_date": "2026-06-01",
            "total_price": 35000.0,
            "confidence": 0.95,
        },
        {
            "line_number": 2,
            "sku_raw": "SKU-1",
            "title": None,
            "quantity": 10000,
            "delivery_date": None,
            "total_price": 9000.0,
            "confidence": 0.9,
        },
        {
            "line_number": 3,
            "sku_raw": "SKU-2",
            "title": None,
            "quantity": 500,
            "delivery_date": "2026-07-01",
            "total_price": None,
            "confidence": 0.9,
        },
        {
            "line_number": 4,
            "sku_raw": "SKU-3",
            "title": None,
            "quantity": 500,
            "delivery_date": "2025-06-01",
            "total_price": None,
            "confidence": 0.9,
        },
        {
            "line_number": 5,
            "sku_raw": "SKU-7",
            "title": "[Secret] product version 4",
            "quantity": 1000,
            "delivery_date": None,
            "total_price": None,
            "confidence": 0.85,
        },
    ],
    "email_overrides": [
        {
            "target_sku": "SKU-1-3",
            "field": "delivery_date",
            "new_value": "2027-02-01",
            "original_text": "we had to push back the eta for SKU-1-3 even further back to 02/01/2027",
        }
    ],
}


@pytest.fixture
def mock_settings():
    return Settings()


@pytest.fixture
def mock_attachment(tmp_path):
    # Create a valid 1x1 PNG using PIL
    from PIL import Image as PILImage
    png_path = tmp_path / "test.png"
    img = PILImage.new("RGB", (1, 1), color="white")
    img.save(png_path)
    return ProcessedAttachment(
        original_filename="PO.png",
        content_type="image/png",
        file_path=png_path,
    )


def test_extract_no_attachments(mock_settings):
    client = MagicMock()
    with pytest.raises(ExtractionError, match="No attachments"):
        extract(client, mock_settings, "email body", [])


def test_extract_success(mock_settings, mock_attachment):
    client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps(MOCK_EXTRACTION_RESPONSE)
    client.models.generate_content.return_value = mock_response

    result = extract(client, mock_settings, "email body", [mock_attachment])

    assert isinstance(result, ExtractionResult)
    assert result.header.sales_order_number == "SO-C-123"
    assert result.header.purchasing_reference == "12"
    assert len(result.line_items) == 5
    assert result.line_items[0].sku_raw == "SKU-13"
    assert len(result.email_overrides) == 1
    assert result.email_overrides[0].target_sku == "SKU-1-3"


def test_build_contents_image(mock_attachment):
    contents = _build_contents("test body", [mock_attachment])
    assert len(contents) == 2
    assert isinstance(contents[0], str)
    assert "test body" in contents[0]


def test_build_contents_pdf(tmp_path):
    pdf_path = tmp_path / "test.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 test content")
    att = ProcessedAttachment(
        original_filename="PO.pdf",
        content_type="application/pdf",
        file_path=pdf_path,
    )
    contents = _build_contents("body", [att])
    assert len(contents) == 2


def test_build_contents_markdown(tmp_path):
    md_path = tmp_path / "converted.md"
    md_path.write_text("# Converted content")
    att = ProcessedAttachment(
        original_filename="PO.docx",
        content_type="text/markdown",
        file_path=md_path,
        was_converted=True,
    )
    contents = _build_contents("body", [att])
    assert len(contents) == 2
    assert "Converted content" in contents[1]
