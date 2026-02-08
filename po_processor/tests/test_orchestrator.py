"""End-to-end integration tests for the orchestrator.

These tests use mocked external services (Gemini, Supabase)
to verify the full pipeline works correctly.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from po_processor.config import Settings
from po_processor.models.extraction import ExtractionResult
from po_processor.pipeline.orchestrator import run_pipeline, PipelineResult
from po_processor.tests.conftest import create_sample_eml

# Full mock extraction response matching PO.png
MOCK_EXTRACTION = {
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

# Mock Gemini client that returns appropriate responses for each call
MOCK_SKU_RESOLUTION_RESPONSE = {
    "product_id": None,
    "product_sku": None,
    "confidence": 0.0,
    "explanation": "No match found for SKU-7",
}


def _make_mock_gemini_client():
    """Create a mock Gemini client that handles extraction + validation + SKU fallback."""
    client = MagicMock()
    call_count = {"n": 0}

    def side_effect(*args, **kwargs):
        call_count["n"] += 1
        mock_resp = MagicMock()

        # Figure out which call this is based on contents
        contents = kwargs.get("contents") or (args[0] if args else None)
        if contents:
            # Check if contents list contains a PIL Image or Part (extraction call)
            has_image = False
            for c in (contents if isinstance(contents, list) else [contents]):
                if not isinstance(c, str):
                    has_image = True
                    break

            if has_image:
                # Extraction call
                mock_resp.text = json.dumps(MOCK_EXTRACTION)
            elif isinstance(contents, list) and len(contents) == 1 and "Match this SKU" in str(contents[0]):
                # SKU resolution fallback
                mock_resp.text = json.dumps(MOCK_SKU_RESOLUTION_RESPONSE)
            else:
                # Validation call — return empty array (agree with Layer 1)
                mock_resp.text = "[]"
        else:
            mock_resp.text = "[]"

        return mock_resp

    client.models.generate_content.side_effect = side_effect
    return client


@patch("po_processor.pipeline.orchestrator.get_gemini_client")
@patch("po_processor.pipeline.orchestrator.get_supabase_client")
def test_full_pipeline_mock(mock_supabase_factory, mock_gemini_factory, mock_db, tmp_path):
    """Full end-to-end test with mocked services."""
    # Set up mock Gemini
    mock_gemini_factory.return_value = _make_mock_gemini_client()

    # Set up mock Supabase (mock_db from conftest)
    mock_supabase_factory.return_value = MagicMock()

    # Patch DBClient and embedding cache to prevent real model loading
    with (
        patch("po_processor.pipeline.orchestrator.DBClient", return_value=mock_db),
        patch(
            "po_processor.pipeline.embedding_cache.ProductEmbeddingCache",
            side_effect=RuntimeError("embedding disabled in test"),
        ),
    ):
        eml_path = create_sample_eml(tmp_path / "test.eml")
        result = run_pipeline(eml_path)

    # Verify no error
    assert result.error is None, f"Pipeline error: {result.error}"

    # Verify extraction
    assert result.extraction is not None
    assert len(result.extraction.line_items) == 5
    assert result.extraction.header.purchasing_reference == "12"

    # Verify resolution
    assert result.resolution is not None
    assert result.resolution.supplier.resolved_supplier_id == 1
    assert result.resolution.purchase_order.resolved_po_id == 1

    # SKU-13 → SKU-1-3 via supplier_sku
    assert result.resolution.skus[0].resolved_product_sku == "SKU-1-3"

    # SKU-7 unresolved
    sku7 = result.resolution.skus[4]
    assert sku7.resolved_product_id is None

    # Verify validation
    assert result.validation is not None
    assert result.validation.lines_ready == 4
    assert result.validation.lines_need_review == 1

    # Verify JSON output
    json_output = result.to_json()
    parsed = json.loads(json_output)
    assert "extraction" in parsed
    assert "resolution" in parsed
    assert "validation" in parsed


@patch("po_processor.pipeline.orchestrator.get_gemini_client")
@patch("po_processor.pipeline.orchestrator.get_supabase_client")
def test_pipeline_json_report_structure(mock_supabase_factory, mock_gemini_factory, mock_db, tmp_path):
    """Verify the JSON report has all expected sections."""
    mock_gemini_factory.return_value = _make_mock_gemini_client()
    mock_supabase_factory.return_value = MagicMock()

    with (
        patch("po_processor.pipeline.orchestrator.DBClient", return_value=mock_db),
        patch(
            "po_processor.pipeline.embedding_cache.ProductEmbeddingCache",
            side_effect=RuntimeError("embedding disabled in test"),
        ),
    ):
        eml_path = create_sample_eml(tmp_path / "test.eml")
        result = run_pipeline(eml_path)

    report = json.loads(result.to_json())

    # Check top-level structure
    assert "email" in report
    assert report["email"]["sender_email"] == "big@supplier.com"

    # Check extraction structure
    assert report["extraction"]["header"]["sales_order_number"] == "SO-C-123"
    assert len(report["extraction"]["line_items"]) == 5

    # Check validation summary
    assert report["validation"]["lines_ready"] == 4
    assert report["validation"]["lines_need_review"] == 1

    # Check review items exist
    assert len(report["validation"]["review_items"]) > 0

    # Verify critical items only for SKU-7
    critical_items = [
        ri for ri in report["validation"]["review_items"]
        if ri["severity"] == "critical" and ri.get("category") == "unknown_sku"
    ]
    assert len(critical_items) == 1
    assert critical_items[0]["raw_sku"] == "SKU-7"
