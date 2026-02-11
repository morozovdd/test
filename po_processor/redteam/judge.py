"""Judge agent — evaluates pipeline results against ground truth via Gemini."""

from __future__ import annotations

import json
import logging
import time

from google import genai
from google.genai import types

from po_processor.config import Settings
from po_processor.exceptions import GeminiAPIError
from po_processor.pipeline.orchestrator import PipelineResult
from po_processor.redteam.models import RedTeamScenario, ScenarioVerdict
from po_processor.redteam.prompts import build_judge_prompt

logger = logging.getLogger(__name__)


def _serialize_scenario(scenario: RedTeamScenario) -> str:
    """Serialize scenario ground truth to JSON for the judge prompt."""
    ground_truth = {
        "id": scenario.id,
        "name": scenario.name,
        "attack_categories": [c.value for c in scenario.attack_categories],
        "difficulty": scenario.difficulty,
        "line_items": [
            {
                "sku_raw": li.sku_raw,
                "title": li.title,
                "quantity": li.quantity,
                "delivery_date": li.delivery_date,
                "total_price": li.total_price,
                "unit_of_measure": li.unit_of_measure,
                "expected_extracted_sku": li.expected_extracted_sku,
                "expected_resolved_sku": li.expected_resolved_sku,
            }
            for li in scenario.line_items
        ],
        "overrides": [
            {
                "target_sku": o.target_sku,
                "field": o.field,
                "new_value": o.new_value,
                "original_text": o.original_text,
                "should_be_detected": o.should_be_detected,
            }
            for o in scenario.overrides
        ],
    }
    return json.dumps(ground_truth, indent=2)


def _serialize_pipeline_result(result: PipelineResult) -> str:
    """Serialize pipeline result to JSON for the judge prompt."""
    output: dict = {}

    if result.extraction:
        output["extraction"] = {
            "line_items": [
                {
                    "line_number": li.line_number,
                    "sku_raw": li.sku_raw,
                    "title": li.title,
                    "quantity": li.quantity,
                    "delivery_date": li.delivery_date,
                    "total_price": li.total_price,
                    "unit_of_measure": li.unit_of_measure,
                    "confidence": li.confidence,
                }
                for li in result.extraction.line_items
            ],
            "email_overrides": [
                {
                    "target_sku": o.target_sku,
                    "field": o.field,
                    "new_value": o.new_value,
                    "original_text": o.original_text,
                }
                for o in result.extraction.email_overrides
            ],
        }

    if result.resolution:
        output["resolution"] = {
            "supplier": {
                "sender_email": result.resolution.supplier.sender_email,
                "resolved_supplier_name": result.resolution.supplier.resolved_supplier_name,
                "match_type": result.resolution.supplier.match_type,
            },
            "purchase_order": {
                "raw_reference": result.resolution.purchase_order.raw_reference,
                "resolved_reference": result.resolution.purchase_order.resolved_reference,
            },
            "skus": [
                {
                    "raw_sku": s.raw_sku,
                    "resolved_product_sku": s.resolved_product_sku,
                    "match_type": s.match_type.value,
                    "match_confidence": s.match_confidence,
                    "match_explanation": s.match_explanation,
                }
                for s in result.resolution.skus
            ],
        }

    if result.validation:
        output["validation"] = {
            "summary": result.validation.summary,
            "lines_ready": result.validation.lines_ready,
            "lines_need_review": result.validation.lines_need_review,
            "review_items": [
                {
                    "severity": ri.severity.value,
                    "category": ri.category,
                    "description": ri.description,
                    "raw_sku": ri.raw_sku,
                }
                for ri in result.validation.review_items
            ],
        }

    return json.dumps(output, indent=2)


def judge_scenario(
    client: genai.Client,
    settings: Settings,
    scenario: RedTeamScenario,
    pipeline_result: PipelineResult,
) -> ScenarioVerdict:
    """Judge a single scenario's pipeline result against ground truth.

    Args:
        client: Gemini API client.
        settings: Pipeline settings.
        scenario: The adversarial scenario with ground truth.
        pipeline_result: The pipeline's output for this scenario.

    Returns:
        ScenarioVerdict with accuracy scores and per-item verdicts.
    """
    scenario_json = _serialize_scenario(scenario)
    pipeline_error = pipeline_result.error

    if pipeline_error:
        pipeline_json = ""
    else:
        pipeline_json = _serialize_pipeline_result(pipeline_result)

    prompt = build_judge_prompt(scenario_json, pipeline_json, pipeline_error)

    last_error: Exception | None = None
    for attempt in range(settings.gemini_max_retries):
        try:
            logger.info(
                "Judging scenario %s (attempt %d/%d)",
                scenario.id,
                attempt + 1,
                settings.gemini_max_retries,
            )

            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ScenarioVerdict,
                    temperature=0.0,
                ),
            )

            verdict = ScenarioVerdict.model_validate_json(response.text)
            logger.info(
                "Verdict for %s: overall=%.2f, attack_succeeded=%s",
                scenario.id,
                verdict.overall_score,
                verdict.attack_succeeded,
            )
            return verdict

        except Exception as e:
            last_error = e
            error_str = str(e)

            if any(code in error_str for code in ["400", "403", "404"]):
                raise GeminiAPIError(
                    f"Gemini API non-retryable error: {e}",
                    status_code=400,
                ) from e

            if attempt < settings.gemini_max_retries - 1:
                delay = settings.gemini_retry_base_delay * (2 ** attempt)
                logger.warning(
                    "Judge call failed (attempt %d), retrying in %.1fs: %s",
                    attempt + 1,
                    delay,
                    e,
                )
                time.sleep(delay)

    raise GeminiAPIError(
        f"Judge call failed after {settings.gemini_max_retries} attempts: {last_error}"
    ) from last_error
