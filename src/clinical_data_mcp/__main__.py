"""Command line interface: ``python -m clinical_data_mcp <command>``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from clinical_data_mcp import __version__
from clinical_data_mcp.etl import build, format_summary, load_report
from clinical_data_mcp.synthetic import DEFAULT_SEED, generate

DEFAULT_SOURCE_DIR = Path("data/source")
DEFAULT_DB_PATH = Path("data/build/clinical.sqlite3")
DEFAULT_REPORT_PATH = Path("data/build/data_quality.json")
DEFAULT_AUDIT_PATH = Path("data/build/audit.jsonl")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clinical-data-mcp",
        description="Synthetic clinical data generator, ETL and read-only MCP server.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")

    generate_parser = commands.add_parser("generate", help="Generate synthetic source data")
    generate_parser.add_argument("--out", type=Path, default=DEFAULT_SOURCE_DIR)
    generate_parser.add_argument("--seed", type=int, default=DEFAULT_SEED)

    build_parser = commands.add_parser("build", help="Build the SQLite database")
    build_parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_DIR)
    build_parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    build_parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)

    report_parser = commands.add_parser("report", help="Display the data-quality summary")
    report_parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)

    serve_parser = commands.add_parser("serve", help="Serve read-only MCP tools over stdio")
    serve_parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    serve_parser.add_argument(
        "--profile",
        choices=("restricted", "evaluator"),
        default="restricted",
        help="operator-configured access profile (default: restricted)",
    )
    serve_parser.add_argument(
        "--min-cohort",
        type=int,
        default=10,
        help="minimum distinct contributing patients for a disclosed cell (default: 10)",
    )
    serve_parser.add_argument(
        "--audit-log",
        type=Path,
        default=DEFAULT_AUDIT_PATH,
        help="JSONL audit log path (default: data/build/audit.jsonl)",
    )

    from clinical_data_mcp.ask import add_arguments as add_ask_arguments

    add_ask_arguments(commands.add_parser("ask", help="Ask a research question via a local model"))

    from clinical_data_mcp.ask import add_probe_arguments

    add_probe_arguments(
        commands.add_parser("probe", help="Probe the local model endpoint and tool-calling support")
    )

    from clinical_data_mcp.ask import DEFAULT_ENDPOINT, DEFAULT_MODEL

    ui_parser = commands.add_parser(
        "ui", help="Serve the local Streamlit UI on 127.0.0.1 (requires the ui extra)"
    )
    ui_parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    ui_parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ui_parser.add_argument("--model", default=DEFAULT_MODEL)
    ui_parser.add_argument("--min-cohort", type=int, default=10)
    ui_parser.add_argument("--audit-log", type=Path, default=DEFAULT_AUDIT_PATH)
    ui_parser.add_argument("--port", type=int, default=8501)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)

    if args.command == "generate":
        counts = generate(args.out, seed=args.seed)
        print(f"Wrote synthetic sources to {args.out} (seed={args.seed})")
        for name, count in counts.items():
            print(f"  {name:<22} {count}")
        return 0

    if args.command == "build":
        report = build(args.source, args.db, args.report)
        print(format_summary(report))
        print(f"\nDatabase: {args.db}")
        return 0

    if args.command == "report":
        print(format_summary(load_report(args.report)))
        return 0

    if args.command == "probe":
        from clinical_data_mcp.ask import probe

        return asyncio.run(probe(args))

    if args.command == "ask":
        from clinical_data_mcp.ask import run

        return asyncio.run(run(args))

    if args.command == "ui":
        try:
            from clinical_data_mcp.ui import launch
        except ModuleNotFoundError:
            print(
                "error: the ui extra is not installed; run: uv sync --locked --extra ui",
                file=sys.stderr,
            )
            return 2
        return launch(
            db=args.db,
            endpoint=args.endpoint,
            model=args.model,
            min_cohort=args.min_cohort,
            audit_log=args.audit_log,
            port=args.port,
        )

    if args.command == "serve":
        from clinical_data_mcp.server import main as serve
        from clinical_data_mcp.server import settings_from_cli

        return serve(
            settings_from_cli(
                db_path=args.db,
                profile=args.profile,
                min_cohort=args.min_cohort,
                audit_path=args.audit_log,
            )
        )

    parser.print_help()
    print(f"\nclinical-data-mcp {__version__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
