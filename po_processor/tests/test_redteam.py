"""Tests for the red team testing framework.

All tests use mocked Gemini — no real API calls.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from po_processor.redteam.models import (
    AttackCategory,
    LineItemVerdict,
    OverrideVerdict,
    RedTeamBatch,
    RedTeamLineItem,
    RedTeamOverride,
    RedTeamScenario,
    RedTeamSession,
    RoundFeedback,
    RoundResult,
    ScenarioVerdict,
)
from po_processor.redteam.prompts import build_judge_prompt, build_red_team_prompt
from po_processor.redteam.runner import _build_feedback, _redteam_to_stress_scenario


# ── Fixtures ──────────────────────────────────────────────────


@pytest.fixture
def sample_rt_scenario() -> RedTeamScenario:
    """A minimal red team scenario for testing."""
    return RedTeamScenario(
        id="rt_r1_s01",
        name="SKU typo test",
        description="Tests SKU with transposed characters",
        attack_categories=[AttackCategory.SKU_TYPO],
        difficulty=2,
        attack_rationale="Transposed chars in SKU-1 may confuse fuzzy matching",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Hi, please see attached PO.",
        po_reference="12",
        document_format="png",
        line_items=[
            RedTeamLineItem(
                sku_raw="SKU-1",
                title="PRODUCT ONE",
                quantity=10000,
                delivery_date="2027-06-15",
                total_price=10000.00,
                expected_extracted_sku="SKU-1",
                expected_resolved_sku="SKU-1",
            ),
            RedTeamLineItem(
                sku_raw="SKU-31",
                title="PRODUCT ONE v3",
                quantity=15000,
                delivery_date="2027-06-15",
                total_price=30000.00,
                expected_extracted_sku="SKU-31",
                expected_resolved_sku=None,
            ),
        ],
        overrides=[
            RedTeamOverride(
                target_sku="SKU-1",
                field="delivery_date",
                new_value="2027-03-01",
                original_text="delivery for SKU-1 pushed to 03/01/2027",
                should_be_detected=True,
            ),
        ],
    )


@pytest.fixture
def sample_verdict() -> ScenarioVerdict:
    """A sample verdict for testing."""
    return ScenarioVerdict(
        line_verdicts=[
            LineItemVerdict(
                extraction_correct=True,
                resolution_correct=True,
                expected_resolved_sku="SKU-1",
                actual_resolved_sku="SKU-1",
                actual_match_type="exact",
                notes="Correct",
            ),
            LineItemVerdict(
                extraction_correct=True,
                resolution_correct=True,
                expected_resolved_sku=None,
                actual_resolved_sku=None,
                actual_match_type="unresolved",
                notes="Correctly unresolved",
            ),
        ],
        override_verdicts=[
            OverrideVerdict(
                detected=True,
                applied_correctly=True,
                notes="Override detected and applied",
            ),
        ],
        extraction_accuracy=1.0,
        resolution_accuracy=1.0,
        override_accuracy=1.0,
        overall_score=1.0,
        attack_succeeded=False,
        judge_notes="Pipeline handled all attacks correctly",
    )


# ── Model tests ──────────────────────────────────────────────


def test_attack_category_enum():
    """All 12 attack categories exist."""
    assert len(AttackCategory) == 12
    assert AttackCategory.SKU_TYPO.value == "sku_typo"
    assert AttackCategory.PROMPT_INJECTION.value == "prompt_injection"


def test_red_team_scenario_validation(sample_rt_scenario):
    """RedTeamScenario validates correctly."""
    assert sample_rt_scenario.id == "rt_r1_s01"
    assert len(sample_rt_scenario.line_items) == 2
    assert len(sample_rt_scenario.overrides) == 1
    assert sample_rt_scenario.difficulty == 2


def test_red_team_scenario_difficulty_range():
    """Difficulty must be 1-5."""
    with pytest.raises(Exception):
        RedTeamScenario(
            id="test",
            name="test",
            description="test",
            attack_categories=[AttackCategory.SKU_TYPO],
            difficulty=6,
            attack_rationale="test",
            sender="Big Supplier <big@supplier.com>",
            subject="PO-12",
            body="test",
            po_reference="12",
            document_format="png",
            line_items=[
                RedTeamLineItem(
                    sku_raw="SKU-1",
                    expected_extracted_sku="SKU-1",
                ),
            ],
        )


def test_scenario_verdict_serialization(sample_verdict):
    """ScenarioVerdict round-trips through JSON."""
    json_str = sample_verdict.model_dump_json()
    restored = ScenarioVerdict.model_validate_json(json_str)
    assert restored.overall_score == 1.0
    assert len(restored.line_verdicts) == 2
    assert restored.attack_succeeded is False


def test_red_team_batch_parsing():
    """RedTeamBatch parses a batch of scenarios."""
    batch_data = {
        "scenarios": [
            {
                "id": "rt_r1_s01",
                "name": "Test",
                "description": "Test scenario",
                "attack_categories": ["sku_typo"],
                "difficulty": 1,
                "attack_rationale": "Test rationale",
                "sender": "Big Supplier <big@supplier.com>",
                "subject": "PO-12",
                "body": "Test body",
                "po_reference": "12",
                "document_format": "png",
                "line_items": [
                    {
                        "sku_raw": "SKU-1",
                        "expected_extracted_sku": "SKU-1",
                        "expected_resolved_sku": "SKU-1",
                    }
                ],
            }
        ]
    }
    batch = RedTeamBatch.model_validate(batch_data)
    assert len(batch.scenarios) == 1
    assert batch.scenarios[0].attack_categories == [AttackCategory.SKU_TYPO]


def test_round_feedback_defaults():
    """RoundFeedback has sensible defaults."""
    fb = RoundFeedback(
        round_number=1,
        scenarios_run=5,
        avg_extraction_accuracy=0.9,
        avg_resolution_accuracy=0.8,
        avg_overall_score=0.85,
    )
    assert fb.resilient_areas == []
    assert fb.vulnerable_areas == []
    assert fb.category_success_rates == {}


def test_session_model():
    """RedTeamSession initializes correctly."""
    session = RedTeamSession(
        session_id="abc123",
        timestamp="2026-02-08T10:00:00Z",
        gemini_model="gemini-3-flash-preview",
        total_rounds=3,
        scenarios_per_round=5,
    )
    assert session.avg_overall_score == 0.0
    assert session.rounds == []
    assert session.total_attacks == 0


# ── Adapter tests ─────────────────────────────────────────────


def test_adapter_converts_scenario(sample_rt_scenario):
    """RedTeamScenario converts to stress Scenario correctly."""
    stress = _redteam_to_stress_scenario(sample_rt_scenario)

    assert stress.id == "rt_r1_s01"
    assert stress.sender == "Big Supplier <big@supplier.com>"
    assert stress.po_reference == "12"
    assert stress.document_format == "png"
    assert len(stress.line_items) == 2
    assert stress.line_items[0].sku_raw == "SKU-1"
    assert stress.line_items[0].quantity == 10000
    assert len(stress.overrides) == 1
    assert stress.overrides[0].target_sku == "SKU-1"
    assert stress.overrides[0].field == "delivery_date"


def test_adapter_preserves_optional_fields():
    """Adapter preserves sales_order_number, terms, currency."""
    rt = RedTeamScenario(
        id="test",
        name="test",
        description="test",
        attack_categories=[AttackCategory.SKU_TYPO],
        difficulty=1,
        attack_rationale="test",
        sender="Big Supplier <big@supplier.com>",
        subject="PO-12",
        body="test",
        po_reference="12",
        document_format="pdf",
        line_items=[
            RedTeamLineItem(sku_raw="SKU-1", expected_extracted_sku="SKU-1"),
        ],
        sales_order_number="SO-100",
        terms="FOB",
        currency="EUR",
    )
    stress = _redteam_to_stress_scenario(rt)
    assert stress.sales_order_number == "SO-100"
    assert stress.terms == "FOB"
    assert stress.currency == "EUR"


# ── Feedback aggregation tests ────────────────────────────────


def test_feedback_empty():
    """Feedback with no verdicts returns zeros."""
    fb = _build_feedback(1, [], [])
    assert fb.scenarios_run == 0
    assert fb.avg_overall_score == 0.0


def test_feedback_single_scenario(sample_rt_scenario, sample_verdict):
    """Feedback with one perfect scenario."""
    fb = _build_feedback(1, [sample_rt_scenario], [sample_verdict])
    assert fb.scenarios_run == 1
    assert fb.avg_extraction_accuracy == 1.0
    assert fb.avg_resolution_accuracy == 1.0
    assert fb.avg_overall_score == 1.0
    # Not attacked successfully → resilient
    assert "sku_typo" in fb.resilient_areas
    assert fb.vulnerable_areas == []


def test_feedback_with_attack_success(sample_rt_scenario):
    """Feedback correctly identifies vulnerable categories."""
    failed_verdict = ScenarioVerdict(
        extraction_accuracy=0.5,
        resolution_accuracy=0.3,
        override_accuracy=0.0,
        overall_score=0.3,
        attack_succeeded=True,
        judge_notes="Attack succeeded",
    )
    fb = _build_feedback(1, [sample_rt_scenario], [failed_verdict])
    assert fb.avg_overall_score == 0.3
    assert "sku_typo" in fb.vulnerable_areas
    assert fb.category_success_rates["sku_typo"] == 1.0


def test_feedback_mixed_results(sample_rt_scenario, sample_verdict):
    """Feedback with mixed results across multiple scenarios."""
    # Two scenarios with the same category — one succeeds, one fails
    scenario2 = sample_rt_scenario.model_copy(update={"id": "rt_r1_s02"})
    failed_verdict = ScenarioVerdict(
        extraction_accuracy=0.5,
        resolution_accuracy=0.5,
        override_accuracy=0.5,
        overall_score=0.5,
        attack_succeeded=True,
        judge_notes="Partial success",
    )

    fb = _build_feedback(1, [sample_rt_scenario, scenario2], [sample_verdict, failed_verdict])
    assert fb.scenarios_run == 2
    assert fb.avg_overall_score == pytest.approx(0.75, abs=0.01)
    # 1 of 2 attacks succeeded → 50% rate
    assert fb.category_success_rates["sku_typo"] == pytest.approx(0.5)


def test_feedback_summaries(sample_rt_scenario, sample_verdict):
    """Feedback generates per-scenario summaries."""
    fb = _build_feedback(1, [sample_rt_scenario], [sample_verdict])
    assert len(fb.per_scenario_summaries) == 1
    assert "RESISTED" in fb.per_scenario_summaries[0]
    assert "rt_r1_s01" in fb.per_scenario_summaries[0]


# ── Prompt tests ──────────────────────────────────────────────


def test_red_team_prompt_basic():
    """Red team prompt includes required sections."""
    prompt = build_red_team_prompt(5, round_number=1)
    assert "5 scenarios" in prompt or "5 adversarial scenarios" in prompt
    assert "SKU-1" in prompt
    assert "Big Supplier" in prompt
    assert "PO-12" in prompt
    assert "Attack Categories" in prompt


def test_red_team_prompt_with_feedback():
    """Red team prompt includes feedback from previous round."""
    feedback = RoundFeedback(
        round_number=1,
        scenarios_run=5,
        avg_extraction_accuracy=0.9,
        avg_resolution_accuracy=0.7,
        avg_overall_score=0.8,
        resilient_areas=["sku_typo"],
        vulnerable_areas=["date_ambiguity"],
        category_success_rates={"sku_typo": 0.1, "date_ambiguity": 0.8},
        per_scenario_summaries=["rt_r1_s01 [sku_typo] difficulty=2: RESISTED (score=0.95)"],
    )
    prompt = build_red_team_prompt(5, round_number=2, previous_feedback=feedback)
    assert "Previous Round Feedback" in prompt
    assert "sku_typo" in prompt
    assert "date_ambiguity" in prompt
    assert "RESISTED" in prompt


def test_red_team_prompt_round_1_no_feedback():
    """Round 1 prompt does not include feedback section."""
    prompt = build_red_team_prompt(5, round_number=1, previous_feedback=None)
    assert "Previous Round Feedback" not in prompt


def test_judge_prompt_basic():
    """Judge prompt includes required sections."""
    scenario_json = json.dumps({"id": "test", "line_items": []})
    pipeline_json = json.dumps({"extraction": {"line_items": []}})
    prompt = build_judge_prompt(scenario_json, pipeline_json)
    assert "Ground Truth" in prompt
    assert "Pipeline Results" in prompt
    assert "Scoring Instructions" in prompt


def test_judge_prompt_with_crash():
    """Judge prompt handles pipeline crash."""
    scenario_json = json.dumps({"id": "test"})
    prompt = build_judge_prompt(scenario_json, "", pipeline_error="Connection refused")
    assert "PIPELINE CRASHED" in prompt
    assert "Connection refused" in prompt


# ── Document rendering via adapter ────────────────────────────


def test_adapter_renders_png(tmp_path, sample_rt_scenario):
    """Adapted scenario renders a valid PNG."""
    from po_processor.stress.document_renderer import render_document

    stress = _redteam_to_stress_scenario(sample_rt_scenario)
    path = render_document(stress, tmp_path)
    assert path.exists()
    assert path.read_bytes()[:4] == b"\x89PNG"


def test_adapter_renders_pdf(tmp_path):
    """Adapted scenario renders a valid PDF."""
    from po_processor.stress.document_renderer import render_document

    rt = RedTeamScenario(
        id="test_pdf",
        name="PDF test",
        description="test",
        attack_categories=[AttackCategory.SKU_TYPO],
        difficulty=1,
        attack_rationale="test",
        sender="Big Supplier <big@supplier.com>",
        subject="PO-12",
        body="test",
        po_reference="12",
        document_format="pdf",
        line_items=[
            RedTeamLineItem(
                sku_raw="SKU-1",
                title="PRODUCT ONE",
                quantity=10000,
                delivery_date="2027-06-15",
                total_price=10000.00,
                expected_extracted_sku="SKU-1",
            ),
        ],
    )
    stress = _redteam_to_stress_scenario(rt)
    path = render_document(stress, tmp_path)
    assert path.exists()
    assert path.read_bytes()[:4] == b"%PDF"


def test_adapter_renders_docx(tmp_path):
    """Adapted scenario renders a valid DOCX."""
    from po_processor.stress.document_renderer import render_document

    rt = RedTeamScenario(
        id="test_docx",
        name="DOCX test",
        description="test",
        attack_categories=[AttackCategory.DATE_AMBIGUITY],
        difficulty=1,
        attack_rationale="test",
        sender="Small Supplier <small@supplier.com>",
        subject="PO-35",
        body="test",
        po_reference="35",
        document_format="docx",
        line_items=[
            RedTeamLineItem(
                sku_raw="SKU-1",
                title="PRODUCT ONE",
                quantity=1000,
                delivery_date="2027-01-02",
                total_price=1000.00,
                expected_extracted_sku="SKU-1",
            ),
        ],
    )
    stress = _redteam_to_stress_scenario(rt)
    path = render_document(stress, tmp_path)
    assert path.exists()
    assert path.read_bytes()[:2] == b"PK"


# ── Template variety tests ───────────────────────────────────


def test_pick_template_variety():
    """Different scenario IDs produce at least 2 different template indices."""
    from po_processor.stress.document_renderer import _pick_template

    ids = ["rt_r1_s01", "rt_r1_s02", "rt_r1_s03", "rt_r2_s01", "rt_r2_s02"]
    templates = {_pick_template(sid) for sid in ids}
    assert len(templates) >= 2, f"Expected at least 2 different templates, got {templates}"


def test_pick_template_returns_valid_index():
    """Template index is always 0, 1, or 2."""
    from po_processor.stress.document_renderer import _pick_template

    for sid in ["a", "b", "test_1", "rt_r5_s99", "edge_case_abc"]:
        idx = _pick_template(sid)
        assert idx in (0, 1, 2), f"Template index {idx} out of range for id={sid}"


def test_different_templates_render_png(tmp_path):
    """PNG templates all produce valid images regardless of template index."""
    from po_processor.stress.document_renderer import render_document, _pick_template

    # Find 3 IDs that map to different templates
    ids_by_template: dict[int, str] = {}
    for i in range(100):
        sid = f"tmpl_test_{i}"
        t = _pick_template(sid)
        if t not in ids_by_template:
            ids_by_template[t] = sid
        if len(ids_by_template) == 3:
            break

    for template_idx, sid in ids_by_template.items():
        rt = RedTeamScenario(
            id=sid,
            name="Template test",
            description="test",
            attack_categories=[AttackCategory.SKU_TYPO],
            difficulty=1,
            attack_rationale="test",
            sender="Big Supplier <big@supplier.com>",
            subject="PO-12",
            body="test",
            po_reference="12",
            document_format="png",
            line_items=[
                RedTeamLineItem(sku_raw="SKU-1", title="Product A", quantity=100,
                                delivery_date="2027-06-15", total_price=500.00,
                                expected_extracted_sku="SKU-1"),
                RedTeamLineItem(sku_raw="SKU-2", title="Product B", quantity=200,
                                delivery_date="2027-07-01", total_price=1200.00,
                                expected_extracted_sku="SKU-2"),
            ],
        )
        stress = _redteam_to_stress_scenario(rt)
        path = render_document(stress, tmp_path)
        assert path.exists(), f"Template {template_idx} failed to render PNG"
        assert path.read_bytes()[:4] == b"\x89PNG"


def test_prompt_includes_diversity_requirements():
    """Red team prompt includes the new diversity requirements section."""
    prompt = build_red_team_prompt(5, round_number=1)
    assert "Diversity Requirements" in prompt
    assert "3-5 line items" in prompt
    assert "Product variety" in prompt
    assert "Format mix" in prompt
    assert "Email body variety" in prompt
