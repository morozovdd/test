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
from po_processor.models.validation import ActionType, ReviewSeverity
from po_processor.pipeline.validator import _apply_email_overrides, _generate_actions, _run_layer1, validate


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

    # proposed_actions should be present
    assert isinstance(result.proposed_actions, list)
    assert len(result.proposed_actions) > 0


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


# ── Proposed actions tests ────────────────────────────────


def test_actions_new_po(mock_db):
    """New PO → create_po + create_line actions."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="55"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=5000,
                delivery_date="2026-12-01", total_price=5000.0, confidence=0.95,
            ),
            ExtractedLineItem(
                line_number=2, sku_raw="SKU-2", quantity=200,
                delivery_date="2026-12-15", total_price=400.0, confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="small@supplier.com",
            resolved_supplier_id=2,
            resolved_supplier_name="Small Supplier",
        ),
        purchase_order=ResolvedPurchaseOrder(
            raw_reference="55",
            resolved_reference="PO-55",
            resolved_po_id=None,  # New PO — not in DB
        ),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
            ResolvedSKU(raw_sku="SKU-2", resolved_product_id=2, resolved_product_sku="SKU-2",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    validated_lines, _ = _run_layer1(extraction, resolution, mock_db, settings)
    actions = _generate_actions(validated_lines, resolution, mock_db)

    action_types = [a.action for a in actions]
    assert ActionType.CREATE_PO in action_types
    assert action_types.count(ActionType.CREATE_LINE) == 2

    # create_po should be first
    assert actions[0].action == ActionType.CREATE_PO
    assert "PO-55" in actions[0].description
    assert "Small Supplier" in actions[0].description


def test_actions_existing_po_updates(sample_extraction, sample_resolution, mock_db):
    """Existing PO with qty/date changes → update actions."""
    settings = Settings()
    validated_lines, _ = _run_layer1(sample_extraction, sample_resolution, mock_db, settings)
    actions = _generate_actions(validated_lines, sample_resolution, mock_db)

    action_types = [a.action for a in actions]

    # Should NOT have create_po (PO-12 exists)
    assert ActionType.CREATE_PO not in action_types

    # SKU-2: DB qty=200, PO qty=500 → update_qty
    sku2_actions = [a for a in actions if a.sku == "SKU-2"]
    assert any(a.action == ActionType.UPDATE_QTY for a in sku2_actions)

    # SKU-1-3: email override changed date to 2027-02-01 vs DB 2026-01-15 → update_date
    sku13_actions = [a for a in actions if a.sku == "SKU-1-3"]
    assert any(a.action == ActionType.UPDATE_DATE for a in sku13_actions)

    # SKU-3: DB qty=300, PO qty=500 → update_qty
    sku3_actions = [a for a in actions if a.sku == "SKU-3"]
    assert any(a.action == ActionType.UPDATE_QTY for a in sku3_actions)


def test_actions_review_unresolved(mock_db):
    """Unresolved SKU → review action."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="UNKNOWN-X", quantity=100,
                delivery_date="2027-01-01", total_price=100.0, confidence=0.85,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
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
            ResolvedSKU(raw_sku="UNKNOWN-X", resolved_product_id=None, resolved_product_sku=None,
                        match_type=MatchType.UNRESOLVED, match_confidence=0.0,
                        match_explanation="No match found"),
        ],
    )
    settings = Settings()
    validated_lines, _ = _run_layer1(extraction, resolution, mock_db, settings)
    actions = _generate_actions(validated_lines, resolution, mock_db)

    assert len(actions) == 1
    assert actions[0].action == ActionType.REVIEW
    assert "UNKNOWN-X" in actions[0].description
    assert actions[0].sku == "UNKNOWN-X"


# ── Bug fix regression tests ─────────────────────────────


def test_unknown_supplier_blocks_all_lines(mock_db):
    """Fix #2: unknown_supplier CRITICAL must set ready_for_db=False on all lines."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=10000,
                delivery_date="2027-06-15", total_price=10000.0, confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="nobody@unknown.com",
            resolved_supplier_id=None,  # Unknown supplier
            resolved_supplier_name=None,
        ),
        purchase_order=ResolvedPurchaseOrder(
            raw_reference="12", resolved_reference="PO-12", resolved_po_id=1,
        ),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    validated_lines, findings = _run_layer1(extraction, resolution, mock_db, settings)

    # All lines must be blocked
    assert all(not vl.ready_for_db for vl in validated_lines)

    # Actions should all be review
    actions = _generate_actions(validated_lines, resolution, mock_db)
    assert all(a.action == ActionType.REVIEW for a in actions)

    # Global unknown_supplier CRITICAL must be present
    assert any(f.category == "unknown_supplier" and f.severity == ReviewSeverity.CRITICAL for f in findings)


def test_quantity_mismatch_uses_overridden_qty(mock_db):
    """Fix #6: quantity mismatch should use post-override quantity."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=5000,
                delivery_date="2027-06-15", total_price=5000.0, confidence=0.95,
            ),
        ],
        email_overrides=[
            EmailOverride(
                target_sku="SKU-1",
                field="quantity",
                new_value="10000",  # Override to match DB qty exactly
                original_text="corrected qty",
            ),
        ],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="big@supplier.com", resolved_supplier_id=1,
            resolved_supplier_name="Big Supplier",
        ),
        purchase_order=ResolvedPurchaseOrder(
            raw_reference="12", resolved_reference="PO-12", resolved_po_id=1,
        ),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    validated_lines, findings = _run_layer1(extraction, resolution, mock_db, settings)

    # DB qty for SKU-1 on PO-12 is 10000, override sets to 10000 → no mismatch
    qty_findings = [f for f in findings if f.category == "quantity_mismatch"]
    assert len(qty_findings) == 0

    # Override must have been applied
    assert validated_lines[0].quantity == 10000


def test_zip_length_mismatch_raises(mock_db):
    """Fix #5: mismatched line_items/skus lengths must raise ValueError."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(line_number=1, sku_raw="SKU-1", quantity=100,
                              delivery_date="2027-06-15", total_price=100.0, confidence=0.95),
            ExtractedLineItem(line_number=2, sku_raw="SKU-2", quantity=200,
                              delivery_date="2027-06-15", total_price=200.0, confidence=0.95),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(sender_email="big@supplier.com", resolved_supplier_id=1,
                                  resolved_supplier_name="Big Supplier"),
        purchase_order=ResolvedPurchaseOrder(raw_reference="12", resolved_reference="PO-12", resolved_po_id=1),
        skus=[
            # Only 1 SKU for 2 line items
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )
    settings = Settings()
    with pytest.raises(ValueError, match="line items but resolution has"):
        _run_layer1(extraction, resolution, mock_db, settings)


def test_global_l2_critical_blocks_all_lines(mock_db):
    """P1: Layer-2 global CRITICAL (line_number=None) must block all lines."""
    extraction = ExtractionResult(
        header=ExtractedPOHeader(purchasing_reference="12"),
        line_items=[
            ExtractedLineItem(
                line_number=1, sku_raw="SKU-1", quantity=10000,
                delivery_date="2027-06-15", total_price=10000.0, confidence=0.95,
            ),
            ExtractedLineItem(
                line_number=2, sku_raw="SKU-2", quantity=200,
                delivery_date="2027-06-15", total_price=200.0, confidence=0.95,
            ),
        ],
        email_overrides=[],
    )
    resolution = EntityResolutionResult(
        supplier=ResolvedSupplier(
            sender_email="big@supplier.com", resolved_supplier_id=1,
            resolved_supplier_name="Big Supplier",
        ),
        purchase_order=ResolvedPurchaseOrder(
            raw_reference="12", resolved_reference="PO-12", resolved_po_id=1,
        ),
        skus=[
            ResolvedSKU(raw_sku="SKU-1", resolved_product_id=1, resolved_product_sku="SKU-1",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
            ResolvedSKU(raw_sku="SKU-2", resolved_product_id=2, resolved_product_sku="SKU-2",
                        match_type=MatchType.EXACT, match_confidence=1.0, match_explanation="Exact"),
        ],
    )

    # Mock Gemini to return a global CRITICAL (line_number=None)
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps([{
        "severity": "critical",
        "category": "prompt_injection_detected",
        "description": "Extraction compromised by prompt injection",
        "line_number": None,
        "raw_sku": None,
        "suggested_action": "Re-process with sanitized input",
    }])
    mock_client.models.generate_content.return_value = mock_response

    settings = Settings()
    result = validate(extraction, resolution, mock_db, mock_client, settings)

    # All lines must be blocked
    assert all(not vl.ready_for_db for vl in result.validated_lines)
    assert result.lines_ready == 0
    assert result.lines_need_review == 2

    # All proposed actions must be review
    assert all(a.action == ActionType.REVIEW for a in result.proposed_actions)
