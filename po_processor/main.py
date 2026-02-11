"""CLI entrypoint for PO email processing pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from po_processor.config import Settings, init_langfuse
from po_processor.pipeline.orchestrator import run_pipeline


def _setup_logging(verbose: bool) -> None:
    if verbose:
        # Verbose: show our logs at DEBUG, third-party at WARNING
        logging.basicConfig(
            level=logging.WARNING,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            stream=sys.stderr,
        )
        logging.getLogger("po_processor").setLevel(logging.DEBUG)
    else:
        # Default: suppress all log output, let Rich display handle user feedback
        logging.basicConfig(
            level=logging.WARNING,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            stream=sys.stderr,
        )

    # Silence noisy third-party loggers that spam tracebacks
    for noisy in ("opentelemetry", "openinference", "google_genai", "sentence_transformers", "docling"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)


def _cmd_process(args: argparse.Namespace) -> None:
    """Handle the 'process' subcommand (single .eml processing)."""
    _setup_logging(args.verbose)

    eml_path = Path(args.eml_path)
    if not eml_path.exists():
        print(f"Error: File not found: {eml_path}", file=sys.stderr)
        sys.exit(1)

    settings = Settings()
    if args.model:
        settings = Settings(gemini_model=args.model)

    init_langfuse(settings)

    use_json = args.json

    if use_json:
        # JSON-only mode: run pipeline silently, output JSON to stdout
        result = run_pipeline(eml_path, settings=settings)

        output_json = result.to_json(indent=2)
        if args.output:
            Path(args.output).write_text(output_json)
            print(f"Results written to {args.output}", file=sys.stderr)
        else:
            print(output_json)

        if result.error:
            sys.exit(1)
    else:
        # Interactive Rich mode (default)
        from po_processor.cli.display import run_pipeline_interactive, console

        result = run_pipeline_interactive(eml_path, settings)

        # Save JSON output if requested
        if args.output:
            output_json = result.to_json(indent=2)
            Path(args.output).write_text(output_json)
            console.print(f"\n[dim]Results saved to {args.output}[/dim]")

        if result.error:
            sys.exit(1)


def _cmd_stress_test(args: argparse.Namespace) -> None:
    """Handle the 'stress-test' subcommand."""
    _setup_logging(args.verbose)

    settings = Settings()
    if args.model:
        settings = Settings(gemini_model=args.model)

    init_langfuse(settings)

    scenario_ids = None
    if args.scenarios:
        scenario_ids = [s.strip() for s in args.scenarios.split(",")]

    output_dir = Path(args.output_dir) if args.output_dir else None

    from po_processor.cli.display import StressTestDisplay
    from po_processor.stress.runner import run_stress_test

    display = StressTestDisplay()

    from po_processor.stress.scenarios import get_scenarios
    scenarios = get_scenarios(args.seed)
    if scenario_ids:
        scenarios = [s for s in scenarios if s.id in set(scenario_ids)]

    display.start(len(scenarios))

    results = run_stress_test(
        mode=args.mode,
        seed=args.seed,
        scenario_ids=scenario_ids,
        settings=settings,
        output_dir=output_dir,
        on_start=display.on_start,
        on_end=display.on_end,
    )

    display.finish(results, mode=args.mode, seed=args.seed)


def _cmd_red_team(args: argparse.Namespace) -> None:
    """Handle the 'red-team' subcommand."""
    _setup_logging(args.verbose)

    settings = Settings()
    if args.model:
        settings = Settings(gemini_model=args.model)

    # Skip Langfuse for red-team — too many Gemini calls, exporter timeouts cause hangs

    output_dir = Path(args.output_dir)

    from po_processor.redteam.display import RedTeamDisplay
    from po_processor.redteam.runner import run_red_team

    display = RedTeamDisplay()

    session = run_red_team(
        num_rounds=args.rounds,
        scenarios_per_round=args.scenarios,
        settings=settings,
        output_dir=output_dir,
        on_round_start=display.on_round_start,
        on_scenario_start=display.on_scenario_start,
        on_scenario_end=display.on_scenario_end,
        on_round_end=display.on_round_end,
    )

    display.finish(session)


def main():
    parser = argparse.ArgumentParser(
        description="Process purchase order emails and extract structured data"
    )
    subparsers = parser.add_subparsers(dest="command")

    # ── process subcommand ───────────────────────────────────
    process_parser = subparsers.add_parser(
        "process",
        help="Process a single .eml file",
    )
    process_parser.add_argument("eml_path", type=str, help="Path to .eml file")
    process_parser.add_argument("-o", "--output", type=str, default=None, help="Save JSON output to file")
    process_parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose debug logging")
    process_parser.add_argument("--model", type=str, default=None, help="Override Gemini model")
    process_parser.add_argument("--json", action="store_true", help="Output raw JSON only (no Rich display)")
    # Keep --rich for backward compat (it's now the default, so it's a no-op)
    process_parser.add_argument("--rich", action="store_true", help=argparse.SUPPRESS)
    process_parser.set_defaults(func=_cmd_process)

    # ── stress-test subcommand ───────────────────────────────
    stress_parser = subparsers.add_parser(
        "stress-test",
        help="Run stress tests with synthetic PO emails",
    )
    stress_parser.add_argument("--mode", choices=["real", "mock"], default="mock", help="Test mode (default: mock)")
    stress_parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    stress_parser.add_argument("--scenarios", type=str, default=None, help="Comma-separated scenario IDs to run")
    stress_parser.add_argument("--output-dir", type=str, default=None, help="Output directory for generated files")
    stress_parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")
    stress_parser.add_argument("--model", type=str, default=None, help="Override Gemini model")
    stress_parser.set_defaults(func=_cmd_stress_test)

    # ── red-team subcommand ──────────────────────────────────
    redteam_parser = subparsers.add_parser(
        "red-team",
        help="Run adversarial red team testing against the pipeline",
    )
    redteam_parser.add_argument("--rounds", type=int, default=3, help="Number of adversarial rounds (default: 3)")
    redteam_parser.add_argument("--scenarios", type=int, default=5, help="Scenarios per round (default: 5)")
    redteam_parser.add_argument("--output-dir", type=str, default="redteam_results", help="Output directory (default: redteam_results)")
    redteam_parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")
    redteam_parser.add_argument("--model", type=str, default=None, help="Override Gemini model")
    redteam_parser.set_defaults(func=_cmd_red_team)

    args = parser.parse_args()

    # Backward compatibility: if first arg is a file path, treat as 'process'
    if args.command is None:
        # Check if any positional args look like a file path
        if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
            candidate = sys.argv[1]
            if Path(candidate).suffix or "/" in candidate or "\\" in candidate:
                # Re-parse as process command
                sys.argv.insert(1, "process")
                args = parser.parse_args()
            else:
                parser.print_help()
                sys.exit(1)
        else:
            parser.print_help()
            sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
