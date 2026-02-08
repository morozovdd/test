"""Tests for the stress testing framework.

All tests use mock_db and mock Gemini — no real API calls.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from po_processor.models.extraction import ExtractionResult
from po_processor.stress.scenarios import Scenario, get_scenarios
from po_processor.stress.mock_generator import scenario_to_extraction, scenario_to_parsed_email


# ── Scenario catalog tests ───────────────────────────────────


def test_scenario_catalog_completeness():
    """Catalog has >=15 scenarios with unique IDs."""
    scenarios = get_scenarios(42)
    assert len(scenarios) >= 15
    ids = [s.id for s in scenarios]
    assert len(ids) == len(set(ids)), f"Duplicate IDs: {[x for x in ids if ids.count(x) > 1]}"


def test_seed_reproducibility():
    """Same seed produces identical scenarios."""
    a = get_scenarios(42)
    b = get_scenarios(42)
    assert len(a) == len(b)
    for sa, sb in zip(a, b):
        assert sa.id == sb.id
        assert len(sa.line_items) == len(sb.line_items)
        for la, lb in zip(sa.line_items, sb.line_items):
            assert la.sku_raw == lb.sku_raw
            assert la.quantity == lb.quantity


def test_scenario_fields_valid():
    """Every scenario has required fields populated correctly."""
    for s in get_scenarios(42):
        assert s.id, f"Empty ID"
        assert s.sender, f"{s.id}: empty sender"
        assert s.po_reference, f"{s.id}: empty po_reference"
        assert len(s.line_items) > 0, f"{s.id}: no line items"
        assert s.document_format in ("png", "pdf", "docx"), f"{s.id}: bad format {s.document_format}"


# ── Mock generator tests ─────────────────────────────────────


def test_mock_generator_valid_extraction():
    """Each scenario produces a valid ExtractionResult."""
    for s in get_scenarios(42):
        extraction = scenario_to_extraction(s)
        assert isinstance(extraction, ExtractionResult), f"{s.id}: not ExtractionResult"
        assert len(extraction.line_items) == len(s.line_items), f"{s.id}: line item count mismatch"
        assert len(extraction.email_overrides) == len(s.overrides), f"{s.id}: override count mismatch"
        assert extraction.header.purchasing_reference == s.po_reference


def test_mock_generator_parsed_email():
    """scenario_to_parsed_email extracts email correctly."""
    s = get_scenarios(42)[0]
    pe = scenario_to_parsed_email(s)
    assert "@" in pe.sender_email
    assert pe.body == s.body
    assert pe.subject == s.subject


# ── Mock mode pipeline tests (with mock DB) ──────────────────


@pytest.fixture
def _patch_pipeline(mock_db):
    """Patch DB, Gemini clients, and embedding cache for mock pipeline runs."""
    mock_gemini = MagicMock()
    mock_gemini.models.generate_content.return_value = MagicMock(
        text='{"findings": []}'
    )

    with (
        patch("po_processor.pipeline.orchestrator.get_supabase_client") as mock_supa,
        patch("po_processor.pipeline.orchestrator.get_gemini_client", return_value=mock_gemini),
        patch("po_processor.pipeline.orchestrator.DBClient", return_value=mock_db),
        patch(
            "po_processor.pipeline.embedding_cache.ProductEmbeddingCache",
            side_effect=RuntimeError("embedding disabled in test"),
        ),
    ):
        yield


@pytest.mark.usefixtures("_patch_pipeline")
def test_mock_mode_expected_categories(mock_db):
    """Each scenario triggers its expected_categories in mock mode."""
    from po_processor.stress.runner import _run_mock

    for s in get_scenarios(42):
        if not s.expected_categories:
            continue

        result = _run_mock(s, settings=None, output_dir=Path("/tmp/test_stress_cats"))

        assert result.validation is not None, f"{s.id}: no validation result"
        found_categories = {ri.category for ri in result.validation.review_items}

        for expected in s.expected_categories:
            assert expected in found_categories, (
                f"{s.id}: expected category '{expected}' not found. "
                f"Got: {found_categories}"
            )


@pytest.mark.usefixtures("_patch_pipeline")
def test_kitchen_sink_scenario(mock_db):
    """sc18 triggers at least 4 different categories."""
    from po_processor.stress.runner import _run_mock

    scenarios = get_scenarios(42)
    sc18 = next(s for s in scenarios if s.id == "sc18_kitchen_sink")

    result = _run_mock(sc18, settings=None, output_dir=Path("/tmp/test_stress_sink"))

    assert result.validation is not None
    found_categories = {ri.category for ri in result.validation.review_items}
    assert len(found_categories) >= 4, (
        f"Kitchen sink should trigger >=4 categories, got {len(found_categories)}: {found_categories}"
    )


@pytest.mark.usefixtures("_patch_pipeline")
def test_batch_runner_mock(mock_db):
    """Batch runner in mock mode runs all scenarios and collects results."""
    from po_processor.stress.runner import run_stress_test

    results = run_stress_test(
        mode="mock",
        seed=42,
        output_dir=Path("/tmp/test_stress_batch"),
    )

    scenarios = get_scenarios(42)
    assert len(results) == len(scenarios)

    for r in results:
        assert r.error is None, f"{r.scenario.id}: unexpected error: {r.error}"
        assert r.pipeline_result.validation is not None, f"{r.scenario.id}: no validation"
        assert r.duration_ms >= 0


# ── Document renderer tests ──────────────────────────────────


def test_document_renderer_png(tmp_path):
    """Renders valid PNG (magic bytes check)."""
    from po_processor.stress.document_renderer import render_po_png

    s = get_scenarios(42)[0]
    out = render_po_png(s, tmp_path / "test.png")
    assert out.exists()
    data = out.read_bytes()
    assert data[:4] == b"\x89PNG", "Not a valid PNG file"


def test_document_renderer_pdf(tmp_path):
    """Renders valid PDF (%PDF header check)."""
    from po_processor.stress.document_renderer import render_po_pdf

    s = get_scenarios(42)[0]
    out = render_po_pdf(s, tmp_path / "test.pdf")
    assert out.exists()
    data = out.read_bytes()
    assert data[:4] == b"%PDF", "Not a valid PDF file"


def test_document_renderer_docx(tmp_path):
    """Renders valid DOCX (zip signature check)."""
    from po_processor.stress.document_renderer import render_po_docx

    s = get_scenarios(42)[0]
    out = render_po_docx(s, tmp_path / "test.docx")
    assert out.exists()
    data = out.read_bytes()
    assert data[:2] == b"PK", "Not a valid DOCX (zip) file"
