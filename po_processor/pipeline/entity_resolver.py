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
from typing import TYPE_CHECKING

from google import genai
from google.genai import types
from rapidfuzz import fuzz, process

from po_processor.config import Settings
from po_processor.db.client import DBClient
from po_processor.models.database import Product, Supplier, SupplierProduct
from po_processor.models.extraction import ExtractionResult

if TYPE_CHECKING:
    from po_processor.pipeline.embedding_cache import ProductEmbeddingCache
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


def _resolve_supplier_by_domain(
    sender_email: str,
    suppliers: list[Supplier],
) -> ResolvedSupplier | None:
    """Fallback supplier match: compare sender email domain against supplier email domains."""
    sender_domain = sender_email.rsplit("@", 1)[-1].lower()

    matches: list[Supplier] = []
    for s in suppliers:
        supplier_domain = s.email.rsplit("@", 1)[-1].lower()
        if supplier_domain == sender_domain:
            matches.append(s)

    if len(matches) == 1:
        s = matches[0]
        logger.info("Supplier resolved by domain '%s' → %s", sender_domain, s.name)
        return ResolvedSupplier(
            sender_email=sender_email,
            resolved_supplier_id=s.id,
            resolved_supplier_name=s.name,
            match_confidence=0.85,
            match_type="domain",
        )

    if len(matches) > 1:
        logger.warning(
            "Ambiguous domain match for '%s': %d suppliers share domain '%s'",
            sender_email, len(matches), sender_domain,
        )

    return None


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


def _resolve_sku_embedding(
    raw_sku: str,
    raw_title: str | None,
    embedding_cache: "ProductEmbeddingCache",
    settings: Settings,
) -> ResolvedSKU | None:
    """Step 3.5: Embedding similarity match."""
    results = embedding_cache.find_similar(raw_sku, raw_title, top_n=1)
    if not results:
        return None

    product_id, similarity = results[0]
    if similarity >= settings.embedding_similarity_threshold:
        products = embedding_cache.get_products([product_id])
        if products:
            product = products[0]
            return ResolvedSKU(
                raw_sku=raw_sku,
                resolved_product_id=product.id,
                resolved_product_sku=product.sku,
                match_type=MatchType.EMBEDDING,
                match_confidence=round(similarity, 3),
                match_explanation=(
                    f"Embedding similarity match: '{raw_sku}' → '{product.sku}' "
                    f"(similarity={similarity:.3f})"
                ),
            )
    return None


def _resolve_sku_gemini(
    raw_sku: str,
    raw_title: str | None,
    products: list[Product],
    client: genai.Client,
    settings: Settings,
    embedding_cache: "ProductEmbeddingCache | None" = None,
) -> ResolvedSKU | None:
    """Step 4: Gemini semantic fallback for unresolved SKUs.

    If embedding_cache is available, uses top-N candidates instead of full catalog.
    """
    # Pre-filter candidates using embedding similarity if available
    if embedding_cache is not None:
        candidates_with_scores = embedding_cache.find_similar(
            raw_sku, raw_title, top_n=settings.embedding_top_n
        )
        candidate_ids = {pid for pid, _ in candidates_with_scores}
        candidate_products = [p for p in products if p.id in candidate_ids]
        # If we got candidates, use them; otherwise fall back to full catalog
        if candidate_products:
            products = candidate_products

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


def _write_back_supplier_sku(
    resolved_sku: ResolvedSKU,
    supplier_id: int | None,
    supplier_products: list[SupplierProduct],
    db: DBClient,
    settings: Settings,
) -> None:
    """Write learned SKU alias back to supplier_product table.

    Only writes when:
    - match_type is GEMINI_SEMANTIC or EMBEDDING
    - supplier is known
    - confidence >= threshold
    - product resolved
    - no existing supplier_product row with a non-null supplier_sku for this pair
    """
    if resolved_sku.match_type not in (MatchType.GEMINI_SEMANTIC, MatchType.EMBEDDING):
        return
    if supplier_id is None or resolved_sku.resolved_product_id is None:
        return
    if resolved_sku.match_confidence < settings.gemini_writeback_min_confidence:
        return

    # Check if existing row already has a supplier_sku
    for sp in supplier_products:
        if (
            sp.supplier_id == supplier_id
            and sp.product_id == resolved_sku.resolved_product_id
            and sp.supplier_sku is not None
        ):
            logger.debug(
                "Skipping write-back: existing supplier_sku '%s' for product %d",
                sp.supplier_sku, resolved_sku.resolved_product_id,
            )
            return

    try:
        db.upsert_supplier_product(
            supplier_id=supplier_id,
            product_id=resolved_sku.resolved_product_id,
            supplier_sku=resolved_sku.raw_sku,
        )
        logger.info(
            "Write-back: saved supplier_sku '%s' → product %d (supplier %d, confidence=%.2f)",
            resolved_sku.raw_sku, resolved_sku.resolved_product_id,
            supplier_id, resolved_sku.match_confidence,
        )
    except Exception as e:
        logger.warning("Write-back failed (non-fatal): %s", e)


@observe(name="entity_resolution")
def resolve_entities(
    extraction: ExtractionResult,
    sender_email: str,
    db: DBClient,
    client: genai.Client,
    settings: Settings,
    embedding_cache: ProductEmbeddingCache | None = None,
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
            resolved_supplier.match_type = "exact"
            break

    # Fallback: domain-based matching
    if resolved_supplier.resolved_supplier_id is None:
        domain_result = _resolve_supplier_by_domain(sender_email, suppliers)
        if domain_result:
            resolved_supplier = domain_result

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

        # Step 3.5: Embedding similarity match
        if embedding_cache is not None:
            result = _resolve_sku_embedding(raw_sku, line.title, embedding_cache, settings)
            if result:
                logger.info("SKU '%s' → embedding match → %s (conf=%.3f)", raw_sku, result.resolved_product_sku, result.match_confidence)
                resolved_skus.append(result)
                continue

        # Step 4: Gemini semantic fallback (pre-filtered by embeddings if available)
        result = _resolve_sku_gemini(raw_sku, line.title, products, client, settings, embedding_cache)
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

    # ── Write-back learned aliases ────────────────────────────
    for rsku in resolved_skus:
        _write_back_supplier_sku(
            rsku,
            resolved_supplier.resolved_supplier_id,
            supplier_products,
            db,
            settings,
        )

    return EntityResolutionResult(
        supplier=resolved_supplier,
        purchase_order=resolved_po,
        skus=resolved_skus,
    )
