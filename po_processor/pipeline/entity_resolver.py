"""Hybrid entity resolution: deterministic cascade → Gemini semantic fallback.

SKU resolution cascade:
  1. Exact match: raw_sku == product.sku
  2. Supplier SKU lookup: raw_sku matches supplier_product.supplier_sku (exact + normalized)
  3. RapidFuzz fuzzy match: SKU-to-SKU + title-to-title scoring
  4. Gemini semantic fallback: for truly ambiguous cases
"""

from __future__ import annotations

import logging
import re
import time

from google import genai
from google.genai import types
from rapidfuzz import fuzz, process

from po_processor.config import Settings
from po_processor.db.client import DBClient
from po_processor.models.database import Product, SupplierProduct
from po_processor.models.extraction import ExtractionResult
try:
    from langfuse import observe
except Exception:
    def observe(**_kw):  # type: ignore[misc]
        def _id(fn): return fn
        return _id

from po_processor.models.resolution import (
    EntityResolutionResult,
    MatchType,
    ResolvedPurchaseOrder,
    ResolvedSKU,
    ResolvedSupplier,
)

logger = logging.getLogger(__name__)


def _normalize_sku(sku: str) -> str:
    """Normalize a SKU by removing all non-alphanumeric characters and uppercasing."""
    return re.sub(r"[^A-Z0-9]", "", sku.upper())


def _resolve_sku_exact(
    raw_sku: str,
    products: list[Product],
) -> ResolvedSKU | None:
    """Step 1: Exact match against product.sku."""
    for p in products:
        if p.sku == raw_sku:
            return ResolvedSKU(
                raw_sku=raw_sku,
                resolved_product_id=p.id,
                resolved_product_sku=p.sku,
                match_type=MatchType.EXACT,
                match_confidence=1.0,
                match_explanation=f"Exact SKU match: '{raw_sku}' == product.sku '{p.sku}'",
            )
    return None


def _resolve_sku_supplier(
    raw_sku: str,
    supplier_products: list[SupplierProduct],
    products: list[Product],
) -> ResolvedSKU | None:
    """Step 2: Supplier SKU lookup (exact + normalized)."""
    normalized_raw = _normalize_sku(raw_sku)
    products_by_id = {p.id: p for p in products}

    for sp in supplier_products:
        if sp.supplier_sku is None:
            continue

        # Exact supplier_sku match
        if sp.supplier_sku == raw_sku:
            product = products_by_id.get(sp.product_id)
            if product:
                return ResolvedSKU(
                    raw_sku=raw_sku,
                    resolved_product_id=product.id,
                    resolved_product_sku=product.sku,
                    match_type=MatchType.SUPPLIER_SKU,
                    match_confidence=0.95,
                    match_explanation=(
                        f"Exact supplier_sku match: '{raw_sku}' == supplier_product.supplier_sku '{sp.supplier_sku}' "
                        f"→ product '{product.sku}'"
                    ),
                )

        # Normalized supplier_sku match
        if _normalize_sku(sp.supplier_sku) == normalized_raw:
            product = products_by_id.get(sp.product_id)
            if product:
                return ResolvedSKU(
                    raw_sku=raw_sku,
                    resolved_product_id=product.id,
                    resolved_product_sku=product.sku,
                    match_type=MatchType.SUPPLIER_SKU,
                    match_confidence=0.95,
                    match_explanation=(
                        f"Normalized supplier_sku match: normalize('{raw_sku}')='{normalized_raw}' "
                        f"== normalize('{sp.supplier_sku}')='{_normalize_sku(sp.supplier_sku)}' "
                        f"→ product '{product.sku}'"
                    ),
                )
    return None


def _resolve_sku_fuzzy(
    raw_sku: str,
    raw_title: str | None,
    products: list[Product],
    settings: Settings,
) -> ResolvedSKU | None:
    """Step 3: RapidFuzz fuzzy matching on SKU and title."""
    if not products:
        return None

    # a) SKU-to-SKU matching
    product_skus = {p.sku: p for p in products}
    sku_match = process.extractOne(
        raw_sku,
        list(product_skus.keys()),
        scorer=fuzz.WRatio,
        score_cutoff=settings.fuzzy_match_threshold,
    )

    if sku_match:
        matched_sku, score, _ = sku_match
        product = product_skus[matched_sku]

        # If title is available, boost confidence with title matching
        if raw_title:
            title_score = fuzz.token_sort_ratio(raw_title, product.title)
            combined_confidence = min(1.0, (score / 100.0 * 0.6 + title_score / 100.0 * 0.4))
        else:
            combined_confidence = score / 100.0

        return ResolvedSKU(
            raw_sku=raw_sku,
            resolved_product_id=product.id,
            resolved_product_sku=product.sku,
            match_type=MatchType.FUZZY_NORMALIZED,
            match_confidence=round(combined_confidence, 3),
            match_explanation=(
                f"Fuzzy SKU match: '{raw_sku}' ≈ '{matched_sku}' (score={score:.1f})"
                + (f", title_score={title_score:.1f}" if raw_title else "")
            ),
        )

    # b) Title-only matching (if SKU match failed but we have a title)
    if raw_title:
        product_titles = {p.title: p for p in products if p.title and p.title != "-"}
        if product_titles:
            title_match = process.extractOne(
                raw_title,
                list(product_titles.keys()),
                scorer=fuzz.token_sort_ratio,
                score_cutoff=settings.fuzzy_title_threshold,
            )
            if title_match:
                matched_title, score, _ = title_match
                product = product_titles[matched_title]
                return ResolvedSKU(
                    raw_sku=raw_sku,
                    resolved_product_id=product.id,
                    resolved_product_sku=product.sku,
                    match_type=MatchType.FUZZY_NORMALIZED,
                    match_confidence=round(score / 100.0 * 0.8, 3),  # discount for title-only
                    match_explanation=(
                        f"Fuzzy title match: '{raw_title}' ≈ '{matched_title}' (score={score:.1f})"
                    ),
                )

    return None


def _resolve_sku_gemini(
    raw_sku: str,
    raw_title: str | None,
    products: list[Product],
    client: genai.Client,
    settings: Settings,
) -> ResolvedSKU | None:
    """Step 4: Gemini semantic fallback for unresolved SKUs."""
    catalog = "\n".join(
        f"  - id={p.id}, sku='{p.sku}', title='{p.title}'" for p in products
    )

    prompt = f"""You are matching a SKU from a purchase order to a product catalog.

Purchase Order SKU: "{raw_sku}"
Purchase Order Title: "{raw_title or 'N/A'}"

Product Catalog:
{catalog}

If this SKU clearly matches one product, respond with ONLY the JSON:
{{"product_id": <id>, "product_sku": "<sku>", "confidence": <0.0-1.0>, "explanation": "<why>"}}

If no confident match exists, respond with:
{{"product_id": null, "product_sku": null, "confidence": 0.0, "explanation": "<why no match>"}}"""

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

            import json
            data = json.loads(response.text)

            if data.get("product_id") is not None:
                return ResolvedSKU(
                    raw_sku=raw_sku,
                    resolved_product_id=data["product_id"],
                    resolved_product_sku=data.get("product_sku"),
                    match_type=MatchType.GEMINI_SEMANTIC,
                    match_confidence=float(data.get("confidence", 0.7)),
                    match_explanation=f"Gemini semantic match: {data.get('explanation', '')}",
                )
            return None

        except Exception as e:
            if attempt < settings.gemini_max_retries - 1:
                delay = settings.gemini_retry_base_delay * (2**attempt)
                logger.warning("Gemini SKU resolution failed (attempt %d), retrying: %s", attempt + 1, e)
                time.sleep(delay)
            else:
                logger.error("Gemini SKU resolution failed after all retries: %s", e)
                return None


@observe(name="entity_resolution")
def resolve_entities(
    extraction: ExtractionResult,
    sender_email: str,
    db: DBClient,
    client: genai.Client,
    settings: Settings,
) -> EntityResolutionResult:
    """Run the full entity resolution pipeline."""
    # Load all reference data from DB
    products = db.get_all_products()
    suppliers = db.get_all_suppliers()
    all_supplier_products = db.get_all_supplier_products()

    # ── Resolve supplier ──────────────────────────────────────
    resolved_supplier = ResolvedSupplier(sender_email=sender_email)
    for s in suppliers:
        if s.email.lower() == sender_email.lower():
            resolved_supplier.resolved_supplier_id = s.id
            resolved_supplier.resolved_supplier_name = s.name
            resolved_supplier.match_confidence = 1.0
            break

    # Filter supplier_products to matched supplier
    supplier_products = []
    if resolved_supplier.resolved_supplier_id:
        supplier_products = [
            sp
            for sp in all_supplier_products
            if sp.supplier_id == resolved_supplier.resolved_supplier_id
        ]

    # ── Resolve purchase order ────────────────────────────────
    raw_ref = extraction.header.purchasing_reference or ""
    normalized_ref = f"{settings.po_reference_prefix}{raw_ref}" if raw_ref else ""

    resolved_po = ResolvedPurchaseOrder(
        raw_reference=raw_ref,
        resolved_reference=normalized_ref,
    )

    if normalized_ref:
        po = db.get_po_by_reference(normalized_ref)
        if po:
            resolved_po.resolved_po_id = po.id
            resolved_po.match_confidence = 1.0

    # ── Resolve SKUs (cascade) ────────────────────────────────
    resolved_skus: list[ResolvedSKU] = []

    for line in extraction.line_items:
        raw_sku = line.sku_raw

        # Step 1: Exact match
        result = _resolve_sku_exact(raw_sku, products)
        if result:
            logger.info("SKU '%s' → exact match → %s", raw_sku, result.resolved_product_sku)
            resolved_skus.append(result)
            continue

        # Step 2: Supplier SKU lookup
        result = _resolve_sku_supplier(raw_sku, supplier_products, products)
        if result:
            logger.info("SKU '%s' → supplier_sku match → %s", raw_sku, result.resolved_product_sku)
            resolved_skus.append(result)
            continue

        # Step 3: RapidFuzz fuzzy match
        result = _resolve_sku_fuzzy(raw_sku, line.title, products, settings)
        if result:
            logger.info("SKU '%s' → fuzzy match → %s (conf=%.2f)", raw_sku, result.resolved_product_sku, result.match_confidence)
            resolved_skus.append(result)
            continue

        # Step 4: Gemini semantic fallback
        result = _resolve_sku_gemini(raw_sku, line.title, products, client, settings)
        if result:
            logger.info("SKU '%s' → Gemini semantic match → %s", raw_sku, result.resolved_product_sku)
            resolved_skus.append(result)
            continue

        # Unresolved
        logger.warning("SKU '%s' → UNRESOLVED", raw_sku)
        resolved_skus.append(
            ResolvedSKU(
                raw_sku=raw_sku,
                resolved_product_id=None,
                resolved_product_sku=None,
                match_type=MatchType.UNRESOLVED,
                match_confidence=0.0,
                match_explanation=f"No match found for SKU '{raw_sku}' in any resolution step",
            )
        )

    return EntityResolutionResult(
        supplier=resolved_supplier,
        purchase_order=resolved_po,
        skus=resolved_skus,
    )
