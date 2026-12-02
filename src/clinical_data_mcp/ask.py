"""`ask` CLI: one natural-language question, answered through the real MCP stdio server."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

from clinical_data_mcp.host import MAX_TOOL_CALLS, Host
from clinical_data_mcp.model_api import (
    InvalidEndpoint,
    ModelClient,
    ModelError,
    ModelUnavailable,
    validate_endpoint,
)

DEFAULT_ENDPOINT = "http://127.0.0.1:8080/v1"
DEFAULT_MODEL = "qwen"
ASK_TIMEOUT = 120.0


def add_probe_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)


async def probe(args: argparse.Namespace) -> int:
    """Report endpoint reachability, installed models and native tool-call support."""
    try:
        client = ModelClient(validate_endpoint(args.endpoint), args.model)
    except InvalidEndpoint as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        report = client.probe()
    except ModelUnavailable:
        print("endpoint: unavailable", file=sys.stderr)
        return 3
    except ModelError as exc:
        print(f"endpoint: unusable ({exc})", file=sys.stderr)
        return 1
    import json

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question", help="natural-language research question")
    parser.add_argument("--db", type=Path, default=Path("data/build/clinical.sqlite3"))
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--audit-log", type=Path, default=Path("data/build/audit.jsonl"))
    parser.add_argument(
        "--min-cohort", type=int, default=10, help="operator-set disclosure threshold"
    )
    parser.add_argument(
        "--max-tool-calls", type=int, default=MAX_TOOL_CALLS, help="per-question tool budget"
    )
    parser.add_argument("--json", action="store_true", help="emit a JSON summary")


def _server_params(args: argparse.Namespace) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "clinical_data_mcp",
            "serve",
            "--db",
            str(args.db),
            "--min-cohort",
            str(args.min_cohort),
            "--audit-log",
            str(args.audit_log),
        ],
    )


async def run(args: argparse.Namespace) -> int:
    try:
        endpoint = validate_endpoint(args.endpoint)
    except InvalidEndpoint as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    client = ModelClient(endpoint, args.model)
    params = _server_params(args)

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            host = Host(session, client, max_tool_calls=args.max_tool_calls)
            try:
                answer = await asyncio.wait_for(host.ask(args.question), timeout=ASK_TIMEOUT)
            except TimeoutError:
                print("error: question timed out", file=sys.stderr)
                return 1

    if args.json:
        import json

        print(
            json.dumps(
                {
                    "question": answer.question,
                    "outcome": answer.outcome,
                    "detail": answer.detail,
                    "tool_calls": answer.tool_calls,
                    "evidence": [
                        {
                            "tool": item.tool,
                            "arguments": item.arguments,
                            "status": item.status,
                            "reason": item.reason,
                            "data": item.data,
                        }
                        for item in answer.evidence
                    ],
                    "prose": answer.prose,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(answer.render())
    if answer.outcome == "model_unavailable":
        return 3
    return 0 if answer.ok else 1
