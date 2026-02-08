"""Tests for the validation module."""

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
from po_processor.models.resolution import (
    EntityResolutionResult,
    MatchType,
    ResolvedPurchaseOrder,
    ResolvedSKU,
    ResolvedSupplier,
)
from po_processor.models.validation import ReviewSeverity
from po_processor.pipeline.validator import _apply_email_overrides, _run_layer1, validate


@pytest.fixture
def sample_extraction():
    return ExtractionResult(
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
                line_number=3, sku_raw="SKU-2", title=None,
                quantity=500, delivery_date="2026-07-01", total_price=None, confidence=0.9,
            ),
            ExtractedLineItem(
                line_number=4, sku_raw="SKU-3", title=None,
                quantity=500, delivery_date="2025-06-01", total_price=None, confidence=0.9,
            ),
            ExtractedLineItem(
                line_number=5, sku_raw="SKU-7", title="[Secret] product version 4",
                quantity=1000, delivery_date=None, total_price=None, confidence=0.85,
            ),
        ],
        email_overrides=[
            EmailOverride(
                target_sku="SKU-1-3",
                field="delivery_date",
                new_value="2027-02-01",
                original_text="we had to push back the eta for SKU-1-3 even further back to 02/01/2027",
            ),
        ],
    )


@pytest.fixture
def sample_resolution():
    return EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="big@supplier.com",
            resolved_supplier_id=1,
            resolved_supplier_name="Big Supplier",
        ),
        purchase_order=ResolvedPurchaseOrder(
            raw_reference="12",
            resolved_reference="PO-12",
            resolved_po_id=1,
        ),
        skus=[
            ResolvedSKU(
                raw_sku="SKU-13", resolved_product_id=5, resolved_product_sku="SKU-1-3",
                match_type=MatchType.SUPPLIER_SKU, match_confidence=0.95,
                match_explanation="Supplier SKU match",
            ),
            ResolvedSKU(
                raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                match_type=MatchType.EXACT, match_confidence=1.0,
                match_explanation="Exact match",
            ),
            ResolvedSKU(
                raw_sku="SKU-2", resolved_product_id=2, resolved_product_sku="SKU-2",
                match_type=MatchType.EXACT, match_confidence=1.0,
                match_explanation="Exact match",
            ),
            ResolvedSKU(
                raw_sku="SKU-3", resolved_product_id=3, resolved_product_sku="SKU-3",
                match_type=MatchType.EXACT, match_confidence=1.0,
                match_explanation="Exact match",
            ),
            ResolvedSKU(
                raw_sku="SKU-7", resolved_product_id=None, resolved_product_sku=None,
                match_type=MatchType.UNRESOLVED, match_confidence=0.0,
                match_explanation="No match found",
            ),
        ],
    )


def test_apply_email_overrides(sample_extraction):
    overrides = _apply_email_overrides(sample_extraction)
    assert "SKU-1-3" in overrides
    assert overrides["SKU-1-3"]["delivery_date"] == "2027-02-01"


def test_layer1_unknown_sku(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-7 should be CRITICAL unknown_sku
    sku7_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-7")
    assert sku7_line.ready_for_db is False
    critical_findings = [f for f in sku7_line.review_items if f.severity == ReviewSeverity.CRITICAL]
    assert any(f.category == "unknown_sku" for f in critical_findings)


def test_layer1_quantity_change(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-2 should have quantity_mismatch (DB=200, PO=500)
    sku2_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-2")
    qty_findings = [f for f in sku2_line.review_items if f.category == "quantity_mismatch"]
    assert len(qty_findings) == 1
    assert qty_findings[0].severity == ReviewSeverity.WARNING


def test_layer1_date_in_past(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-3 date 2025-06-01 is in the past
    sku3_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-3")
    date_findings = [f for f in sku3_line.review_items if f.category == "date_in_past"]
    assert len(date_findings) == 1


def test_layer1_email_override_applied(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-13 resolves to SKU-1-3, which should get the email override
    sku13_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-13")
    assert sku13_line.delivery_date == "2027-02-01"
    override_findings = [f for f in sku13_line.review_items if f.category == "email_override_applied"]
    assert len(override_findings) == 1


def test_layer1_missing_fields(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-1 has no delivery date
    sku1_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-1")
    missing_date = [f for f in sku1_line.review_items if f.category == "missing_date"]
    assert len(missing_date) == 1


def test_layer1_sku_alias_info(sample_extraction, sample_resolution, mock_db):
    settings = Settings()
    validated_lines, findings = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)

    # SKU-13 → SKU-1-3 via supplier_sku should produce INFO
    sku13_line = next(vl for vl in validated_lines if vl.raw_sku == "SKU-13")
    alias_findings = [f for f in sku13_line.review_items if f.category == "sku_alias_resolved"]
    assert len(alias_findings) == 1
    assert alias_findings[0].severity == ReviewSeverity.INFO


def test_full_validate(sample_extraction, sample_resolution, mock_db):
    """Test full validation with mocked Gemini."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = "[]"  # Gemini agrees with Layer 1
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = validate(sample_extraction, sample_resolution, mock_db, mock_client, settings)

    assert result.purchase_order_id == 1
    assert result.supplier_id == 1
    assert len(result.validated_lines) == 5

    # 4 lines ready (SKU-13, SKU-1, SKU-2, SKU-3), 1 needs review (SKU-7)
    assert result.lines_ready == 4
    assert result.lines_need_review == 1


# ── UOM validation tests ─────────────────────────────────


def test_layer1_missing_uom(mock_db):
    """INFO finding for null UOM."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=100,
                delivery_date="2027-06-15", total_price=100.0, confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(sender_email="big@supplier.com", resolved_supplier_id=1, resolved_supplier_name="Big Supplier"),
        purchase_order=ResolvedPurchaseOrder(raw_reference="12", resolved_reference="PO-12", resolved_po_id=1),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1", match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    validated_lines, findings = _run_layer1(extraction, resolution, mock_db, settings)
    uom_findings = [f for f in findings if f.category == "missing_uom"]
    assert len(uom_findings) == 1
    assert uom_findings[0].severity == ReviewSeverity.INFO


def test_layer1_uom_mismatch(mock_db):
    """WARNING for mixed UOMs across lines."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=100,
                delivery_date="2027-06-15", total_price=100.0,
                unit_of_measure="pcs", confidence=0.95,
            ),
            ExtractedLineItem(
                line_number=2, sku_raw="SKU-2", quantity=200,
                delivery_date="2027-06-15", total_price=200.0,
                unit_of_measure="kg", confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(sender_email="big@supplier.com", resolved_supplier_id=1, resolved_supplier_name="Big Supplier"),
        purchase_order=ResolvedPurchaseOrder(raw_reference="12", resolved_reference="PO-12", resolved_po_id=1),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1", match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
            ResolvedSKU(raw_sku="SKU-2", resolved_product_id=2, resolved_product_sku="SKU-2", match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    validated_lines, findings = _run_layer1(extraction, resolution, mock_db, settings)
    uom_findings = [f for f in findings if f.category == "uom_mismatch"]
    assert len(uom_findings) == 1
    assert uom_findings[0].severity == ReviewSeverity.WARNING


# ── Supplier domain match validation test ─────────────────


def test_layer1_supplier_domain_match(mock_db):
    """WARNING for domain-only supplier match."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=100,
                delivery_date="2027-06-15", total_price=100.0, confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="logistics@supplier.com",
            resolved_supplier_id=1,
            resolved_supplier_name="Big Supplier",
            match_confidence=0.85,
            match_type="domain",
        ),
        purchase_order=ResolvedPurchaseOrder(raw_reference="12", resolved_reference="PO-12", resolved_po_id=1),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1", match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    _, findings = _run_layer1(extraction, resolution, mock_db, settings)
    domain_findings = [f for f in findings if f.category == "supplier_domain_match"]
    assert len(domain_findings) == 1
    assert domain_findings[0].severity == ReviewSeverity.WARNING
