"""Batch stress test orchestrator.

Runs scenarios in real mode (full pipeline with Gemini) or mock mode
(ExtractionResult injected directly, skipping stages 2-3).
"""

from __future__ import annotations

import logging
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from po_processor.config import Settings
from po_processor.pipeline.orchestrator import PipelineResult, run_pipeline
from po_processor.stress.email_builder import build_eml
from po_processor.stress.mock_generator import scenario_to_extraction
from po_processor.stress.scenarios import Scenario, get_scenarios

logger = logging.getLogger(__name__)


@dataclass
class ScenarioResult:
    """Result of running a single scenario."""
    scenario: Scenario
    pipeline_result: PipelineResult
    duration_ms: float
    error: str | None = None


def run_stress_test(
    mode: str = "mock",
    seed: int = 42,
    scenario_ids: list[str] | None = None,
    settings: Settings | None = None,
    output_dir: Path | None = None,
    on_start: Callable[[Scenario, int, int], None] | None = None,
    on_end: Callable[[Scenario, ScenarioResult, int, int], None] | None = None,
) -> list[ScenarioResult]:
    """Run stress test across all (or selected) scenarios.

    Args:
        mode: "real" for full E2E (incl. Gemini), "mock" for injected extraction.
        seed: RNG seed for scenario catalog.
        scenario_ids: If set, only run these scenario IDs.
        settings: Pipeline settings.
        output_dir: Directory for generated .eml and document files.
        on_start: Callback(scenario, index, total) before each scenario.
        on_end: Callback(scenario, result, index, total) after each scenario.

    Returns:
        List of ScenarioResult for each scenario run.
    """
    scenarios = get_scenarios(seed)

    if scenario_ids:
        id_set = set(scenario_ids)
        scenarios = [s for s in scenarios if s.id in id_set]
        if not scenarios:
            logger.warning("No matching scenarios found for IDs: %s", scenario_ids)
            return []

    if output_dir is None:
        output_dir = Path(tempfile.mkdtemp(prefix="po_stress_"))

    output_dir.mkdir(parents=True, exist_ok=True)

    results: list[ScenarioResult] = []
    total = len(scenarios)

    for idx, scenario in enumerate(scenarios):
        if on_start:
            on_start(scenario, idx, total)

        t0 = time.perf_counter()
        try:
            if mode == "real":
                result = _run_real(scenario, settings, output_dir)
            else:
                result = _run_mock(scenario, settings, output_dir)

            duration_ms = (time.perf_counter() - t0) * 1000
            sr = ScenarioResult(
                scenario=scenario,
                pipeline_result=result,
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = (time.perf_counter() - t0) * 1000
            # Create a minimal PipelineResult for error cases
            from po_processor.pipeline.email_parser import ParsedEmail
            sr = ScenarioResult(
                scenario=scenario,
                pipeline_result=PipelineResult(
                    email=ParsedEmail(
                        sender=scenario.sender,
                        sender_email="",
                        subject=scenario.subject,
                        body=scenario.body,
                    ),
                    error=str(e),
                ),
                duration_ms=duration_ms,
                error=str(e),
            )
            logger.error("Scenario %s failed: %s", scenario.id, e)

        results.append(sr)

        if on_end:
            on_end(scenario, sr, idx, total)

    return results


def _run_real(
    scenario: Scenario,
    settings: Settings | None,
    output_dir: Path,
) -> PipelineResult:
    """Full E2E: render document → build .eml → run_pipeline."""
    from po_processor.stress.document_renderer import render_document

    doc_dir = output_dir / "documents"
    doc_dir.mkdir(exist_ok=True)
    attachment_path = render_document(scenario, doc_dir)

    eml_dir = output_dir / "emails"
    eml_path = build_eml(scenario, attachment_path=attachment_path, output_dir=eml_dir)

    return run_pipeline(eml_path, settings=settings)


def _run_mock(
    scenario: Scenario,
    settings: Settings | None,
    output_dir: Path,
) -> PipelineResult:
    """Mock mode: scenario → ExtractionResult → pipeline stages 4-5 only."""
    extraction = scenario_to_extraction(scenario)

    eml_dir = output_dir / "emails"
    eml_path = build_eml(scenario, attachment_path=None, output_dir=eml_dir)

    return run_pipeline(eml_path, settings=settings, extraction_override=extraction)
