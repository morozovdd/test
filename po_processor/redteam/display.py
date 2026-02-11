"""Rich terminal output for red team testing sessions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

if TYPE_CHECKING:
    from po_processor.pipeline.orchestrator import PipelineResult
    from po_processor.redteam.models import (
        RedTeamScenario,
        RedTeamSession,
        RoundResult,
        ScenarioVerdict,
    )

console = Console(stderr=True)


class RedTeamDisplay:
    """Manages Rich output during a red team session."""

    def __init__(self) -> None:
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
        )
        self._task_id: int | None = None
        self._round_results: list[RoundResult] = []

    def on_round_start(self, round_number: int, total_rounds: int) -> None:
        """Called at the start of each round."""
        console.print()
        console.print(
            Panel(
                f"[bold]Round {round_number}/{total_rounds}[/bold] — Generating adversarial scenarios...",
                style="blue",
            )
        )

    def on_scenario_start(self, scenario: RedTeamScenario, index: int, total: int) -> None:
        """Called before each scenario runs through the pipeline."""
        if self._task_id is None:
            self.progress.start()
            self._task_id = self.progress.add_task("Running scenarios", total=total)
        self.progress.update(
            self._task_id,
            description=f"[{index + 1}/{total}] {scenario.id}: {scenario.name}",
        )

    def on_scenario_end(
        self,
        scenario: RedTeamScenario,
        verdict: ScenarioVerdict,
        pipeline_result: PipelineResult,
        index: int,
        total: int,
    ) -> None:
        """Called after each scenario is judged."""
        if self._task_id is not None:
            self.progress.advance(self._task_id)

        # One-line result
        cats = ", ".join(c.value for c in scenario.attack_categories[:3])
        if verdict.pipeline_crashed:
            console.print(
                f"  [red]X[/red] {scenario.id} score={verdict.overall_score:.2f} "
                f"[red]CRASHED[/red] [{cats}]"
            )
        elif verdict.attack_succeeded:
            console.print(
                f"  [red]X[/red] {scenario.id} score={verdict.overall_score:.2f} "
                f"extr={verdict.extraction_accuracy:.0%} res={verdict.resolution_accuracy:.0%} "
                f"[red][{cats}][/red]"
            )
        else:
            console.print(
                f"  [green]v[/green] {scenario.id} score={verdict.overall_score:.2f} "
                f"extr={verdict.extraction_accuracy:.0%} res={verdict.resolution_accuracy:.0%} "
                f"[dim][{cats}][/dim]"
            )

    def on_round_end(self, round_result: RoundResult) -> None:
        """Called after a round completes."""
        if self._task_id is not None:
            self.progress.stop()
            self._task_id = None

        self._round_results.append(round_result)
        fb = round_result.feedback

        # Round summary panel
        succeeded = sum(1 for v in round_result.verdicts if v.attack_succeeded)
        console.print(
            Panel(
                f"Avg score: [bold]{fb.avg_overall_score:.2f}[/bold] | "
                f"Attacks succeeded: [bold red]{succeeded}[/bold red]/{fb.scenarios_run} | "
                f"Duration: {round_result.duration_seconds:.1f}s",
                title=f"Round {round_result.round_number} Summary",
            )
        )

    def finish(self, session: RedTeamSession) -> None:
        """Print final session summary tables."""
        console.print()
        console.print(Panel(
            f"Model: [bold]{session.gemini_model}[/bold] | "
            f"Rounds: {session.total_rounds} | "
            f"Scenarios: {session.total_attacks} | "
            f"Avg score: [bold]{session.avg_overall_score:.2f}[/bold] | "
            f"Attacks succeeded: [bold red]{session.total_attacks_succeeded}[/bold red]/{session.total_attacks}",
            title="Red Team Session Summary",
            style="bold",
        ))

        _print_round_trend(session)
        _print_category_breakdown(session)
        _print_successful_attacks(session)


# ── Summary tables ────────────────────────────────────────────


def _print_round_trend(session: RedTeamSession) -> None:
    """Print round-by-round score progression."""
    if not session.rounds:
        return

    table = Table(title="Round-by-Round Trend")
    table.add_column("Round", justify="right")
    table.add_column("Extraction", justify="right")
    table.add_column("Resolution", justify="right")
    table.add_column("Override", justify="right")
    table.add_column("Overall", justify="right")
    table.add_column("Attacks OK", justify="right")

    for r in session.rounds:
        fb = r.feedback
        succeeded = sum(1 for v in r.verdicts if v.attack_succeeded)
        avg_override = sum(v.override_accuracy for v in r.verdicts) / len(r.verdicts) if r.verdicts else 0

        score_style = "green" if fb.avg_overall_score >= 0.8 else "yellow" if fb.avg_overall_score >= 0.6 else "red"
        table.add_row(
            str(r.round_number),
            f"{fb.avg_extraction_accuracy:.0%}",
            f"{fb.avg_resolution_accuracy:.0%}",
            f"{avg_override:.0%}",
            f"[{score_style}]{fb.avg_overall_score:.2f}[/{score_style}]",
            f"[red]{succeeded}[/red]/{fb.scenarios_run}",
        )

    console.print(table)


def _print_category_breakdown(session: RedTeamSession) -> None:
    """Print attack category success rates across all rounds."""
    from collections import Counter

    attempts: Counter[str] = Counter()
    successes: Counter[str] = Counter()

    for r in session.rounds:
        for scenario, verdict in zip(r.scenarios, r.verdicts):
            for cat in scenario.attack_categories:
                attempts[cat.value] += 1
                if verdict.attack_succeeded:
                    successes[cat.value] += 1

    if not attempts:
        return

    table = Table(title="Attack Category Breakdown")
    table.add_column("Category", style="cyan")
    table.add_column("Attempts", justify="right")
    table.add_column("Succeeded", justify="right")
    table.add_column("Rate", justify="right")

    for cat in sorted(attempts, key=lambda c: successes.get(c, 0) / attempts[c], reverse=True):
        rate = successes.get(cat, 0) / attempts[cat]
        rate_style = "red" if rate >= 0.5 else "yellow" if rate >= 0.3 else "green"
        table.add_row(
            cat,
            str(attempts[cat]),
            str(successes.get(cat, 0)),
            f"[{rate_style}]{rate:.0%}[/{rate_style}]",
        )

    console.print(table)


def _print_successful_attacks(session: RedTeamSession) -> None:
    """Print details of attacks that successfully broke the pipeline."""
    attacks = []
    for r in session.rounds:
        for scenario, verdict in zip(r.scenarios, r.verdicts):
            if verdict.attack_succeeded:
                attacks.append((scenario, verdict))

    if not attacks:
        console.print("\n[green]No attacks succeeded — pipeline is resilient![/green]")
        return

    table = Table(title="Successful Attacks (Vulnerabilities Found)", style="red")
    table.add_column("Scenario", style="bold")
    table.add_column("Score", justify="right")
    table.add_column("Categories")
    table.add_column("Rationale", max_width=50)

    for scenario, verdict in sorted(attacks, key=lambda x: x[1].overall_score):
        cats = ", ".join(c.value for c in scenario.attack_categories)
        table.add_row(
            scenario.id,
            f"{verdict.overall_score:.2f}",
            cats,
            scenario.attack_rationale[:50],
        )

    console.print(table)
