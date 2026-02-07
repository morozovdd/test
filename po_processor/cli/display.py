"""Rich terminal output for stress tests and single-run results.

Provides:
- Progress bar during batch runs
- Summary tables after batch completion
- Single-run stage timing and result tables
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn

if TYPE_CHECKING:
    from po_processor.pipeline.orchestrator import PipelineResult
    from po_processor.stress.runner import ScenarioResult
    from po_processor.stress.scenarios import Scenario

console = Console(stderr=True)

_SEVERITY_COLORS = {
    "critical": "bold red",
    "warning": "yellow",
    "info": "cyan",
}


class StressTestDisplay:
    """Manages Rich output during a stress test batch run."""

    def __init__(self) -> None:
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
        )
        self._task_id: int | None = None
        self._results: list[ScenarioResult] = []

    def start(self, total: int) -> None:
        self.progress.start()
        self._task_id = self.progress.add_task("Running scenarios", total=total)

    def on_start(self, scenario: Scenario, index: int, total: int) -> None:
        if self._task_id is not None:
            self.progress.update(
                self._task_id,
                description=f"[{index + 1}/{total}] {scenario.id}",
            )

    def on_end(self, scenario: Scenario, result: ScenarioResult, index: int, total: int) -> None:
        self._results.append(result)
        if self._task_id is not None:
            self.progress.advance(self._task_id)

        # One-line per-scenario result
        pr = result.pipeline_result
        if result.error:
            console.print(f"  [red]x[/red] {scenario.id} ({result.duration_ms:.0f}ms) — ERROR: {result.error}")
        elif pr.validation:
            ready = pr.validation.lines_ready
            review = pr.validation.lines_need_review
            style = "green" if review == 0 else "yellow" if review < 3 else "red"
            console.print(
                f"  [{style}]v[/{style}] {scenario.id} ({result.duration_ms:.0f}ms) — "
                f"{ready} ready, {review} review"
            )
        else:
            console.print(f"  [dim]?[/dim] {scenario.id} ({result.duration_ms:.0f}ms) — no validation")

    def finish(self, results: list[ScenarioResult], mode: str, seed: int) -> None:
        if self._task_id is not None:
            self.progress.stop()

        total_ms = sum(r.duration_ms for r in results)
        errors = sum(1 for r in results if r.error)

        # Summary panel
        console.print()
        console.print(Panel(
            f"Mode: [bold]{mode}[/bold] | Seed: {seed} | "
            f"Scenarios: {len(results)} | Errors: {errors} | "
            f"Total time: {total_ms / 1000:.1f}s",
            title="Stress Test Summary",
        ))

        # Resolution breakdown
        _print_resolution_table(results)

        # Validation findings
        _print_findings_table(results)

        # Failing scenarios
        _print_failing_scenarios(results)


def _print_resolution_table(results: list[ScenarioResult]) -> None:
    """Print a table of resolution match types across all scenarios."""
    counts: Counter[str] = Counter()
    for r in results:
        pr = r.pipeline_result
        if pr.resolution:
            for sku in pr.resolution.skus:
                counts[sku.match_type.value] += 1

    if not counts:
        return

    table = Table(title="Resolution Breakdown")
    table.add_column("Match Type", style="cyan")
    table.add_column("Count", justify="right")

    for mt in ["exact", "supplier_sku", "fuzzy_normalized", "gemini_semantic", "unresolved"]:
        if counts.get(mt, 0) > 0:
            style = "red" if mt == "unresolved" else ""
            table.add_row(mt, str(counts[mt]), style=style)

    console.print(table)


def _print_findings_table(results: list[ScenarioResult]) -> None:
    """Print a table of validation findings grouped by category x severity."""
    category_severity: Counter[tuple[str, str]] = Counter()
    for r in results:
        pr = r.pipeline_result
        if pr.validation:
            for ri in pr.validation.review_items:
                category_severity[(ri.category, ri.severity.value)] += 1

    if not category_severity:
        return

    # Collect unique categories and severities
    categories = sorted({cs[0] for cs in category_severity})
    severities = ["critical", "warning", "info"]

    table = Table(title="Validation Findings")
    table.add_column("Category", style="cyan")
    for sev in severities:
        table.add_column(sev.capitalize(), justify="right", style=_SEVERITY_COLORS.get(sev, ""))

    for cat in categories:
        row = [cat]
        for sev in severities:
            count = category_severity.get((cat, sev), 0)
            row.append(str(count) if count > 0 else "-")
        table.add_row(*row)

    console.print(table)


def _print_failing_scenarios(results: list[ScenarioResult]) -> None:
    """Print scenarios with CRITICAL findings."""
    failing = []
    for r in results:
        pr = r.pipeline_result
        if r.error:
            failing.append((r.scenario.id, f"ERROR: {r.error}"))
        elif pr.validation:
            criticals = [ri for ri in pr.validation.review_items if ri.severity.value == "critical"]
            if criticals:
                cats = ", ".join(sorted({c.category for c in criticals}))
                failing.append((r.scenario.id, cats))

    if not failing:
        console.print("\n[green]All scenarios passed without critical findings.[/green]")
        return

    table = Table(title="Scenarios with Critical Findings", style="red")
    table.add_column("Scenario", style="bold red")
    table.add_column("Critical Categories")

    for sid, detail in failing:
        table.add_row(sid, detail)

    console.print(table)


def print_single_run_result(result: PipelineResult) -> None:
    """Print Rich output for a single pipeline run."""
    console.print()

    if result.error:
        console.print(Panel(f"[red]{result.error}[/red]", title="Pipeline Error"))
        return

    # Extraction summary
    if result.extraction:
        table = Table(title="Extracted Line Items")
        table.add_column("#", justify="right")
        table.add_column("SKU")
        table.add_column("Title")
        table.add_column("Qty", justify="right")
        table.add_column("Date")
        table.add_column("Price", justify="right")
        table.add_column("Conf", justify="right")

        for li in result.extraction.line_items:
            table.add_row(
                str(li.line_number),
                li.sku_raw,
                (li.title or "-")[:30],
                str(li.quantity) if li.quantity is not None else "-",
                li.delivery_date or "-",
                f"{li.total_price:.2f}" if li.total_price is not None else "-",
                f"{li.confidence:.2f}",
            )
        console.print(table)

    # Resolution
    if result.resolution:
        table = Table(title="Resolution Results")
        table.add_column("Raw SKU")
        table.add_column("Resolved SKU")
        table.add_column("Match Type")
        table.add_column("Confidence", justify="right")

        for sku in result.resolution.skus:
            style = "red" if sku.match_type.value == "unresolved" else ""
            table.add_row(
                sku.raw_sku,
                sku.resolved_product_sku or "?",
                sku.match_type.value,
                f"{sku.match_confidence:.2f}",
                style=style,
            )
        console.print(table)

    # Validation
    if result.validation:
        if result.validation.review_items:
            table = Table(title="Validation Findings")
            table.add_column("Severity")
            table.add_column("Category")
            table.add_column("Description")

            for ri in result.validation.review_items:
                sev_style = _SEVERITY_COLORS.get(ri.severity.value, "")
                table.add_row(
                    f"[{sev_style}]{ri.severity.value.upper()}[/{sev_style}]",
                    ri.category,
                    ri.description[:80],
                )
            console.print(table)

        console.print(Panel(result.validation.summary, title="Summary"))
