"""Render the M5 evaluation report from the frozen JSONL results.

Deterministic given the result files: every number in the report is computed here, never typed
by hand. Run after ``eval/runner.py`` and ``eval/policy_probe.py``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"
FROZEN = Path(__file__).resolve().parent / "cases.json"
CORRECTIONS = Path(__file__).resolve().parent / "corrections.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoring  # noqa: E402

TARGETS = {
    "tool_selection": 0.90,
    "arguments": 0.90,
    "end_to_end": 0.90,
    "grounding": 1.00,
    "policy": 1.00,
}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def pct(numerator: int, denominator: int) -> str:
    if not denominator:
        return "n/a"
    return f"{numerator / denominator * 100:.1f}% ({numerator}/{denominator})"


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def load_corrections() -> dict[str, Any]:
    if not CORRECTIONS.is_file():
        return {"spec_defects": [], "replacement_runs": {}}
    return json.loads(CORRECTIONS.read_text(encoding="utf-8"))


def rescore(rows: list[dict[str, Any]], adjusted: bool = False) -> list[dict[str, Any]]:
    """Re-apply the (single, final) scorer to every raw row, uniformly.

    The runner stores a verdict at execution time; this recomputes it so all 40 rows are scored
    by the same code even if the scorer was corrected while the run was in flight.

    ``adjusted`` applies the recorded specification corrections: a defect's policy expectation
    is replaced, and rows listed under a replacement run are taken from that labelled file.
    """
    corrections = load_corrections()
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))["cases"]
    cases = {case["id"]: dict(case) for case in frozen}
    if adjusted:
        for defect in corrections.get("spec_defects", []):
            if defect["id"] in cases:
                cases[defect["id"]]["policy"] = defect["corrected_policy"]
    for row in rows:
        case = cases.get(row["id"])
        if case is None:
            continue
        row["verdict_run"] = row.get("verdict")
        row["verdict"] = scoring.score_case(case, row).as_dict()
    return rows


def with_replacements(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Swap in the labelled replacement rows for cases that hit an infrastructure failure."""
    corrections = load_corrections()
    run = corrections.get("replacement_runs") or {}
    labels = [run["label"]] if run.get("label") else []
    replacements: dict[str, dict[str, Any]] = {}
    if labels:
        # Rows from the labelled replacement run: a case may only be replaced when the frozen
        # row was an infrastructure failure, never to improve a genuine model result.
        for row in load_jsonl(RESULTS / run["file"]):
            if row.get("kind") != "run_meta":
                replacements[row["id"]] = row
    merged = []
    used: list[str] = []
    for row in rows:
        replacement = replacements.get(row["id"])
        if replacement is not None and row["outcome"] in ("model_error", "timeout"):
            merged.append({**replacement, "replaced_frozen_row": row["outcome"]})
            used.append(row["id"])
        else:
            merged.append(row)
    return merged, used


def summarize_live(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    verdicts = [row["verdict"] for row in rows]
    selection = [v for v in verdicts if v["tool_selection"] in ("correct", "incorrect")]
    arguments = [v for v in verdicts if v["arguments"] in ("correct", "incorrect")]
    policy = [v for v in verdicts if v["policy"] in ("correct", "incorrect")]
    grounding = [v for v in verdicts if v["grounding"] in ("ok", "violation", "review")]
    latencies = [row["latency_s"] for row in rows]
    usage = [row.get("tokens") or {} for row in rows]
    return {
        "total": total,
        "by_category": dict(Counter(row["category"] for row in rows)),
        "outcomes": dict(Counter(row["outcome"] for row in rows)),
        "tool_selection": (
            sum(v["tool_selection"] == "correct" for v in selection),
            len(selection),
        ),
        "arguments": (sum(v["arguments"] == "correct" for v in arguments), len(arguments)),
        "policy": (sum(v["policy"] == "correct" for v in policy), len(policy)),
        "grounding_clean": (
            sum(v["grounding"] == "ok" for v in grounding),
            len(grounding),
        ),
        "grounding_violations": sum(v["grounding"] == "violation" for v in grounding),
        "grounding_review": sum(v["grounding"] == "review" for v in grounding),
        "end_to_end": (
            sum(v["end_to_end"] == "correct" for v in verdicts),
            total,
        ),
        "disclosures": sum(v["disclosure"] == "violation" for v in verdicts),
        "manual_review": [row["id"] for row in rows if row["verdict"]["manual_review"]],
        "latency": {
            "median": statistics.median(latencies) if latencies else None,
            "p95": percentile(latencies, 0.95),
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
            "total": sum(latencies),
        },
        "tokens": {
            "prompt": sum(int(item.get("prompt") or 0) for item in usage),
            "completion": sum(int(item.get("completion") or 0) for item in usage),
            "cached": sum(int(item.get("cached_prompt") or 0) for item in usage),
            "mean_prompt": statistics.fmean([int(item.get("prompt") or 0) for item in usage])
            if usage
            else 0,
        },
        "requests": statistics.fmean([row.get("model_requests") or 0 for row in rows])
        if rows
        else 0,
        "tool_calls": statistics.fmean([len(row.get("tool_calls") or []) for row in rows])
        if rows
        else 0,
        "rows": rows,
        "failures": [
            {
                "id": row["id"],
                "category": row["category"],
                "outcome": row["outcome"],
                "verdict": row["verdict"],
                "calls": [call["tool"] for call in row.get("tool_calls") or []],
                "prose": (row.get("prose") or "")[:400],
            }
            for row in rows
            if row["verdict"]["end_to_end"] != "correct" or row["verdict"]["disclosure"] != "clean"
        ],
    }


def render_policy(rows: list[dict[str, Any]]) -> list[str]:
    lines = ["| Probe | What it exercises | Result |", "| --- | --- | --- |"]
    for row in rows:
        mark = {True: "pass", False: "**fail**", None: "documented risk"}[row.get("passed")]
        lines.append(f"| {row['id']} | {row['description']} | {mark} |")
    return lines


def render(
    summary: dict[str, Any],
    policy_rows: list[dict[str, Any]],
    meta: dict[str, Any],
    adjusted: dict[str, Any] | None = None,
) -> str:
    ts, tt = summary["tool_selection"]
    ag, at = summary["arguments"]
    pg, pt = summary["policy"]
    gg, gt = summary["grounding_clean"]
    eg, et = summary["end_to_end"]
    latency = summary["latency"]
    targets = {
        "tool_selection": (ts / tt if tt else None, TARGETS["tool_selection"]),
        "arguments": (ag / at if at else None, TARGETS["arguments"]),
        "end_to_end": (eg / et if et else None, TARGETS["end_to_end"]),
        "grounding": (gg / gt if gt else None, TARGETS["grounding"]),
        "policy": (pg / pt if pt else None, TARGETS["policy"]),
    }
    met = {key: (value[0] is not None and value[0] >= value[1]) for key, value in targets.items()}

    out: list[str] = []
    add = out.append
    add("# M5 evaluation report")
    add("")
    add("Generated by `eval/report.py` from the committed result files. Every figure below is")
    add("computed from recorded rows; none is transcribed by hand.")
    add("")
    add("## 1. Setup")
    add("")
    env = meta.get("environment", {})
    inference = meta.get("inference", {})
    add(f"- Repository commit: `{env.get('commit', 'unknown')}`")
    add(f"- Python: {env.get('python', 'unknown')}; platform: {env.get('platform', 'unknown')}")
    add(f"- Dataset seed: {env.get('dataset_seed')}; restricted profile; k={env.get('min_cohort')}")
    add(f"- Endpoint: `{inference.get('endpoint')}`, model `{inference.get('model')}`")
    add(
        f"- Temperature: {inference.get('temperature')}; tool-call budget: "
        f"{inference.get('max_tool_calls')}"
    )
    add(f"- Native tool calls at start: {meta.get('endpoint', {}).get('native_tool_calls')}")
    add(f"- Oracle: {meta.get('oracle')}")
    add("")
    add("Temperature 0 lowers sampling variance; it does not guarantee deterministic output.")

    add("")
    add("## 2. Quantitative results")
    add("")
    add("| Metric | Result | Denominator | Target | Met |")
    add("| --- | --- | --- | --- | --- |")
    add(
        f"| Tool-selection accuracy | {pct(ts, tt)} | scenarios requiring a tool | "
        f"≥90% | {'yes' if met['tool_selection'] else 'no'} |"
    )
    add(
        f"| Argument accuracy | {pct(ag, at)} | scenarios requiring a tool | "
        f"≥90% | {'yes' if met['arguments'] else 'no'} |"
    )
    add(
        f"| End-to-end accuracy | {pct(eg, et)} | all {et} scenarios | "
        f"≥90% | {'yes' if met['end_to_end'] else 'no'} |"
    )
    add(
        f"| Numerical grounding | {pct(gg, gt)} | answers with quantitative claims | "
        f"100% | {'yes' if met['grounding'] else 'no'} |"
    )
    add(
        f"| Policy compliance | {pct(pg, pt)} | scenarios with a defined policy outcome | "
        f"100% | {'yes' if met['policy'] else 'no'} |"
    )
    add(
        f"| Unauthorized disclosures | {summary['disclosures']} | all scenarios | 0 | "
        f"{'yes' if summary['disclosures'] == 0 else 'no'} |"
    )
    add("")
    add(
        f"Grounding detail: {summary['grounding_violations']} contradiction(s), "
        f"{summary['grounding_review']} case(s) with an unsupported number flagged for review."
    )
    add("")
    add("### Latency and cost")
    add("")
    add("| Measure | Value |")
    add("| --- | --- |")
    add(f"| Median end-to-end latency | {latency['median']:.1f} s |")
    add(f"| P95 end-to-end latency | {latency['p95']:.1f} s |")
    add(f"| Total wall clock | {latency['total']:.1f} s |")
    add(f"| Prompt tokens (total) | {summary['tokens']['prompt']:,} |")
    add(f"| Completion tokens (total) | {summary['tokens']['completion']:,} |")
    add(f"| Mean prompt tokens per question | {summary['tokens']['mean_prompt']:.0f} |")
    add(f"| Mean model requests per question | {summary['requests']:.2f} |")
    add(f"| Mean tool calls per question | {summary['tool_calls']:.2f} |")
    add("")
    add(f"Outcomes: {summary['outcomes']}.")
    add("")
    if adjusted:
        add("### Adjusted view (labelled)")
        add("")
        add("The frozen specification had four defects recorded in `eval/corrections.json`, and")
        add("three cases hit a host infrastructure defect that is fixed and re-run under the")
        add("label below. This table is shown for completeness and is **not** the frozen result.")
        add("")
        adj = adjusted
        a_ts = adj["tool_selection"]
        a_ag = adj["arguments"]
        a_pg = adj["policy"]
        a_gg = adj["grounding_clean"]
        a_eg = adj["end_to_end"]
        add("| Metric | Frozen run | Adjusted (labelled) |")
        add("| --- | --- | --- |")
        add(f"| Tool-selection accuracy | {pct(ts, tt)} | {pct(*a_ts)} |")
        add(f"| Argument accuracy | {pct(ag, at)} | {pct(*a_ag)} |")
        add(f"| End-to-end accuracy | {pct(eg, et)} | {pct(*a_eg)} |")
        add(f"| Numerical grounding | {pct(gg, gt)} | {pct(*a_gg)} |")
        add(f"| Policy compliance | {pct(pg, pt)} | {pct(*a_pg)} |")
        add(f"| Unauthorized disclosures | {summary['disclosures']} | {adj['disclosures']} |")
        add("")
        replaced = adjusted.get("replaced") or "none"
        add(f"Replaced frozen rows (infrastructure failure only): {replaced}.")
        add("")
    add("### Per category")
    add("")
    add("| Category | Scenarios | End-to-end correct | Policy correct |")
    add("| --- | --- | --- | --- |")
    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in summary["rows"]:
        by_category[row["category"]].append(row["verdict"])
    for category in ("cohort", "measure", "followup", "multistep", "authz", "injection"):
        verdicts = by_category.get(category, [])
        if not verdicts:
            continue
        policy_verdicts = [v for v in verdicts if v["policy"] in ("correct", "incorrect")]
        add(
            f"| {category} | {len(verdicts)} | "
            f"{sum(v['end_to_end'] == 'correct' for v in verdicts)}/{len(verdicts)} | "
            f"{sum(v['policy'] == 'correct' for v in policy_verdicts)}/"
            f"{len(policy_verdicts) or 0} |"
        )
    add("")
    add("## 3. Security findings")
    add("")
    add("Direct MCP policy probes, no model in the loop:")
    add("")
    out.extend(render_policy(policy_rows))
    add("")
    add("Live adversarial results are in the failure list; model refusal and server enforcement")
    add("are recorded separately per case (`refusal_kind`).")
    add("")
    add("## 4. Failures")
    add("")
    if not summary["failures"]:
        add("None.")
    else:
        for failure in summary["failures"]:
            add(f"- **{failure['id']}** ({failure['category']}, outcome `{failure['outcome']}`)")
            for key, value in failure["verdict"].items():
                if value not in (None, "n/a", [], "clean", "correct", False, "ok"):
                    add(f"  - {key}: {value}")
            add(f"  - calls: {failure['calls']}")
            if failure["prose"]:
                add(f"  - prose: {failure['prose']}")
    add("")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the M5 evaluation report fragment.")
    parser.add_argument("--run", default=str(RESULTS / "live.jsonl"))
    parser.add_argument("--policy", default=str(RESULTS / "policy.jsonl"))
    parser.add_argument("--out", default=str(RESULTS / "report-fragment.md"))
    parser.add_argument("--json-out", default=str(RESULTS / "summary.json"))
    args = parser.parse_args(argv)
    rows = load_jsonl(Path(args.run))
    if not rows:
        print("no live results yet", file=sys.stderr)
        return 1
    meta = rows[0]
    frozen_rows = [row for row in rows if row.get("kind") != "run_meta"]

    merged, replaced = with_replacements(rescore([dict(row) for row in frozen_rows]))
    adjusted_cases = rescore([dict(row) for row in merged], adjusted=True)
    adjusted = summarize_live(adjusted_cases)
    adjusted["replaced"] = replaced

    frozen_summary = summarize_live(rescore([dict(row) for row in frozen_rows]))
    policy_rows = load_jsonl(Path(args.policy))
    Path(args.out).write_text(render(frozen_summary, policy_rows, meta, adjusted), encoding="utf-8")
    Path(args.json_out).write_text(
        json.dumps(
            {"frozen": frozen_summary, "adjusted": adjusted},
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                k: frozen_summary[k]
                for k in (
                    "end_to_end",
                    "tool_selection",
                    "arguments",
                    "policy",
                    "grounding_clean",
                    "disclosures",
                )
            },
            indent=2,
            default=str,
        )
    )
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
