"""Tests for email parser module."""

from pathlib import Path

import pytest

from po_processor.exceptions import EmailParsingError
from po_processor.pipeline.email_parser import parse_eml, _extract_email_address
from po_processor.tests.conftest import create_sample_eml


def test_extract_email_address_with_name():
    assert _extract_email_address("Big Supplier <big@supplier.com>") == "big@supplier.com"


def test_extract_email_address_bare():
    assert _extract_email_address("big@supplier.com") == "big@supplier.com"


def test_extract_email_address_uppercase():
    assert _extract_email_address("Big@Supplier.COM") == "big@supplier.com"


def test_parse_eml_basic(sample_eml):
    result = parse_eml(sample_eml)

    assert result.sender_email == "big@supplier.com"
    assert "Purchase Order" in result.subject
    assert "push back" in result.body
    assert "SKU-1-3" in result.body
    assert len(result.attachments) == 1
    assert result.attachments[0].filename == "PO.png"
    assert result.attachments[0].content_type == "image/png"
    assert len(result.attachments[0].data) > 0


def test_parse_eml_no_attachment(tmp_path):
    eml_path = create_sample_eml(
        tmp_path / "no_att.eml",
        attachment_path=Path("/nonexistent/file.png"),
    )
    result = parse_eml(eml_path)
    assert result.sender_email == "big@supplier.com"
    assert len(result.attachments) == 0
    assert "push back" in result.body


def test_parse_eml_file_not_found():
    with pytest.raises(EmailParsingError, match="File not found"):
        parse_eml("/nonexistent/path.eml")


def test_parse_eml_custom_sender(tmp_path):
    eml_path = create_sample_eml(
        tmp_path / "custom.eml",
        sender="Small Supplier <small@supplier.com>",
    )
    result = parse_eml(eml_path)
    assert result.sender_email == "small@supplier.com"


# ── RFC edge cases (Fix #7) ──────────────────────────────


def test_extract_email_address_quoted_name():
    """Quoted display name with special chars."""
    assert _extract_email_address('"Doe, John" <john@example.com>') == "john@example.com"


def test_extract_email_address_empty():
    """Empty string returns empty."""
    assert _extract_email_address("") == ""


def test_extract_email_address_no_angle_brackets():
    """Plain email without angle brackets."""
    assert _extract_email_address("plain@example.com") == "plain@example.com"
