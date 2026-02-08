"""Two-layer validation agent.

Layer 1: Deterministic business rules (always runs)
Layer 2: Gemini cross-validation (one call)
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime

from google import genai
from google.genai import types

from po_processor.config import Settings
from po_processor.db.client import DBClient
from po_processor.models.database import PurchaseOrderLine
from po_processor.models.extraction import ExtractionResult
from po_processor.models.resolution import (
    EntityResolutionResult,
    MatchType,
    ResolvedSKU,
)
from po_processor.models.validation import (
    ReviewItem,
    ReviewSeverity,
    ValidatedLineItem,
    ValidationResult,
)
from po_processor.prompts.validation import build_validation_prompt

try:
    from langfuse import observe
except Exception:
    def observe(**_kw):  # type: ignore[misc]
        def _id(fn): return fn
        return _id

logger = logging.getLogger(__name__)


def _apply_email_overrides(
    extraction: ExtractionResult,
) -> dict[str, dict[str, str]]:
    """Build a map of SKU → {field: new_value} from email overrides.

    Returns a dict keyed by the target_sku from the override.
    """
    overrides: dict[str, dict[str, str]] = {}
    for ov in extraction.email_overrides:
        if ov.target_sku not in overrides:
            overrides[ov.target_sku] = {}
        overrides[ov.target_sku][ov.field] = ov.new_value
    return overrides


def _run_layer1(
    extraction: ExtractionResult,
    resolution: EntityResolutionResult,
    db: DBClient,
    settings: Settings,
) -> tuple[list[ValidatedLineItem], list[ReviewItem]]:
    """Layer 1: Deterministic business rules."""
    review_items: list[ReviewItem] = []
    validated_lines: list[ValidatedLineItem] = []

    # Get existing PO lines from DB
    existing_lines: list[PurchaseOrderLine] = []
    if resolution.purchase_order.resolved_po_id:
        existing_lines = db.get_po_lines(resolution.purchase_order.resolved_po_id)

    # Build product_id → existing lines lookup
    existing_by_product: dict[int, list[PurchaseOrderLine]] = {}
    for el in existing_lines:
        existing_by_product.setdefault(el.product_id, []).append(el)

    # Build email overrides map
    overrides = _apply_email_overrides(extraction)

    # Check supplier match
    if resolution.supplier.resolved_supplier_id is None:
        review_items.append(
            ReviewItem(
                severity=ReviewSeverity.CRITICAL,
                category="unknown_supplier",
                description=f"Sender email '{resolution.supplier.sender_email}' does not match any known supplier",
                suggested_action="Manually verify sender and assign supplier",
            )
        )
    elif resolution.supplier.match_type == "domain":
        review_items.append(
            ReviewItem(
                severity=ReviewSeverity.WARNING,
                category="supplier_domain_match",
                description=(
                    f"Supplier '{resolution.supplier.resolved_supplier_name}' matched by email domain only "
                    f"(sender: '{resolution.supplier.sender_email}', confidence: {resolution.supplier.match_confidence:.2f})"
                ),
                suggested_action="Verify this is the correct supplier",
            )
        )

    today = date.today()

    for line, sku_resolution in zip(extraction.line_items, resolution.skus):
        vline = ValidatedLineItem(
            line_number=line.line_number,
            raw_sku=line.sku_raw,
            resolved_product_id=sku_resolution.resolved_product_id,
            resolved_product_sku=sku_resolution.resolved_product_sku,
            quantity=line.quantity,
            delivery_date=line.delivery_date,
            total_price=line.total_price,
            title=line.title,
            unit_of_measure=line.unit_of_measure,
            ready_for_db=True,  # Will be set to False if critical issues found
        )

        line_reviews: list[ReviewItem] = []

        # ── Check: Unknown SKU ────────────────────────────
        if sku_resolution.match_type == MatchType.UNRESOLVED:
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.CRITICAL,
                    category="unknown_sku",
                    description=f"SKU '{line.sku_raw}' could not be matched to any product in the catalog",
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                    suggested_action="Manually identify product or add to catalog",
                )
            )
            vline.ready_for_db = False

        # ── Check: SKU alias resolved ─────────────────────
        elif sku_resolution.match_type in (MatchType.SUPPLIER_SKU, MatchType.FUZZY_NORMALIZED, MatchType.EMBEDDING, MatchType.GEMINI_SEMANTIC):
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.INFO,
                    category="sku_alias_resolved",
                    description=(
                        f"SKU '{line.sku_raw}' resolved to '{sku_resolution.resolved_product_sku}' "
                        f"via {sku_resolution.match_type.value} (confidence={sku_resolution.match_confidence:.2f}): "
                        f"{sku_resolution.match_explanation}"
                    ),
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                )
            )

        # ── Check: Quantity changes ───────────────────────
        if sku_resolution.resolved_product_id and line.quantity is not None:
            existing = existing_by_product.get(sku_resolution.resolved_product_id, [])
            if existing:
                # Sum all existing lines for this product
                db_total_qty = sum(el.quantity for el in existing)

                if db_total_qty != line.quantity:
                    ratio = line.quantity / db_total_qty if db_total_qty > 0 else float("inf")

                    if ratio > settings.quantity_extreme_multiplier or (ratio < 1 / settings.quantity_extreme_multiplier and ratio > 0):
                        severity = ReviewSeverity.CRITICAL
                        desc_suffix = f" — EXTREME change (ratio={ratio:.1f}x), possible data entry error"
                    else:
                        severity = ReviewSeverity.WARNING
                        change_pct = ((line.quantity - db_total_qty) / db_total_qty) * 100
                        desc_suffix = f" — PO revision ({change_pct:+.0f}%)"

                    line_reviews.append(
                        ReviewItem(
                            severity=severity,
                            category="quantity_mismatch",
                            description=(
                                f"SKU '{sku_resolution.resolved_product_sku}': "
                                f"DB qty={db_total_qty} → PO qty={line.quantity}"
                                f"{desc_suffix}"
                            ),
                            line_number=line.line_number,
                            raw_sku=line.sku_raw,
                            suggested_action=f"Update quantity from {db_total_qty} to {line.quantity}" if severity == ReviewSeverity.WARNING else "Verify quantity with supplier before updating",
                        )
                    )

                    if severity == ReviewSeverity.CRITICAL:
                        vline.ready_for_db = False

        # ── Check: Email overrides ────────────────────────
        # Try matching by resolved SKU or raw SKU
        sku_keys = [line.sku_raw]
        if sku_resolution.resolved_product_sku:
            sku_keys.append(sku_resolution.resolved_product_sku)

        for sku_key in sku_keys:
            if sku_key in overrides:
                for field_name, new_value in overrides[sku_key].items():
                    if field_name == "delivery_date":
                        vline.delivery_date = new_value
                    elif field_name == "quantity":
                        vline.quantity = int(new_value)

                    line_reviews.append(
                        ReviewItem(
                            severity=ReviewSeverity.INFO,
                            category="email_override_applied",
                            description=(
                                f"Email override applied: SKU '{sku_key}' "
                                f"field '{field_name}' set to '{new_value}'"
                            ),
                            line_number=line.line_number,
                            raw_sku=line.sku_raw,
                        )
                    )
                break  # Only apply overrides once

        # ── Check: Date in past ───────────────────────────
        check_date = vline.delivery_date  # Use potentially overridden date
        if check_date:
            try:
                parsed_date = datetime.strptime(check_date, "%Y-%m-%d").date()
                if parsed_date < today:
                    line_reviews.append(
                        ReviewItem(
                            severity=ReviewSeverity.WARNING,
                            category="date_in_past",
                            description=f"Delivery date {check_date} is in the past (today={today.isoformat()})",
                            line_number=line.line_number,
                            raw_sku=line.sku_raw,
                            suggested_action="Confirm delivery date with supplier",
                        )
                    )
            except ValueError:
                line_reviews.append(
                    ReviewItem(
                        severity=ReviewSeverity.WARNING,
                        category="invalid_date",
                        description=f"Could not parse delivery date: '{check_date}'",
                        line_number=line.line_number,
                        raw_sku=line.sku_raw,
                    )
                )

        # ── Check: Missing date ───────────────────────────
        if not vline.delivery_date:
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.WARNING,
                    category="missing_date",
                    description=f"No delivery date for line {line.line_number} (SKU: {line.sku_raw})",
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                )
            )

        # ── Check: Missing price ──────────────────────────
        if line.total_price is None:
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.WARNING,
                    category="missing_price",
                    description=f"No total price for line {line.line_number} (SKU: {line.sku_raw})",
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                )
            )

        # ── Check: Missing UOM ───────────────────────────
        if line.unit_of_measure is None:
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.INFO,
                    category="missing_uom",
                    description=f"No unit of measure for line {line.line_number} (SKU: {line.sku_raw})",
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                )
            )

        # ── Check: New PO line (product not in existing PO) ──
        if (
            sku_resolution.resolved_product_id
            and sku_resolution.resolved_product_id not in existing_by_product
            and resolution.purchase_order.resolved_po_id
        ):
            line_reviews.append(
                ReviewItem(
                    severity=ReviewSeverity.INFO,
                    category="new_po_line",
                    description=(
                        f"Product '{sku_resolution.resolved_product_sku}' is not in existing PO lines — "
                        f"this is a new addition to {resolution.purchase_order.resolved_reference}"
                    ),
                    line_number=line.line_number,
                    raw_sku=line.sku_raw,
                )
            )

        vline.review_items = line_reviews
        review_items.extend(line_reviews)
        validated_lines.append(vline)

    # ── Cross-line check: UOM mismatch ────────────────────
    uoms = {vl.unit_of_measure for vl in validated_lines if vl.unit_of_measure}
    if len(uoms) > 1:
        review_items.append(
            ReviewItem(
                severity=ReviewSeverity.WARNING,
                category="uom_mismatch",
                description=f"Multiple units of measure across lines: {', '.join(sorted(uoms))}",
                suggested_action="Verify that mixed UOMs are intentional",
            )
        )

    return validated_lines, review_items


def _run_layer2(
    extraction: ExtractionResult,
    resolution: EntityResolutionResult,
    db_state: dict,
    layer1_findings: list[ReviewItem],
    client: genai.Client,
    settings: Settings,
) -> list[ReviewItem]:
    """Layer 2: Gemini cross-validation."""
    prompt = build_validation_prompt(
        extraction_json=extraction.model_dump_json(indent=2),
        resolution_json=resolution.model_dump_json(indent=2),
        db_state_json=json.dumps(db_state, indent=2, default=str),
        layer1_findings_json=json.dumps(
            [ri.model_dump() for ri in layer1_findings], indent=2
        ),
    )

    for attempt in range(settings.gemini_max_retries):
        try:
            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.0,
                ),
            )

            findings_data = json.loads(response.text)

            # Handle case where response is a dict with a key containing the array
            if isinstance(findings_data, dict):
                # Try common keys
                for key in ("findings", "items", "results"):
                    if key in findings_data:
                        findings_data = findings_data[key]
                        break
                else:
                    findings_data = []

            gemini_findings: list[ReviewItem] = []
            for f in findings_data:
                try:
                    gemini_findings.append(ReviewItem(**f))
                except Exception as e:
                    logger.warning("Failed to parse Gemini finding: %s — %s", f, e)

            logger.info("Gemini cross-validation returned %d findings", len(gemini_findings))
            return gemini_findings

        except Exception as e:
            if attempt < settings.gemini_max_retries - 1:
                delay = settings.gemini_retry_base_delay * (2**attempt)
                logger.warning("Gemini validation failed (attempt %d), retrying: %s", attempt + 1, e)
                time.sleep(delay)
            else:
                logger.error("Gemini cross-validation failed: %s", e)
                return []

    return []


@observe(name="validation")
def validate(
    extraction: ExtractionResult,
    resolution: EntityResolutionResult,
    db: DBClient,
    client: genai.Client,
    settings: Settings,
) -> ValidationResult:
    """Run both validation layers and produce final result."""
    # Layer 1: Deterministic rules
    validated_lines, layer1_findings = _run_layer1(extraction, resolution, db, settings)
    logger.info("Layer 1 produced %d findings", len(layer1_findings))

    # Build DB state for Layer 2
    db_state: dict = {"existing_po_lines": []}
    if resolution.purchase_order.resolved_po_id:
        po_lines = db.get_po_lines(resolution.purchase_order.resolved_po_id)
        db_state["existing_po_lines"] = [
            pl.model_dump() for pl in po_lines
        ]

    # Layer 2: Gemini cross-validation
    layer2_findings = _run_layer2(
        extraction, resolution, db_state, layer1_findings, client, settings
    )

    # Merge findings — Layer 2 findings are additive (new or disagreements)
    all_findings = layer1_findings + layer2_findings

    # Re-evaluate line readiness based on all findings
    for vline in validated_lines:
        # Check if any CRITICAL findings were added by Layer 2 for this line
        for f in layer2_findings:
            if f.line_number == vline.line_number and f.severity == ReviewSeverity.CRITICAL:
                vline.ready_for_db = False
                vline.review_items.append(f)

    lines_ready = sum(1 for vl in validated_lines if vl.ready_for_db)
    lines_need_review = sum(1 for vl in validated_lines if not vl.ready_for_db)

    return ValidationResult(
        purchase_order_id=resolution.purchase_order.resolved_po_id,
        supplier_id=resolution.supplier.resolved_supplier_id,
        po_reference=resolution.purchase_order.resolved_reference,
        validated_lines=validated_lines,
        review_items=all_findings,
        summary=(
            f"Processed {len(validated_lines)} lines: "
            f"{lines_ready} ready for DB, {lines_need_review} need human review. "
            f"Total findings: {len(all_findings)} "
            f"({sum(1 for f in all_findings if f.severity == ReviewSeverity.CRITICAL)} critical, "
            f"{sum(1 for f in all_findings if f.severity == ReviewSeverity.WARNING)} warnings, "
            f"{sum(1 for f in all_findings if f.severity == ReviewSeverity.INFO)} info)"
        ),
        lines_ready=lines_ready,
        lines_need_review=lines_need_review,
    )
