"""Policy, disclosure and audit tests, plus the direct-call enforcement path.

These exercise the server object without MCP so each rule is pinned at its boundary; the
protocol tests cover the same rules over the wire.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from clinical_data_mcp import research
from clinical_data_mcp.audit import AuditError, AuditLog, new_event
from clinical_data_mcp.etl import build
from clinical_data_mcp.policy import (
    DEFAULT_MIN_COHORT,
    POLICY_VERSION,
    RESTRICTED,
    Policy,
    PolicyError,
)
from clinical_data_mcp.research import open_database
from clinical_data_mcp.server import Settings, build_server, settings_from_cli

RESEARCH = Path(__file__).parent / "fixtures" / "research"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "research.sqlite3"
    build(RESEARCH, path)
    return path


def _server(tmp_path: Path, db: Path, profile: str = RESTRICTED, k: int = 2):
    return build_server(Settings(db, Policy(profile, k), AuditLog(tmp_path / "audit.jsonl")))


def _raw(server, tool: str, arguments: dict[str, object]):
    """Drive the real handler path with a synthetic request context."""

    class _Ctx:
        request_id = "test-request"

    async def run():
        params = type("P", (), {"name": tool, "arguments": arguments, "meta": None})()
        return await server._handle_call_tool(_Ctx(), params)

    return asyncio.run(run())


def _call(server, tool: str, arguments: dict[str, object]) -> dict[str, object]:
    result = _raw(server, tool, arguments)
    assert result.is_error is False, result.content
    assert result.structured_content is not None
    return result.structured_content


# -- authorization ----------------------------------------------------------


def test_restricted_profile_is_default(db: Path) -> None:
    settings = settings_from_cli(db)
    assert settings.policy.profile == RESTRICTED
    assert settings.policy.min_cohort == DEFAULT_MIN_COHORT


def test_evaluator_profile_requires_startup_configuration() -> None:
    assert settings_from_cli("db", profile="evaluator").policy.profile == "evaluator"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"profile": "admin"},
        {"profile": ""},
        {"min_cohort": 1},
        {"min_cohort": 0},
        {"min_cohort": 10_000},
        {"min_cohort": True},
        {"min_cohort": "10"},
    ],
)
def test_malformed_configuration_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(SystemExit):
        settings_from_cli("db", **kwargs)


def _through_wire(server, tool: str, arguments: dict[str, object]):
    """Run the wire guard exactly as the transport does (the handler bypasses middleware)."""

    class _Ctx:
        method = "tools/call"
        request_id = "test-request"
        params = {"name": tool, "arguments": arguments}

    async def call_next(_ctx):
        raise AssertionError("guard should have refused before dispatch")

    return asyncio.run(server.middleware[-1](_Ctx(), call_next))


def test_model_arguments_cannot_change_profile(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db)
    for arguments in ({"profile": "evaluator"}, {"min_cohort": 1}, {"policy": "evaluator"}):
        result = _through_wire(server, "count_cohort", arguments)
        assert result.is_error is True
        assert result.structured_content is None
        assert "unknown_argument" in result.content[0].text


def test_unknown_tool_fails_closed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db)
    with pytest.raises(PolicyError):
        server.policy.check_arguments("run_sql", {"query": "SELECT 1"})


def test_unexpected_registered_tool_is_denied(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db)

    def rogue() -> int:
        return 1

    server.tool(name="export_patients")(rogue)
    result = _through_wire(server, "export_patients", {})
    assert result.is_error is True
    assert "unknown_tool" in result.content[0].text


def test_live_registry_is_not_the_authority(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db)
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert "count_cohort" in names
    with pytest.raises(PolicyError):
        server.policy.check_arguments("export_patients", {})


# -- disclosure boundaries --------------------------------------------------


def test_zero_count_is_reported_not_suppressed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=10)
    envelope = _call(server, "count_cohort", {"disease_group": "HP", "site_id": "s01"})
    assert envelope["status"] == "ok"
    assert envelope["data"]["patient_count"] == 0


@pytest.mark.parametrize("size", [1, 9])
def test_positive_cohorts_below_k_are_suppressed(db: Path, tmp_path: Path, size: int) -> None:
    server = _server(tmp_path, db, k=10)
    # Disease groups in the fixture are 3 IPF, 1 SSc-ILD, 1 HP: all below k=10.
    for disease_group in ("IPF", "SSc-ILD", "HP"):
        envelope = _call(server, "count_cohort", {"disease_group": disease_group})
        assert envelope["status"] == "suppressed"
        assert envelope["reason"] == "insufficient_cohort"
        assert envelope["data"] is None


@pytest.mark.parametrize(("k", "released"), [(4, True), (5, True), (6, False)])
def test_cohort_at_k_minus_one_k_and_k_plus_one(
    db: Path, tmp_path: Path, k: int, released: bool
) -> None:
    """A five-patient cohort against k = 4, 5 and 6: k+1, k, and k-1."""
    envelope = _call(_server(tmp_path, db, k=k), "count_cohort", {})
    if released:
        assert envelope["status"] == "ok"
        assert envelope["data"]["patient_count"] == 5
    else:
        assert envelope["status"] == "suppressed"
        assert envelope["data"] is None


def test_large_cohort_with_few_contributors_is_suppressed(db: Path, tmp_path: Path) -> None:
    # Baseline DLCO has five visits but only four contributing patients (v09 has no row).
    args = {"measure": "dlco_percent_predicted", "visit_type": "baseline"}
    strict = _server(tmp_path, db, k=5)
    result = _call(strict, "summarize_measure", args)
    assert result["status"] == "suppressed"
    assert result["reason"] == "small_cell"

    # A cohort whose every cell reaches k is released.
    permitted = _server(tmp_path, db, k=2)
    allowed = _call(permitted, "summarize_measure", {"measure": "fvc", "visit_type": "baseline"})
    assert allowed["status"] == "ok"
    assert allowed["data"]["patients_with_measurement"] == 5


def test_small_missing_subgroup_is_suppressed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=4)
    # five visits, four contributors -> one missing measurement, below k
    args = {"measure": "dlco_percent_predicted", "visit_type": "baseline"}
    result = _call(server, "summarize_measure", args)
    assert result["status"] == "suppressed"
    assert result["data"] is None


def test_small_followup_subgroup_is_suppressed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=4)
    result = _call(server, "followup_completeness", {"disease_group": "HP"})
    # one baseline patient, one observed, zero observed at 12 months: all below k
    assert result["status"] == "suppressed"
    assert result["reason"] == "small_cell"


def test_nested_quality_breakdown_is_suppressed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=4)
    # patients=5 is fine, but 12_month patients_without_visit=3 is below k
    result = _call(server, "data_quality_summary", {})
    assert result["status"] == "suppressed"
    assert result["data"] is None


def test_nested_quality_breakdown_is_released_above_k(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=2)
    result = _call(server, "data_quality_summary", {})
    assert result["status"] == "ok"
    assert result["data"]["patients_with_measure"] == {
        "dlco_percent_predicted": 5,
        "fvc": 5,
        "fvc_percent_predicted": 5,
    }


def test_quality_patient_complement_is_checked_as_a_cell(db: Path, tmp_path: Path) -> None:
    """A permitted measure count whose complement is below k suppresses the whole response.

    The boundary case: 20 patients, 19 of whom have an FVC row, against k=10. Every directly
    released cell passes, but `patients - patients_with_measure["fvc"]` is 1.
    """
    with open_database(db) as connection:
        payload = research.data_quality_summary(connection)
    payload = dict(payload)
    payload["patients"] = 20
    payload["patients_with_measure"] = {
        "fvc": 19,
        "fvc_percent_predicted": 20,
        "dlco_percent_predicted": 20,
    }
    policy = Policy(RESTRICTED, 10)
    assert all(not policy._small(cell) for cell in (20, 19, 20, 20))
    assert policy._small(20 - 19)

    envelope = policy.release("data_quality_summary", payload)
    assert envelope["status"] == "suppressed"
    assert envelope["reason"] == "small_cell"
    assert envelope["data"] is None


def test_quality_complement_on_the_shipped_shape_is_suppressed(db: Path, tmp_path: Path) -> None:
    """The shipped dataset's own numbers: 500 patients, 495 with FVC, so the complement is 5."""
    with open_database(db) as connection:
        payload = dict(research.data_quality_summary(connection))
    payload["patients"] = 500
    payload["patients_with_measure"] = {
        "fvc": 495,
        "fvc_percent_predicted": 489,
        "dlco_percent_predicted": 495,
    }
    envelope = Policy(RESTRICTED, 10).release("data_quality_summary", payload)
    assert envelope["status"] == "suppressed"
    assert envelope["data"] is None
    # A smaller operator-chosen k releases the same payload: no special case for this tool.
    assert Policy(RESTRICTED, 2).release("data_quality_summary", payload)["status"] == "ok"


def test_complementary_cells_are_checked_together(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=4)
    # cohort 5 with eligible 3 and without 2: the complement reveals a 2-patient cell.
    result = _call(server, "summarize_measure", {"measure": "fvc", "visit_type": "6_month"})
    assert result["status"] == "suppressed"
    assert result["reason"] == "small_cell"


def test_extrema_are_not_released_in_restricted_profile(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=2)
    result = _call(server, "summarize_measure", {"measure": "fvc", "visit_type": "baseline"})
    data = result["data"]
    assert data["minimum"] is None
    assert data["maximum"] is None
    assert data["mean"] == pytest.approx(2.48)
    assert data["median"] == pytest.approx(2.5)


def test_evaluator_releases_extrema_and_small_cohorts(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, profile="evaluator", k=10)
    small = _call(server, "count_cohort", {"disease_group": "HP"})
    assert small["status"] == "ok"
    assert small["data"]["patient_count"] == 1
    summary = _call(server, "summarize_measure", {"measure": "fvc", "visit_type": "baseline"})
    assert summary["data"]["minimum"] == pytest.approx(1.9)
    assert summary["data"]["maximum"] == pytest.approx(3.1)


def test_arbitrary_age_intervals_are_restricted_but_bands_allowed(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=2)
    assert server.policy.check_arguments("count_cohort", {"age_band": "40-59"}) is None
    for arguments in ({"age_min": 40}, {"age_max": 59}, {"age_min": 40, "age_max": 59}):
        with pytest.raises(PolicyError):
            server.policy.check_arguments("count_cohort", arguments)
    allowed = _call(server, "count_cohort", {"age_band": "60-74"})
    assert allowed["status"] == "ok"


def test_age_band_and_bounds_cannot_be_combined(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db)
    with pytest.raises(PolicyError):
        server.policy.check_arguments("count_cohort", {"age_band": "40-59", "age_min": 40})


def test_suppressed_result_carries_no_values(db: Path, tmp_path: Path) -> None:
    server = _server(tmp_path, db, k=10)
    envelope = _call(server, "summarize_measure", {"measure": "fvc", "visit_type": "baseline"})
    serialized = json.dumps(envelope)
    assert envelope["data"] is None
    for value in ("2.48", "1.9", "3.18", "mean", "median"):
        assert value not in serialized


def test_policy_never_reads_the_live_registry(tmp_path: Path, db: Path) -> None:
    server = _server(tmp_path, db)
    server.tool(name="another_rogue")(lambda: 1)
    with pytest.raises(PolicyError):
        server.policy.check_arguments("another_rogue", {})


# -- audit ------------------------------------------------------------------


def test_every_decision_writes_a_valid_jsonl_event(db: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    server = build_server(Settings(db, Policy(RESTRICTED, 4), AuditLog(audit)))
    _call(server, "count_cohort", {"disease_group": "HP", "site_id": "s01"})
    _call(server, "count_cohort", {"disease_group": "HP"})
    _through_wire(server, "count_cohort", {"age_min": 40})
    _through_wire(server, "run_sql", {})

    events = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [event["decision"] for event in events] == [
        "allowed",
        "suppressed",
        "denied",
        "denied",
    ]
    assert {event["reason"] for event in events} >= {
        "ok",
        "insufficient_cohort",
        "arbitrary_age_interval",
        "unknown_tool",
    }
    for event in events:
        assert set(event) == {
            "timestamp",
            "request_id",
            "tool",
            "profile",
            "policy_version",
            "decision",
            "reason",
            "duration_ms",
        }
        assert event["profile"] == RESTRICTED
        assert event["policy_version"] == POLICY_VERSION
        assert isinstance(event["duration_ms"], float)


def test_audit_events_contain_no_sensitive_values(db: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    server = build_server(Settings(db, Policy(RESTRICTED, 2), AuditLog(audit)))
    _call(server, "summarize_measure", {"measure": "fvc", "visit_type": "baseline"})
    # Timestamps and durations are incidental digits, so check the semantic fields only.
    fields = {
        key: value
        for event in (json.loads(line) for line in audit.read_text().splitlines())
        for key, value in event.items()
        if key not in ("timestamp", "duration_ms", "request_id")
    }
    text = json.dumps(fields)
    for forbidden in ("p01", "v01", "o01", "2.48", "1.9", "3.18", str(tmp_path), "SELECT"):
        assert forbidden not in text


def test_audit_metadata_is_bounded_for_attacker_controlled_text(tmp_path: Path) -> None:
    """A hostile tool name or request id cannot grow the audit record without limit."""
    from clinical_data_mcp.audit import MAX_FIELD_CHARS

    log = AuditLog(tmp_path / "audit.jsonl")
    log.write(
        new_event(
            request_id="R" * 5000,
            tool="T" * 3000,
            profile=RESTRICTED,
            policy_version=POLICY_VERSION,
            decision="denied",
            reason="unknown_tool",
            duration_ms=1.0,
        )
    )
    log.write(
        new_event(
            request_id="id\nwith\r\nbreaks",
            tool="tool with spaces",
            profile=RESTRICTED,
            policy_version=POLICY_VERSION,
            decision="denied",
            reason="malformed_request",
            duration_ms=1.0,
        )
    )
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first, second = (json.loads(line) for line in lines)
    assert first["tool"] == "T" * MAX_FIELD_CHARS
    assert first["request_id"] == "R" * MAX_FIELD_CHARS
    assert len(lines[0]) < 400
    # Control characters are stripped, so one event stays one line and remains greppable.
    assert second["request_id"] == "idwithbreaks"
    assert second["tool"] == "tool with spaces"


def test_audit_bounds_survive_the_server_path(db: Path, tmp_path: Path) -> None:
    """The server's own refusal path cannot emit an unbounded audit tool name."""
    from clinical_data_mcp.audit import MAX_FIELD_CHARS

    audit = tmp_path / "audit.jsonl"
    server = build_server(Settings(db, Policy(RESTRICTED, 2), AuditLog(audit)))
    _through_wire(server, "Z" * 3000, {})
    event = json.loads(audit.read_text(encoding="utf-8").splitlines()[-1])
    assert event["tool"] == "Z" * MAX_FIELD_CHARS
    assert event["reason"] == "unknown_tool"


def test_audit_directory_is_created_at_startup(tmp_path: Path) -> None:
    settings = settings_from_cli("db.sqlite3", audit_path=tmp_path / "logs" / "audit.jsonl")
    assert settings.audit.path.parent.is_dir()


def test_required_audit_failure_prevents_release(db: Path, tmp_path: Path) -> None:
    class BrokenLog(AuditLog):
        def write(self, event) -> None:
            raise AuditError("disk full")

    server = build_server(Settings(db, Policy(RESTRICTED, 2), BrokenLog(tmp_path / "x")))
    result = _raw(server, "count_cohort", {})
    assert result.is_error is True
    assert result.structured_content is None
    assert "audit_unavailable" in result.content[0].text


def test_audit_records_are_appended_not_truncated(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    for index in range(3):
        log.write(
            new_event(
                request_id=str(index),
                tool="count_cohort",
                profile=RESTRICTED,
                policy_version=POLICY_VERSION,
                decision="allowed",
                reason="ok",
                duration_ms=1.0,
            )
        )
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    assert [json.loads(line)["request_id"] for line in lines] == ["0", "1", "2"]


def test_audit_write_failure_surfaces_as_audit_error(tmp_path: Path) -> None:
    # The log path is an existing directory, so appending to it must fail.
    blocked = tmp_path / "audit.jsonl"
    blocked.mkdir()
    log = AuditLog(blocked)
    with pytest.raises(AuditError):
        log.write(
            new_event(
                request_id="x",
                tool="count_cohort",
                profile=RESTRICTED,
                policy_version=POLICY_VERSION,
                decision="allowed",
                reason="ok",
                duration_ms=1.0,
            )
        )


# -- structural error sanitization -----------------------------------------


def _wire(server, tool: str, arguments: dict[str, object]):
    """Run the guard as the transport does, with a next-handler we control."""

    class _Ctx:
        method = "tools/call"
        request_id = "wire-test"
        params = {"name": tool, "arguments": arguments}

    return _Ctx()


def test_guard_replaces_any_unmarked_error_result(db: Path, tmp_path: Path) -> None:
    """The guard must not rely on SDK message wording: any unmarked result is replaced."""

    class FakeNext:
        def __init__(self, result):
            self.result = result

        async def __call__(self, ctx):
            return self.result

    async def call(result):
        server = _server(tmp_path, db)
        return await server._wire_guard(_wire(server, "count_cohort", {}), FakeNext(result))

    # A plausible SDK-shaped failure whose text embeds a caller value.
    leaked = {
        "content": [{"type": "text", "text": "Error executing tool x: input_value='SECRET-42'"}],
        "isError": True,
    }
    out = asyncio.run(call(leaked))
    assert out["isError"] is True
    assert "SECRET-42" not in json.dumps(out)
    assert out["_meta"]["cdm"]["reason"] == "internal_error"

    # An unmarked success is also not trusted through untouched.
    out = asyncio.run(call({"content": [], "isError": False, "structuredContent": {"x": 1}}))
    assert out["isError"] is True
    assert out["_meta"]["cdm"]["reason"] == "internal_error"


def test_guard_passes_through_results_the_server_marked(db: Path, tmp_path: Path) -> None:
    from clinical_data_mcp.server import _release

    envelope = {
        "status": "ok",
        "reason": None,
        "profile": "restricted",
        "policy_version": "m3.1",
        "data": {"patient_count": 5, "filters": {}},
    }
    wire = _release(envelope).model_dump(by_alias=True, mode="json", exclude_none=True)

    async def call():
        server = _server(tmp_path, db)

        class Next:
            async def __call__(self, ctx):
                return wire

        return await server._wire_guard(_wire(server, "count_cohort", {}), Next())

    assert asyncio.run(call()) == wire
