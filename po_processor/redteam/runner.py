"""Multi-round red team orchestrator.

Generates adversarial scenarios, runs them through the full pipeline,
judges the results, and aggregates feedback for the next round.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from po_processor.config import Settings, get_gemini_client
from po_processor.pipeline.orchestrator import PipelineResult, run_pipeline
from po_processor.redteam.generator import generate_scenarios
from po_processor.redteam.judge import judge_scenario
from po_processor.redteam.models import (
    AttackCategory,
    RedTeamScenario,
    RedTeamSession,
    RoundFeedback,
    RoundResult,
    ScenarioVerdict,
)
from po_processor.stress.document_renderer import render_document
from po_processor.stress.email_builder import build_eml
from po_processor.stress.scenarios import (
    Scenario,
    ScenarioLineItem,
    ScenarioOverride,
)

logger = logging.getLogger(__name__)


# ── Adapter: RedTeamScenario → stress Scenario ───────────────


def _redteam_to_stress_scenario(rt: RedTeamScenario) -> Scenario:
    """Convert a RedTeamScenario to the stress test Scenario dataclass.

    This allows reuse of the existing document renderers and email builder.
    """
    line_items = [
        ScenarioLineItem(
            sku_raw=li.sku_raw,
            title=li.title,
            quantity=li.quantity,
            delivery_date=li.delivery_date,
            total_price=li.total_price,
            unit_of_measure=li.unit_of_measure,
        )
        for li in rt.line_items
    ]

    overrides = [
        ScenarioOverride(
            target_sku=o.target_sku,
            field=o.field,
            new_value=o.new_value,
            original_text=o.original_text,
        )
        for o in rt.overrides
    ]

    return Scenario(
        id=rt.id,
        name=rt.name,
        description=rt.description,
        sender=rt.sender,
        subject=rt.subject,
        body=rt.body,
        po_reference=rt.po_reference,
        line_items=line_items,
        overrides=overrides,
        sales_order_number=rt.sales_order_number,
        terms=rt.terms,
        currency=rt.currency,
        document_format=rt.document_format,
        expected_categories=[c.value for c in rt.attack_categories],
    )


# ── Feedback aggregation ─────────────────────────────────────


def _build_feedback(
    round_number: int,
    scenarios: list[RedTeamScenario],
    verdicts: list[ScenarioVerdict],
) -> RoundFeedback:
    """Aggregate verdicts into feedback for the next round's red team prompt."""
    n = len(verdicts)
    if n == 0:
        return RoundFeedback(
            round_number=round_number,
            scenarios_run=0,
            avg_extraction_accuracy=0.0,
            avg_resolution_accuracy=0.0,
            avg_overall_score=0.0,
        )

    avg_extraction = sum(v.extraction_accuracy for v in verdicts) / n
    avg_resolution = sum(v.resolution_accuracy for v in verdicts) / n
    avg_overall = sum(v.overall_score for v in verdicts) / n

    # Per-category attack success rates
    category_attempts: Counter[str] = Counter()
    category_successes: Counter[str] = Counter()

    for scenario, verdict in zip(scenarios, verdicts):
        for cat in scenario.attack_categories:
            category_attempts[cat.value] += 1
            if verdict.attack_succeeded:
                category_successes[cat.value] += 1

    category_success_rates = {
        cat: (category_successes[cat] / category_attempts[cat])
        for cat in category_attempts
    }

    # Resilient = success rate < 0.3, Vulnerable = success rate >= 0.5
    resilient = [cat for cat, rate in category_success_rates.items() if rate < 0.3]
    vulnerable = [cat for cat, rate in category_success_rates.items() if rate >= 0.5]

    # Per-scenario summaries
    summaries = []
    for scenario, verdict in zip(scenarios, verdicts):
        cats = ", ".join(c.value for c in scenario.attack_categories)
        status = "BROKE" if verdict.attack_succeeded else "RESISTED"
        summaries.append(
            f"{scenario.id} [{cats}] difficulty={scenario.difficulty}: "
            f"{status} (score={verdict.overall_score:.2f})"
        )

    return RoundFeedback(
        round_number=round_number,
        scenarios_run=n,
        avg_extraction_accuracy=avg_extraction,
        avg_resolution_accuracy=avg_resolution,
        avg_overall_score=avg_overall,
        resilient_areas=resilient,
        vulnerable_areas=vulnerable,
        category_success_rates=category_success_rates,
        per_scenario_summaries=summaries,
    )


# ── Single scenario execution ────────────────────────────────


def _run_scenario(
    rt_scenario: RedTeamScenario,
    settings: Settings,
    output_dir: Path,
    embedding_cache: object | None = None,
) -> PipelineResult:
    """Run a single red team scenario through the full pipeline.

    1. Convert to stress Scenario (for renderers)
    2. Render document (clean PNG/PDF/DOCX)
    3. Build .eml with attachment
    4. Run full pipeline (real mode — no extraction_override)
    """
    stress_scenario = _redteam_to_stress_scenario(rt_scenario)

    # Render document
    doc_dir = output_dir / "documents"
    doc_dir.mkdir(parents=True, exist_ok=True)
    attachment_path = render_document(stress_scenario, doc_dir)

    # Build email
    eml_dir = output_dir / "emails"
    eml_path = build_eml(stress_scenario, attachment_path=attachment_path, output_dir=eml_dir)

    # Run full pipeline (real mode, reuse embedding cache, no write-back for adversarial data)
    return run_pipeline(eml_path, settings=settings, embedding_cache=embedding_cache, skip_writeback=True)


# ── Result persistence ────────────────────────────────────────


def _save_round_result(round_result: RoundResult, round_dir: Path) -> None:
    """Save a round's result to JSON."""
    round_dir.mkdir(parents=True, exist_ok=True)
    result_path = round_dir / "round_result.json"
    result_path.write_text(round_result.model_dump_json(indent=2))
    logger.info("Round %d result saved to %s", round_result.round_number, result_path)


def _save_session(session: RedTeamSession, output_dir: Path) -> Path:
    """Save the full session result to JSON."""
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"rt_{session.timestamp.replace(':', '').replace('-', '').replace('T', '_')[:15]}_{session.session_id[:6]}.json"
    session_path = output_dir / filename
    session_path.write_text(session.model_dump_json(indent=2))
    logger.info("Session saved to %s", session_path)
    return session_path


# ── Main orchestrator ─────────────────────────────────────────


def run_red_team(
    num_rounds: int = 3,
    scenarios_per_round: int = 5,
    settings: Settings | None = None,
    output_dir: Path | None = None,
    on_round_start: Callable[[int, int], None] | None = None,
    on_scenario_start: Callable[[RedTeamScenario, int, int], None] | None = None,
    on_scenario_end: Callable[[RedTeamScenario, ScenarioVerdict, PipelineResult, int, int], None] | None = None,
    on_round_end: Callable[[RoundResult], None] | None = None,
) -> RedTeamSession:
    """Run a multi-round red team testing session.

    Args:
        num_rounds: Number of adversarial rounds.
        scenarios_per_round: Scenarios generated per round.
        settings: Pipeline settings.
        output_dir: Directory for result files.
        on_round_start: Callback(round_number, total_rounds).
        on_scenario_start: Callback(scenario, index, total).
        on_scenario_end: Callback(scenario, verdict, pipeline_result, index, total).
        on_round_end: Callback(round_result).

    Returns:
        RedTeamSession with all rounds and aggregate stats.
    """
    settings = settings or Settings()

    if output_dir is None:
        output_dir = Path("redteam_results")
    output_dir.mkdir(parents=True, exist_ok=True)

    gemini_client = get_gemini_client(settings)

    # Pre-build embedding cache once to avoid re-loading SentenceTransformer per scenario
    embedding_cache = None
    try:
        from po_processor.config import get_supabase_client
        from po_processor.db.client import DBClient
        from po_processor.pipeline.embedding_cache import ProductEmbeddingCache

        supa = get_supabase_client(settings)
        db = DBClient(supa)
        products = db.get_all_products()
        all_supplier_products = db.get_all_supplier_products()
        cache_dir = Path(settings.embedding_cache_dir) if settings.embedding_cache_dir else None
        embedding_cache = ProductEmbeddingCache(
            model_name=settings.embedding_model,
            cache_dir=cache_dir,
        )
        embedding_cache.build(products, supplier_products=all_supplier_products)
        logger.info("Pre-built embedding cache with %d products", len(products))
    except Exception as e:
        logger.warning("Embedding cache unavailable, pipeline will use full Gemini fallback: %s", e)

    session = RedTeamSession(
        session_id=uuid.uuid4().hex,
        timestamp=datetime.now(timezone.utc).isoformat(),
        gemini_model=settings.gemini_model,
        total_rounds=num_rounds,
        scenarios_per_round=scenarios_per_round,
    )

    previous_feedback: RoundFeedback | None = None

    for round_num in range(1, num_rounds + 1):
        if on_round_start:
            on_round_start(round_num, num_rounds)

        round_t0 = time.perf_counter()
        round_dir = output_dir / f"round_{round_num:02d}"

        # 1. Generate adversarial scenarios
        logger.info("Round %d: generating %d scenarios", round_num, scenarios_per_round)
        scenarios = generate_scenarios(
            client=gemini_client,
            settings=settings,
            num_scenarios=scenarios_per_round,
            round_number=round_num,
            previous_feedback=previous_feedback,
        )

        # 2. Run each scenario through the pipeline and judge
        verdicts: list[ScenarioVerdict] = []
        pipeline_results: list[PipelineResult] = []

        for idx, scenario in enumerate(scenarios):
            if on_scenario_start:
                on_scenario_start(scenario, idx, len(scenarios))

            # Run pipeline
            try:
                pipeline_result = _run_scenario(scenario, settings, round_dir, embedding_cache=embedding_cache)
            except Exception as e:
                logger.error("Scenario %s crashed: %s", scenario.id, e)
                from po_processor.pipeline.email_parser import ParsedEmail
                pipeline_result = PipelineResult(
                    email=ParsedEmail(
                        sender=scenario.sender,
                        sender_email="",
                        subject=scenario.subject,
                        body=scenario.body,
                    ),
                    error=str(e),
                )

            pipeline_results.append(pipeline_result)

            # Judge
            try:
                verdict = judge_scenario(
                    client=gemini_client,
                    settings=settings,
                    scenario=scenario,
                    pipeline_result=pipeline_result,
                )
            except Exception as e:
                logger.error("Judge failed for %s: %s", scenario.id, e)
                verdict = ScenarioVerdict(
                    extraction_accuracy=0.0,
                    resolution_accuracy=0.0,
                    override_accuracy=0.0,
                    overall_score=0.0,
                    attack_succeeded=True,
                    judge_notes=f"Judge error: {e}",
                    pipeline_crashed=pipeline_result.error is not None,
                    crash_error=pipeline_result.error,
                )

            verdicts.append(verdict)

            if on_scenario_end:
                on_scenario_end(scenario, verdict, pipeline_result, idx, len(scenarios))

        # 3. Build feedback
        feedback = _build_feedback(round_num, scenarios, verdicts)
        round_duration = time.perf_counter() - round_t0

        round_result = RoundResult(
            round_number=round_num,
            scenarios=scenarios,
            verdicts=verdicts,
            feedback=feedback,
            duration_seconds=round_duration,
        )

        # Save round
        _save_round_result(round_result, round_dir)
        session.rounds.append(round_result)
        previous_feedback = feedback

        if on_round_end:
            on_round_end(round_result)

    # Compute aggregate stats
    all_verdicts = [v for r in session.rounds for v in r.verdicts]
    all_scenarios = [s for r in session.rounds for s in r.scenarios]

    if all_verdicts:
        session.avg_overall_score = sum(v.overall_score for v in all_verdicts) / len(all_verdicts)
        session.total_attacks = len(all_verdicts)
        session.total_attacks_succeeded = sum(1 for v in all_verdicts if v.attack_succeeded)

        worst_idx = min(range(len(all_verdicts)), key=lambda i: all_verdicts[i].overall_score)
        session.worst_scenario_id = all_scenarios[worst_idx].id
        session.worst_scenario_score = all_verdicts[worst_idx].overall_score

    # Save session
    _save_session(session, output_dir)

    return session
