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
    log_level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )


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

    result = run_pipeline(eml_path, settings=settings)

    # Rich output if requested
    if args.rich:
        from po_processor.cli.display import print_single_run_result
        print_single_run_result(result)
    else:
        output_json = result.to_json(indent=2)
        if args.output:
            output_path = Path(args.output)
            output_path.write_text(output_json)
            print(f"Results written to {output_path}", file=sys.stderr)
        else:
            print(output_json)

    # Print summary to stderr
    if result.validation:
        print(f"\n{'='*60}", file=sys.stderr)
        print(f"SUMMARY: {result.validation.summary}", file=sys.stderr)
        print(f"{'='*60}", file=sys.stderr)

        if result.validation.lines_need_review > 0:
            print("\nItems needing human review:", file=sys.stderr)
            for ri in result.validation.review_items:
                if ri.severity.value == "critical":
                    print(f"  [CRITICAL] {ri.description}", file=sys.stderr)

    if result.error:
        print(f"\nERROR: {result.error}", file=sys.stderr)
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
    process_parser.add_argument("-o", "--output", type=str, default=None, help="Output JSON file path")
    process_parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")
    process_parser.add_argument("--model", type=str, default=None, help="Override Gemini model")
    process_parser.add_argument("--rich", action="store_true", help="Use Rich terminal output")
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
