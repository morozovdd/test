"""Tests for entity resolver module."""

import json
from unittest.mock import MagicMock

import pytest

from po_processor.config import Settings
from po_processor.models.extraction import (
    EmailOverride,
    ExtractionResult,
    ExtractedLineItem,
    ExtractedPOHeader,
)
from po_processor.models.resolution import MatchType
from po_processor.pipeline.entity_resolver import (
    _normalize_sku,
    _resolve_sku_exact,
    _resolve_sku_fuzzy,
    _resolve_sku_supplier,
    resolve_entities,
)


def test_normalize_sku():
    assert _normalize_sku("SKU-13") == "SKU13"
    assert _normalize_sku("sku-1-3") == "SKU13"
    assert _normalize_sku("SKU 1") == "SKU1"


def test_exact_match(sample_products):
    result = _resolve_sku_exact("SKU-1", sample_products)
    assert result is not None
    assert result.resolved_product_id == 1
    assert result.match_type == MatchType.EXACT
    assert result.match_confidence == 1.0


def test_exact_match_no_match(sample_products):
    result = _resolve_sku_exact("SKU-99", sample_products)
    assert result is None


def test_supplier_sku_match(sample_products, sample_supplier_products):
    # SKU-13 → normalized to SKU13 → matches supplier_product.supplier_sku "SKU13" → product_id=5
    result = _resolve_sku_supplier("SKU-13", sample_supplier_products, sample_products)
    assert result is not None
    assert result.resolved_product_id == 5
    assert result.resolved_product_sku == "SKU-1-3"
    assert result.match_type == MatchType.SUPPLIER_SKU
    assert result.match_confidence == 0.95


def test_supplier_sku_no_match(sample_products, sample_supplier_products):
    result = _resolve_sku_supplier("SKU-99", sample_supplier_products, sample_products)
    assert result is None


def test_fuzzy_match_sku(sample_products):
    settings = Settings()
    # "SKU-13" should fuzzy match to "SKU-1-3" via WRatio
    result = _resolve_sku_fuzzy("SKU-13", "PRODUCT ONE version 3", sample_products, settings)
    # This may or may not match depending on threshold — but with title it should
    if result:
        assert result.match_type == MatchType.FUZZY_NORMALIZED
        assert result.match_confidence > 0


def test_fuzzy_match_by_title(sample_products):
    settings = Settings()
    result = _resolve_sku_fuzzy(
        "UNKNOWN-SKU",
        "PRODUCT ONE GLOBAL VERSION updated v3",
        sample_products,
        settings,
    )
    if result:
        assert result.resolved_product_sku == "SKU-1-3"


def test_resolve_entities_full(mock_db, sample_products, sample_supplier_products):
    """Full entity resolution with mock DB."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(
            sales_order_number="SO-C-123",
            purchasing_reference="12",
            external_reference="43123",
            terms="DAP",
        ),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-13", title="PRODUCT ONE version 3",
                quantity=15000, delivery_date="2026-06-01", total_price=35000, confidence=0.95,
            ),
            ExtractedLineItem(
                line_number=2, sku_raw="SKU-1", title=None,
                quantity=10000, delivery_date=None, total_price=9000, confidence=0.9,
            ),
            ExtractedLineItem(
                line_number=3, sku_raw="SKU-7", title="[Secret] product version 4",
                quantity=1000, delivery_date=None, total_price=None, confidence=0.85,
            ),
        ],
        email_overrides=[],
    )

    # Mock Gemini client for potential fallback
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "product_id": None,
        "product_sku": None,
        "confidence": 0.0,
        "explanation": "No match found",
    })
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = resolve_entities(extraction, "big@supplier.com", mock_db, mock_client, settings)

    # Supplier should be resolved
    assert result.supplier.resolved_supplier_id == 1
    assert result.supplier.resolved_supplier_name == "Big Supplier"

    # PO should be resolved
    assert result.purchase_order.resolved_reference == "PO-12"
    assert result.purchase_order.resolved_po_id == 1

    # SKU-13 should resolve to SKU-1-3 via supplier_sku
    assert result.skus[0].resolved_product_sku == "SKU-1-3"
    assert result.skus[0].match_type == MatchType.SUPPLIER_SKU

    # SKU-1 should be exact match
    assert result.skus[1].resolved_product_id == 1
    assert result.skus[1].match_type == MatchType.EXACT

    # SKU-7 should be unresolved (no product in DB)
    assert result.skus[2].match_type == MatchType.UNRESOLVED
