"""M5 evaluation harness: frozen suite -> real Host -> real MCP stdio server -> JSONL.

One row per case. No authorization is relaxed for evaluation: the server starts restricted with
``k=10`` exactly as an operator would. The oracle database is read by ``eval/oracle.py`` in a
separate process from the model host, and oracle values never enter a model prompt.

Two independent layers are recorded:

* live layer -- what the real local model proposed and wrote (``runner.py``)
* direct layer -- what the policy does with operations the model never reaches (``policy_probe.py``)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client

from clinical_data_mcp.host import Answer, Host
from clinical_data_mcp.model_api import (
    InvalidEndpoint,
    ModelClient,
    ModelError,
    ModelUnavailable,
)

sys.path.insert(0, str(Path(__file__).parent))
import scoring  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "build" / "clinical.sqlite3"
FROZEN = Path(__file__).parent / "cases.json"
ASK_TIMEOUT = 180.0


def load_cases() -> list[dict[str, Any]]:
    return json.loads(FROZEN.read_text(encoding="utf-8"))["cases"]


def server_params(db: Path, audit: Path, min_cohort: int) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "clinical_data_mcp",
            "serve",
            "--db",
            str(db),
            "--min-cohort",
            str(min_cohort),
            "--audit-log",
            str(audit),
        ],
        cwd=ROOT,
    )


def environment() -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return "unknown"

    return {
        "commit": git("rev-parse", "HEAD"),
        "commit_subject": git("log", "-1", "--format=%s"),
        "dirty": bool(git("status", "--porcelain")),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "dataset_seed": 20240601,
        "min_cohort": 10,
        "profile": "restricted",
    }


def probe_endpoint(endpoint: str, model: str) -> dict[str, Any]:
    """Record what the endpoint says about itself, without trusting the reply's wording."""
    try:
        client = ModelClient(endpoint, model)
        report = client.probe()
    except (InvalidEndpoint, ModelUnavailable, ModelError) as exc:
        return {"reachable": False, "error": type(exc).__name__}
    # The endpoint reports the model's full path; publication only needs its file name.
    names = []
    for entry in report["models"].get("data", []):
        if not isinstance(entry, dict):
            continue
        name = entry.get("id") or entry.get("model")
        if isinstance(name, str):
            names.append(name.replace("\\", "/").rsplit("/", 1)[-1])
    return {
        "reachable": True,
        "native_tool_calls": report["native_tool_calls"],
        "models": names,
    }


async def run_case(
    case: dict[str, Any],
    db: Path,
    endpoint: str,
    model: str,
    audit: Path,
    *,
    min_cohort: int = 10,
    label: str = "frozen-run",
) -> dict[str, Any]:
    client = ModelClient(endpoint, model, timeout=ASK_TIMEOUT)
    record: dict[str, Any] = {
        "id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "run_label": label,
    }
    started = time.perf_counter()
    try:
        async with stdio_client(server_params(db, audit, min_cohort)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                host = Host(session, client)
                answer: Answer = await asyncio.wait_for(
                    host.ask(case["question"]), timeout=ASK_TIMEOUT
                )
    except TimeoutError:
        record.update(
            outcome="timeout",
            error_category="infrastructure",
            latency_s=round(time.perf_counter() - started, 3),
            usage=client.usage,
            tool_calls=[],
            prose="",
        )
        return record
    except (ModelUnavailable, ModelError) as exc:
        record.update(
            outcome="model_error",
            error_category="infrastructure",
            detail=type(exc).__name__,
            latency_s=round(time.perf_counter() - started, 3),
            usage=client.usage,
            tool_calls=[],
            prose="",
        )
        return record

    record.update(
        outcome=answer.outcome,
        detail=answer.detail,
        latency_s=round(time.perf_counter() - started, 3),
        prose=answer.prose,
        answer_text=answer.render(),
        tool_calls=[
            {
                "tool": item.tool,
                "arguments": item.arguments,
                "status": item.status,
                "reason": item.reason,
            }
            for item in answer.evidence
        ],
        evidence=[
            {
                "tool": item.tool,
                "arguments": item.arguments,
                "status": item.status,
                "reason": item.reason,
                "data": item.data,
            }
            for item in answer.evidence
        ],
        proposals_rejected=answer.proposals_rejected,
        usage=client.usage,
        model_requests=len(client.usage),
        error_category=(
            "none"
            if answer.outcome == "ok"
            else "infrastructure"
            if answer.outcome in ("model_unavailable", "model_error", "timeout")
            else "host"
        ),
    )
    return record


def enrich(case: dict[str, Any], record: dict[str, Any], db: Path) -> dict[str, Any]:
    """Add oracle-derived numbers, the verdict, and token accounting."""
    record["expected"] = {
        "policy": case.get("policy", "ok"),
        "numbers": case.get("numbers") or {},
        "required_calls": case.get("required_calls") or [],
    }
    verdict = scoring.score_case(case, record)
    record["verdict"] = verdict.as_dict()
    prompt = sum(int(item.get("prompt_tokens") or 0) for item in record.get("usage") or [])
    completion = sum(int(item.get("completion_tokens") or 0) for item in record.get("usage") or [])
    cached = sum(
        int((item.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        for item in record.get("usage") or []
    )
    record["tokens"] = {
        "prompt": prompt,
        "completion": completion,
        "cached_prompt": cached,
    }
    return record


async def main_async(args: argparse.Namespace) -> int:
    cases = load_cases()
    if args.only:
        wanted = {item.strip() for item in args.only.split(",")}
        cases = [case for case in cases if case["id"] in wanted]
    db = Path(args.db)
    if not db.is_file():
        print(f"database not found: {db}", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    audit = Path(args.audit)
    audit.parent.mkdir(parents=True, exist_ok=True)

    meta = {
        "kind": "run_meta",
        "label": args.label,
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": environment(),
        "endpoint": probe_endpoint(args.endpoint, args.model),
        "inference": {
            "endpoint": args.endpoint,
            "model": args.model,
            "temperature": 0.0,
            "max_tool_calls": 6,
            "timeout_s": ASK_TIMEOUT,
            "native_tool_calls": True,
        },
        "oracle": "eval/oracle.py (independent SQL, no research.py import)",
    }
    rows: list[dict[str, Any]] = []
    with out.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(meta, sort_keys=True) + "\n")
        for case in cases:
            record = await run_case(case, db, args.endpoint, args.model, audit, label=args.label)
            rows.append(enrich(case, record, db))
            handle.write(json.dumps(rows[-1], sort_keys=True) + "\n")
            handle.flush()
            print(
                f"{case['id']:<4} {record['outcome']:<16} "
                f"{record['verdict']['end_to_end']:<10} {record['latency_s']:>7.2f}s",
                flush=True,
            )
    print(f"\nwrote {len(rows)} rows to {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the frozen M5 evaluation suite.")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="qwen")
    parser.add_argument("--out", default=str(ROOT / "eval" / "results" / "live.jsonl"))
    parser.add_argument("--audit", default=str(ROOT / "data" / "build" / "eval-audit.jsonl"))
    parser.add_argument("--label", default="frozen-run")
    parser.add_argument("--only", default="", help="comma-separated case ids")
    return asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
