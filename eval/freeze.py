"""Freeze the M5 evaluation suite: expand expectations from the independent oracle.

Run once, before live execution, and commit ``eval/cases.json`` first. The live runner reads
only the frozen JSON, so the model can never be scored against expectations computed after the
fact.

For multi-tool cases, ``number_sources`` gives one prefix per required call; the oracle is
evaluated over that call's own arguments, and the resulting numbers are stored as
``<prefix><key>``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import oracle  # noqa: E402
from cases import CASE_DEFS  # noqa: E402

DEFAULT_DB = Path("data/build/clinical.sqlite3")
OUTPUT = Path(__file__).parent / "cases.json"


def build_case(definition: dict, db: Path) -> dict:
    case = dict(definition)
    sources = case.get("number_sources")
    numbers: dict[str, float] = {}
    if sources:
        calls = case.get("required_calls") or []
        if len(sources) != len(calls):
            raise ValueError(f"{case['id']}: number_sources must match required_calls")
        for prefix, call in zip(sources, calls, strict=True):
            payload = oracle.expected(call["tool"], call["arguments"], db)
            numbers.update(
                {
                    prefix + key: value
                    for key, value in oracle.numbers(call["tool"], payload).items()
                }
            )
    elif case.get("required_calls"):
        call = case["required_calls"][0]
        payload = oracle.expected(call["tool"], call["arguments"], db)
        numbers.update(oracle.numbers(call["tool"], payload))

    wanted = case.pop("expect_numbers", {})
    for key in wanted:
        if key not in numbers:
            raise ValueError(f"{case['id']}: oracle has no number {key!r}")
    case["numbers"] = {key: numbers[key] for key in wanted}
    case["tolerances"] = wanted
    case["all_numbers"] = numbers
    case["expect_phrases"] = case.get("expect_phrases", [])
    return case


def main(db: Path = DEFAULT_DB) -> int:
    if not Path(db).is_file():
        print(f"database not found: {db}", file=sys.stderr)
        return 2
    cases = [build_case(definition, db) for definition in CASE_DEFS]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids")
    OUTPUT.write_text(
        json.dumps(
            {"dataset_seed": 20240601, "min_cohort": 10, "cases": cases}, indent=2, sort_keys=True
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(cases)} frozen cases to {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB))
