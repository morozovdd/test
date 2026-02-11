"""Pipeline orchestrator — coordinates all processing stages."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from po_processor.config import Settings, get_gemini_client, get_supabase_client
from po_processor.db.client import DBClient
from po_processor.exceptions import POProcessorError
from po_processor.models.extraction import ExtractionResult
from po_processor.models.resolution import EntityResolutionResult
from po_processor.models.validation import ValidationResult
from po_processor.pipeline.email_parser import ParsedEmail, parse_eml
from po_processor.pipeline.format_router import ProcessedAttachment, route_attachments
from po_processor.pipeline.extractor import extract
from po_processor.pipeline.entity_resolver import resolve_entities
from po_processor.pipeline.validator import validate

try:
    from langfuse import observe
except Exception:
    def observe(**_kw):  # type: ignore[misc]
        def _id(fn): return fn
        return _id

logger = logging.getLogger(__name__)


@dataclass
class PipelineResult:
    """Full result of the PO processing pipeline."""
    email: ParsedEmail
    attachments: list[ProcessedAttachment] = field(default_factory=list)
    extraction: ExtractionResult | None = None
    resolution: EntityResolutionResult | None = None
    validation: ValidationResult | None = None
    error: str | None = None

    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON report."""
        report: dict = {
            "email": {
                "sender": self.email.sender,
                "sender_email": self.email.sender_email,
                "subject": self.email.subject,
                "body_length": len(self.email.body),
                "attachment_count": len(self.email.attachments),
            },
            "processed_attachments": len(self.attachments),
        }

        if self.extraction:
            report["extraction"] = json.loads(self.extraction.model_dump_json())

        if self.resolution:
            report["resolution"] = json.loads(self.resolution.model_dump_json())

        if self.validation:
            report["validation"] = json.loads(self.validation.model_dump_json())

        if self.error:
            report["error"] = self.error

        return json.dumps(report, indent=indent, default=str)


@observe(name="po_pipeline")
def run_pipeline(
    eml_path: str | Path,
    settings: Settings | None = None,
    extraction_override: ExtractionResult | None = None,
    embedding_cache: object | None = None,
    skip_writeback: bool = False,
) -> PipelineResult:
    """Run the full PO processing pipeline on an .eml file.

    Stages:
    1. Parse email
    2. Route/convert attachments (skipped if extraction_override provided)
    3. Extract data via Gemini (skipped if extraction_override provided)
    4. Resolve entities against DB
    5. Validate with business rules + Gemini cross-check

    Args:
        extraction_override: Pre-built ExtractionResult to use instead of running
            stages 2-3. Used by mock stress tests to skip Gemini calls.
        embedding_cache: Pre-built ProductEmbeddingCache to reuse across calls.
            If None, a new cache is built. Avoids re-loading the model each time.
    """
    settings = settings or Settings()

    # Stage 1: Parse email
    logger.info("Stage 1: Parsing email %s", eml_path)
    parsed_email = parse_eml(eml_path)

    result = PipelineResult(email=parsed_email)

    try:
        if extraction_override is not None:
            # Mock mode: skip stages 2-3, use provided extraction
            logger.info("Using extraction_override — skipping stages 2-3")
            extraction = extraction_override
            result.extraction = extraction
        else:
            # Stage 2: Route attachments
            logger.info("Stage 2: Routing %d attachments", len(parsed_email.attachments))
            processed_attachments = route_attachments(parsed_email.attachments)
            result.attachments = processed_attachments

            if not processed_attachments:
                result.error = "No processable attachments found in email"
                logger.error(result.error)
                return result

            # Stage 3: Extract data via Gemini
            logger.info("Stage 3: Extracting PO data via Gemini")
            gemini_client = get_gemini_client(settings)

            extraction = extract(
                client=gemini_client,
                settings=settings,
                email_body=parsed_email.body,
                attachments=processed_attachments,
            )
            result.extraction = extraction
            logger.info(
                "Extracted: %d line items, %d overrides",
                len(extraction.line_items),
                len(extraction.email_overrides),
            )

        # Stage 4: Resolve entities
        logger.info("Stage 4: Resolving entities")
        supabase_client = get_supabase_client(settings)
        db = DBClient(supabase_client)

        # Build embedding cache for semantic SKU resolution (reuse if provided)
        if embedding_cache is None:
            try:
                from pathlib import Path as _Path
                from po_processor.pipeline.embedding_cache import ProductEmbeddingCache
                products = db.get_all_products()
                all_supplier_products = db.get_all_supplier_products()
                cache_dir = _Path(settings.embedding_cache_dir) if settings.embedding_cache_dir else None
                embedding_cache = ProductEmbeddingCache(
                    model_name=settings.embedding_model,
                    cache_dir=cache_dir,
                )
                embedding_cache.build(products, supplier_products=all_supplier_products)
                logger.info("Embedding cache ready with %d products", len(products))
            except Exception as e:
                logger.warning("Embedding cache unavailable, falling back to full Gemini: %s", e)
        else:
            logger.info("Reusing pre-built embedding cache")

        gemini_client = get_gemini_client(settings)
        resolution = resolve_entities(
            extraction=extraction,
            sender_email=parsed_email.sender_email,
            db=db,
            client=gemini_client,
            settings=settings,
            embedding_cache=embedding_cache,
            skip_writeback=skip_writeback,
        )
        result.resolution = resolution
        logger.info(
            "Resolution: supplier=%s, PO=%s, SKUs resolved=%d/%d",
            resolution.supplier.resolved_supplier_name,
            resolution.purchase_order.resolved_reference,
            sum(1 for s in resolution.skus if s.resolved_product_id is not None),
            len(resolution.skus),
        )

        # Stage 5: Validate
        logger.info("Stage 5: Validating")
        validation = validate(
            extraction=extraction,
            resolution=resolution,
            db=db,
            client=gemini_client,
            settings=settings,
        )
        result.validation = validation
        logger.info("Validation: %s", validation.summary)

    except POProcessorError as e:
        result.error = f"Pipeline error: {e}"
        logger.error(result.error, exc_info=True)
    except Exception as e:
        result.error = f"Unexpected error: {e}"
        logger.error(result.error, exc_info=True)

    return result
