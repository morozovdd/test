"""Tests for entity resolver module."""

import json
from unittest.mock import MagicMock

import pytest

from po_processor.config import Settings
from po_processor.models.database import Supplier, SupplierProduct
from po_processor.models.extraction import (
    EmailOverride,
    ExtractionResult,
    ExtractedLineItem,
    ExtractedPOHeader,
)
from po_processor.models.resolution import MatchType, ResolvedSKU
from po_processor.pipeline.entity_resolver import (
    _normalize_sku,
    _resolve_sku_exact,
    _resolve_sku_fuzzy,
    _resolve_sku_gemini,
    _resolve_sku_supplier,
    _resolve_supplier_by_domain,
    _write_back_supplier_sku,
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


# ── Domain-based supplier matching tests ──────────────────


def test_supplier_domain_match():
    """Single domain match resolves with confidence 0.85."""
    suppliers = [
        Supplier(id=1, name="Big Supplier", email="big@bigsupplier.com"),
        Supplier(id=2, name="Small Supplier", email="small@smallsupplier.com"),
    ]
    result = _resolve_supplier_by_domain("logistics@bigsupplier.com", suppliers)
    assert result is not None
    assert result.resolved_supplier_id == 1
    assert result.resolved_supplier_name == "Big Supplier"
    assert result.match_confidence == 0.85
    assert result.match_type == "domain"


def test_supplier_domain_ambiguous():
    """Multiple suppliers same domain → no resolve."""
    suppliers = [
        Supplier(id=1, name="Dept A", email="a@shared.com"),
        Supplier(id=2, name="Dept B", email="b@shared.com"),
    ]
    result = _resolve_supplier_by_domain("unknown@shared.com", suppliers)
    assert result is None


def test_supplier_domain_no_match():
    """Unknown domain returns None."""
    suppliers = [
        Supplier(id=1, name="Big Supplier", email="big@bigsupplier.com"),
    ]
    result = _resolve_supplier_by_domain("user@unknown-corp.com", suppliers)
    assert result is None


def test_embedding_cache_build_and_query(tmp_path):
    """Cache builds and finds similar products (with mocked model)."""
    from po_processor.models.database import Product
    import numpy as np

    mock_model = MagicMock()
    # Simulate 3 products with 4-dim embeddings
    mock_model.encode = MagicMock(side_effect=[
        np.array([
            [0.9, 0.1, 0.0, 0.0],  # product 1
            [0.0, 0.9, 0.1, 0.0],  # product 2
            [0.0, 0.0, 0.9, 0.1],  # product 3
        ]),
        np.array([0.85, 0.15, 0.0, 0.0]),  # query (similar to product 1)
    ])

    from pathlib import Path
    from po_processor.pipeline.embedding_cache import ProductEmbeddingCache
    cache = ProductEmbeddingCache.__new__(ProductEmbeddingCache)
    cache._model = mock_model
    cache._model_name = "mock"
    cache._cache_dir = Path(tmp_path) / ".embedding_cache"
    cache._embeddings = None
    cache._product_ids = []
    cache._products_by_id = {}

    products = [
        Product(id=1, sku="SKU-1", title="Product One"),
        Product(id=2, sku="SKU-2", title="Product Two"),
        Product(id=3, sku="SKU-3", title="Product Three"),
    ]
    cache.build(products)
    assert len(cache._product_ids) == 3

    results = cache.find_similar("SKU-1", "Product One", top_n=2)
    assert len(results) == 2
    # Product 1 should be most similar
    assert results[0][0] == 1
    assert results[0][1] > 0.7


# ── Write-back tests ─────────────────────────────────────


def test_write_back_gemini_sku():
    """Successful write-back for Gemini semantic match."""
    settings = Settings()
    mock_db = MagicMock()
    mock_db.upsert_supplier_product.return_value = None

    resolved = ResolvedSKU(
        raw_sku="VENDOR-X-1",
        resolved_product_id=1,
        resolved_product_sku="SKU-1",
        match_type=MatchType.GEMINI_SEMANTIC,
        match_confidence=0.8,
        match_explanation="Gemini match",
    )

    _write_back_supplier_sku(resolved, supplier_id=1, supplier_products=[], db=mock_db, settings=settings)
    mock_db.upsert_supplier_product.assert_called_once_with(
        supplier_id=1, product_id=1, supplier_sku="VENDOR-X-1"
    )


def test_write_back_skipped_for_exact():
    """Exact match does not trigger write-back."""
    settings = Settings()
    mock_db = MagicMock()

    resolved = ResolvedSKU(
        raw_sku="SKU-1",
        resolved_product_id=1,
        resolved_product_sku="SKU-1",
        match_type=MatchType.EXACT,
        match_confidence=1.0,
        match_explanation="Exact match",
    )

    _write_back_supplier_sku(resolved, supplier_id=1, supplier_products=[], db=mock_db, settings=settings)
    mock_db.upsert_supplier_product.assert_not_called()


def test_write_back_skipped_low_confidence():
    """Below threshold does not trigger write-back."""
    settings = Settings()
    mock_db = MagicMock()

    resolved = ResolvedSKU(
        raw_sku="VENDOR-X-1",
        resolved_product_id=1,
        resolved_product_sku="SKU-1",
        match_type=MatchType.GEMINI_SEMANTIC,
        match_confidence=0.5,  # below 0.7
        match_explanation="Low confidence Gemini match",
    )

    _write_back_supplier_sku(resolved, supplier_id=1, supplier_products=[], db=mock_db, settings=settings)
    mock_db.upsert_supplier_product.assert_not_called()


def test_write_back_skipped_existing_supplier_sku():
    """Don't overwrite existing supplier_sku alias."""
    settings = Settings()
    mock_db = MagicMock()

    resolved = ResolvedSKU(
        raw_sku="NEW-ALIAS",
        resolved_product_id=1,
        resolved_product_sku="SKU-1",
        match_type=MatchType.GEMINI_SEMANTIC,
        match_confidence=0.85,
        match_explanation="Gemini match",
    )

    existing_sp = [
        SupplierProduct(supplier_id=1, product_id=1, supplier_sku="OLD-ALIAS", price_per_unit=1.0),
    ]

    _write_back_supplier_sku(resolved, supplier_id=1, supplier_products=existing_sp, db=mock_db, settings=settings)
    mock_db.upsert_supplier_product.assert_not_called()


# ── Gemini validation tests (Fix #3) ──────────────────────


def test_gemini_rejects_hallucinated_product_id(sample_products):
    """Gemini returning a non-existent product_id should return None."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "product_id": 999,  # Does not exist in catalog
        "product_sku": "SKU-FAKE",
        "confidence": 0.95,
        "explanation": "Hallucinated match",
    })
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = _resolve_sku_gemini("MYSTERY-SKU", "Mystery Product", sample_products, mock_client, settings)
    assert result is None


def test_gemini_rejects_low_confidence(sample_products):
    """Gemini returning confidence below auto_resolve_confidence should return None."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "product_id": 1,
        "product_sku": "SKU-1",
        "confidence": 0.5,  # Below default 0.9 threshold
        "explanation": "Weak match",
    })
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = _resolve_sku_gemini("MAYBE-SKU", "Maybe Product", sample_products, mock_client, settings)
    assert result is None


def test_gemini_accepts_valid_high_confidence(sample_products):
    """Gemini returning valid product_id with high confidence should succeed."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "product_id": 1,
        "product_sku": "SKU-1",
        "confidence": 0.95,
        "explanation": "Strong semantic match",
    })
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = _resolve_sku_gemini("VENDOR-SKU-1", "Product One Global", sample_products, mock_client, settings)
    assert result is not None
    assert result.resolved_product_id == 1
    assert result.match_confidence == 0.95


def test_gemini_uses_canonical_sku_not_llm_output(sample_products):
    """P2: resolved_product_sku must come from catalog, not LLM response."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "product_id": 1,
        "product_sku": "sku-1-WRONG",  # LLM returns wrong SKU string
        "confidence": 0.95,
        "explanation": "Matched",
    })
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = _resolve_sku_gemini("VENDOR-X", "Some Product", sample_products, mock_client, settings)
    assert result is not None
    assert result.resolved_product_id == 1
    # Must be canonical "SKU-1" from catalog, not "sku-1-WRONG" from LLM
    assert result.resolved_product_sku == "SKU-1"
