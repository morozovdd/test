"""Rich terminal output for pipeline runs, stress tests, and single-run results.

Provides:
- Interactive pipeline runner with stage-by-stage progress
- Progress bar during batch runs
- Summary tables after batch completion
"""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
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

_SEVERITY_ICONS = {
    "critical": "[bold red]CRIT[/bold red]",
    "warning": "[yellow]WARN[/yellow]",
    "info": "[cyan]INFO[/cyan]",
}

_METHOD_STYLES = {
    "exact": "green",
    "supplier_sku": "cyan",
    "fuzzy_normalized": "cyan",
    "gemini_semantic": "yellow",
    "unresolved": "bold red",
}


# ── Interactive Pipeline Runner ──────────────────────────────


def run_pipeline_interactive(
    eml_path: Path,
    settings: "Settings",
) -> "PipelineResult":
    """Run pipeline stages with live Rich progress display.

    Calls each stage individually (like the orchestrator) but renders
    Rich output between stages so the user sees what's happening.
    """
    from po_processor.config import Settings, get_gemini_client, get_supabase_client
    from po_processor.db.client import DBClient
    from po_processor.exceptions import POProcessorError
    from po_processor.pipeline.email_parser import parse_eml
    from po_processor.pipeline.format_router import route_attachments
    from po_processor.pipeline.extractor import extract
    from po_processor.pipeline.entity_resolver import resolve_entities
    from po_processor.pipeline.validator import validate
    from po_processor.pipeline.orchestrator import PipelineResult

    pipeline_start = time.time()

    # ── Header ────────────────────────────────────────────────
    console.print()
    console.print(Panel(
        f"[bold]Input:[/bold]  {eml_path}\n"
        f"[bold]Model:[/bold]  {settings.gemini_model}",
        title="[bold blue]PO Processor Pipeline[/bold blue]",
        border_style="blue",
    ))

    # ── Stage 1: Parse email ──────────────────────────────────
    console.print()
    console.print(Rule("[bold cyan]Stage 1/5 · Email Parser[/bold cyan]", style="cyan"))

    t0 = time.time()
    parsed_email = parse_eml(eml_path)
    s1_time = time.time() - t0

    result = PipelineResult(email=parsed_email)

    console.print(f"  Sender       [bold]{parsed_email.sender}[/bold] <{parsed_email.sender_email}>")
    console.print(f"  Subject      {parsed_email.subject}")
    console.print(f"  Body         {len(parsed_email.body)} chars")
    att_count = len(parsed_email.attachments)
    if att_count:
        console.print(f"  Attachments  {att_count} file(s)")
        for att in parsed_email.attachments:
            size_kb = len(att.data) / 1024
            console.print(f"               [dim]·[/dim] {att.filename} ({att.content_type}, {size_kb:.1f} KB)")
    else:
        console.print("  Attachments  [yellow]none[/yellow]")
    console.print(f"  [dim]{s1_time:.2f}s[/dim]")

    try:
        # ── Stage 2: Route attachments ────────────────────────
        console.print()
        console.print(Rule("[bold cyan]Stage 2/5 · Format Router[/bold cyan]", style="cyan"))

        t0 = time.time()
        processed_attachments = route_attachments(parsed_email.attachments)
        s2_time = time.time() - t0

        result.attachments = processed_attachments

        if not processed_attachments:
            result.error = "No processable attachments found in email"
            console.print(f"  [red]x[/red] {result.error}")
            _print_pipeline_footer(result, pipeline_start)
            return result

        for pa in processed_attachments:
            label = "converted" if pa.was_converted else "pass-through"
            console.print(f"  [green]>[/green] {pa.original_filename} [dim]({pa.content_type}, {label})[/dim]")
        console.print(f"  [dim]{s2_time:.2f}s[/dim]")

        # ── Stage 3: Gemini Extraction ────────────────────────
        console.print()
        console.print(Rule("[bold cyan]Stage 3/5 · Gemini Extraction[/bold cyan]", style="cyan"))

        gemini_client = get_gemini_client(settings)

        with console.status("  [dim]Calling Gemini...[/dim]"):
            t0 = time.time()
            extraction = extract(
                client=gemini_client,
                settings=settings,
                email_body=parsed_email.body,
                attachments=processed_attachments,
            )
            s3_time = time.time() - t0

        result.extraction = extraction

        console.print(f"  [green]>[/green] {len(extraction.line_items)} line items extracted, {len(extraction.email_overrides)} email overrides")

        # Header info
        h = extraction.header
        parts = []
        if h.purchasing_reference:
            parts.append(f"Ref: {h.purchasing_reference}")
        if h.terms:
            parts.append(f"Terms: {h.terms}")
        if h.currency:
            parts.append(f"Currency: {h.currency}")
        if h.sales_order_number:
            parts.append(f"SO: {h.sales_order_number}")
        if parts:
            console.print(f"  [green]>[/green] {' | '.join(parts)}")

        # Line items table
        if extraction.line_items:
            console.print()
            table = Table(show_lines=False, padding=(0, 1), expand=False)
            table.add_column("#", justify="right", style="dim", min_width=2)
            table.add_column("SKU", style="bold", min_width=8)
            table.add_column("Title", max_width=35)
            table.add_column("Qty", justify="right", min_width=7)
            table.add_column("Date", min_width=10)
            table.add_column("Price", justify="right", min_width=10)
            table.add_column("UOM", min_width=4)
            table.add_column("Conf", justify="right", min_width=4)

            for li in extraction.line_items:
                table.add_row(
                    str(li.line_number),
                    li.sku_raw,
                    (li.title or "-")[:35],
                    f"{li.quantity:,}" if li.quantity is not None else "[dim]-[/dim]",
                    li.delivery_date or "[dim]-[/dim]",
                    f"${li.total_price:,.2f}" if li.total_price is not None else "[dim]-[/dim]",
                    li.unit_of_measure or "[dim]-[/dim]",
                    f"{li.confidence:.0%}",
                )
            console.print(table)

        # Email overrides
        if extraction.email_overrides:
            console.print()
            console.print("  [bold]Email overrides detected:[/bold]")
            for ov in extraction.email_overrides:
                console.print(f"    [yellow]>[/yellow] {ov.target_sku} · {ov.field} = [bold]{ov.new_value}[/bold]")
                if ov.original_text:
                    console.print(f"      [dim]\"{ov.original_text}\"[/dim]")

        console.print(f"  [dim]{s3_time:.2f}s[/dim]")

        # ── Stage 4: Entity Resolution ────────────────────────
        console.print()
        console.print(Rule("[bold cyan]Stage 4/5 · Entity Resolution[/bold cyan]", style="cyan"))

        supabase_client = get_supabase_client(settings)
        db = DBClient(supabase_client)

        # Build embedding cache
        embedding_cache = None
        with console.status("  [dim]Loading embedding model...[/dim]"):
            try:
                from po_processor.pipeline.embedding_cache import ProductEmbeddingCache
                products = db.get_all_products()
                all_sp = db.get_all_supplier_products()
                cache_dir = Path(settings.embedding_cache_dir) if settings.embedding_cache_dir else None
                embedding_cache = ProductEmbeddingCache(
                    model_name=settings.embedding_model,
                    cache_dir=cache_dir,
                )
                embedding_cache.build(products, supplier_products=all_sp)
                console.print(f"  [green]>[/green] Embedding cache ready ({len(products)} products)")
            except Exception as e:
                console.print(f"  [yellow]![/yellow] Embedding cache unavailable — {e}")

        with console.status("  [dim]Resolving entities...[/dim]"):
            t0 = time.time()
            gemini_client = get_gemini_client(settings)
            resolution = resolve_entities(
                extraction=extraction,
                sender_email=parsed_email.sender_email,
                db=db,
                client=gemini_client,
                settings=settings,
                embedding_cache=embedding_cache,
            )
            s4_time = time.time() - t0

        result.resolution = resolution

        # Supplier
        sup = resolution.supplier
        if sup.resolved_supplier_id:
            style = "green" if sup.match_type == "exact" else "yellow"
            console.print(
                f"  [{style}]>[/{style}] Supplier: [bold]{sup.resolved_supplier_name}[/bold] "
                f"[dim]({sup.match_type}, confidence {sup.match_confidence:.2f})[/dim]"
            )
        else:
            console.print(f"  [red]x[/red] Supplier: UNKNOWN ({sup.sender_email})")

        # PO
        po = resolution.purchase_order
        if po.resolved_po_id:
            console.print(f"  [green]>[/green] PO: [bold]{po.resolved_reference}[/bold] [dim](found in DB, id={po.resolved_po_id})[/dim]")
        elif po.resolved_reference:
            console.print(f"  [yellow]![/yellow] PO: {po.resolved_reference} [dim](not found in DB)[/dim]")

        # SKU resolution table
        resolved_count = sum(1 for s in resolution.skus if s.resolved_product_id)
        total_count = len(resolution.skus)

        console.print()
        table = Table(
            title=f"SKU Resolution Cascade ({resolved_count}/{total_count} resolved)",
            show_lines=False, padding=(0, 1), expand=False,
        )
        table.add_column("Input SKU", style="bold", min_width=10)
        table.add_column("Resolved", min_width=10)
        table.add_column("Method", min_width=14)
        table.add_column("Conf", justify="right", min_width=5)
        table.add_column("Explanation", max_width=55)

        for sku in resolution.skus:
            ms = _METHOD_STYLES.get(sku.match_type.value, "")
            table.add_row(
                sku.raw_sku,
                f"[{ms}]{sku.resolved_product_sku or '???'}[/{ms}]",
                f"[{ms}]{sku.match_type.value}[/{ms}]",
                f"{sku.match_confidence:.2f}",
                (sku.match_explanation or "")[:55],
            )
        console.print(table)
        console.print(f"  [dim]{s4_time:.2f}s[/dim]")

        # ── Stage 5: Validation ───────────────────────────────
        console.print()
        console.print(Rule("[bold cyan]Stage 5/5 · Validation Agent[/bold cyan]", style="cyan"))

        with console.status("  [dim]Running validation (L1 rules + L2 Gemini cross-check)...[/dim]"):
            t0 = time.time()
            validation = validate(
                extraction=extraction,
                resolution=resolution,
                db=db,
                client=gemini_client,
                settings=settings,
            )
            s5_time = time.time() - t0

        result.validation = validation

        # Findings count
        criticals = [ri for ri in validation.review_items if ri.severity.value == "critical"]
        warnings = [ri for ri in validation.review_items if ri.severity.value == "warning"]
        infos = [ri for ri in validation.review_items if ri.severity.value == "info"]

        console.print(
            f"  [green]>[/green] {len(validation.review_items)} findings: "
            f"[bold red]{len(criticals)} critical[/bold red], "
            f"[yellow]{len(warnings)} warning[/yellow], "
            f"[cyan]{len(infos)} info[/cyan]"
        )

        # Findings table
        if validation.review_items:
            console.print()
            table = Table(show_lines=False, padding=(0, 1), expand=False)
            table.add_column("Sev", min_width=4)
            table.add_column("Category", style="bold", min_width=18)
            table.add_column("Line", justify="right", min_width=4, style="dim")
            table.add_column("SKU", min_width=8, style="dim")
            table.add_column("Description", max_width=60)

            for ri in validation.review_items:
                table.add_row(
                    _SEVERITY_ICONS.get(ri.severity.value, "?"),
                    ri.category,
                    str(ri.line_number) if ri.line_number else "",
                    ri.raw_sku or "",
                    ri.description[:60],
                )
            console.print(table)

        # Final line status
        console.print()
        table = Table(
            title="Final Line Status",
            show_lines=False, padding=(0, 1), expand=False,
        )
        table.add_column("#", justify="right", style="dim", min_width=2)
        table.add_column("Raw SKU", style="bold", min_width=8)
        table.add_column("Resolved", min_width=8)
        table.add_column("Qty", justify="right", min_width=7)
        table.add_column("Delivery Date", min_width=12)
        table.add_column("Price", justify="right", min_width=10)
        table.add_column("Status", justify="center", min_width=8)

        for vl in validation.validated_lines:
            status = "[green]READY[/green]" if vl.ready_for_db else "[bold red]REVIEW[/bold red]"
            table.add_row(
                str(vl.line_number),
                vl.raw_sku,
                vl.resolved_product_sku or "[red]???[/red]",
                f"{vl.quantity:,}" if vl.quantity is not None else "-",
                vl.delivery_date or "-",
                f"${vl.total_price:,.2f}" if vl.total_price is not None else "-",
                status,
            )
        console.print(table)

        # Proposed Actions table
        if validation.proposed_actions:
            console.print()
            action_table = Table(
                title="Proposed Actions",
                show_lines=False, padding=(0, 1), expand=False,
            )
            action_table.add_column("Action", min_width=12)
            action_table.add_column("#", justify="right", style="dim", min_width=2)
            action_table.add_column("SKU", min_width=8)
            action_table.add_column("Description", max_width=65)

            _ACTION_STYLES = {
                "create_po": "bold green",
                "create_line": "green",
                "update_qty": "yellow",
                "update_date": "yellow",
                "no_change": "dim",
                "review": "bold red",
            }

            for pa in validation.proposed_actions:
                style = _ACTION_STYLES.get(pa.action.value, "")
                action_table.add_row(
                    f"[{style}]{pa.action.value}[/{style}]",
                    str(pa.line_number) if pa.line_number else "",
                    pa.sku or "",
                    f"[{style}]{pa.description}[/{style}]",
                )
            console.print(action_table)

        console.print(f"  [dim]{s5_time:.2f}s[/dim]")

    except POProcessorError as e:
        result.error = f"Pipeline error: {e}"
        console.print(f"\n  [red]x Pipeline error: {e}[/red]")
    except Exception as e:
        result.error = f"Unexpected error: {e}"
        console.print(f"\n  [red]x Unexpected error: {e}[/red]")

    # ── Footer ────────────────────────────────────────────────
    _print_pipeline_footer(result, pipeline_start)
    return result


def _print_pipeline_footer(result: "PipelineResult", pipeline_start: float) -> None:
    """Print the final summary panel."""
    total_elapsed = time.time() - pipeline_start
    console.print()

    if result.validation:
        border = "green" if result.validation.lines_need_review == 0 else "yellow"
        console.print(Panel(
            f"{result.validation.summary}\n"
            f"Total pipeline time: [bold]{total_elapsed:.1f}s[/bold]",
            title="[bold]Summary[/bold]",
            border_style=border,
        ))
    elif result.error:
        console.print(Panel(
            f"[red]{result.error}[/red]\n"
            f"Failed after [bold]{total_elapsed:.1f}s[/bold]",
            title="[bold red]Pipeline Error[/bold red]",
            border_style="red",
        ))


# ── Stress Test Display ──────────────────────────────────────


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

    def on_start(self, scenario: "Scenario", index: int, total: int) -> None:
        if self._task_id is not None:
            self.progress.update(
                self._task_id,
                description=f"[{index + 1}/{total}] {scenario.id}",
            )

    def on_end(self, scenario: "Scenario", result: "ScenarioResult", index: int, total: int) -> None:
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

    def finish(self, results: list["ScenarioResult"], mode: str, seed: int) -> None:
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


def _print_resolution_table(results: list["ScenarioResult"]) -> None:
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


def _print_findings_table(results: list["ScenarioResult"]) -> None:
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


def _print_failing_scenarios(results: list["ScenarioResult"]) -> None:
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


# ── Legacy single-run output (non-interactive) ───────────────


def print_single_run_result(result: "PipelineResult") -> None:
    """Print Rich output for a single pipeline run (post-hoc, no stage progress)."""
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
