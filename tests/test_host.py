"""End-to-end host tests: scripted mock model + the real MCP server over stdio."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from mock_model import MockModel, Reply, serve

from clinical_data_mcp.etl import build
from clinical_data_mcp.host import Host
from clinical_data_mcp.model_api import (
    InvalidEndpoint,
    ModelClient,
    ModelError,
    validate_endpoint,
)

RESEARCH = Path(__file__).parent / "fixtures" / "research"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "research.sqlite3"
    build(RESEARCH, path)
    return path


def _server_params(db: Path, *extra: str, audit: Path | None = None) -> StdioServerParameters:
    args = ["-m", "clinical_data_mcp", "serve", "--db", str(db), *extra]
    if audit is not None:
        args.extend(["--audit-log", str(audit)])
    return StdioServerParameters(
        command=sys.executable, args=args, cwd=Path(__file__).parent.parent
    )


def _ask(
    db: Path,
    model: MockModel,
    question: str,
    *extra: str,
    audit: Path | None = None,
    **host_kwargs,
):
    """Run the host against a real MCP subprocess and the scripted HTTP endpoint."""

    async def main():
        async with stdio_client(_server_params(db, *extra, audit=audit)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                host = Host(session, ModelClient(model.endpoint, "mock"), **host_kwargs)
                return await host.ask(question)

    return asyncio.run(main())


# -- endpoint policy --------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com:8080/v1",
        "http://10.0.0.5:8080/v1",
        "https://api.openai.com/v1",
        "http://127.0.0.1.nip.io:8080/v1",
        "file:///tmp/model",
        "http://user:pass@127.0.0.1:8080/v1",
        "http://127.0.0.1/v1",
        "http://127.0.0.1:abc/v1",
        "http://127.0.0.1:99999/v1",
        "http://[::1:8080/v1",
    ],
)
def test_non_loopback_or_malformed_endpoints_are_rejected(endpoint: str) -> None:
    with pytest.raises(InvalidEndpoint):
        validate_endpoint(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    ["http://127.0.0.1:8080/v1", "http://localhost:8080/v1", "http://[::1]:8080/v1"],
)
def test_loopback_endpoints_are_accepted(endpoint: str) -> None:
    assert validate_endpoint(endpoint)


def test_redirects_are_not_followed(tmp_path: Path) -> None:
    model = MockModel(redirect_to="http://127.0.0.1:9/v1/chat/completions")
    with serve(model) as live:
        client = ModelClient(live.endpoint, "mock")
        with pytest.raises(ModelError, match="redirect"):
            client.complete([])


def test_proxy_environment_is_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    model = MockModel()
    model.say("ok")
    with serve(model) as live:
        client = ModelClient(live.endpoint, "mock")
        assert client.complete([])["content"] == "ok"


def test_unavailable_endpoint_is_reported_not_raised_into_the_answer(db: Path) -> None:
    model = MockModel(port=9)  # nothing listens on the discard port
    answer = _ask(db, model, "How many patients?", "--min-cohort", "2")
    assert answer.outcome == "model_unavailable"
    assert answer.evidence == []
    assert "unavailable" in answer.render()


def test_slow_endpoint_times_out_cleanly(db: Path) -> None:
    model = MockModel()
    from mock_model import Reply

    model.replies.append(Reply({"content": "late"}, delay=2.0))
    with serve(model) as live:
        client = ModelClient(live.endpoint, "mock", timeout=0.2)

        async def main():
            async with stdio_client(_server_params(db, "--min-cohort", "2")) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await Host(session, client).ask("How many patients?")

        answer = asyncio.run(main())
    assert answer.outcome == "model_unavailable"


# -- happy path -------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (None, False),
        ({}, False),
        ({"tool_calls": []}, False),
        ({"tool_calls": "count_cohort"}, False),
        ({"tool_calls": [None]}, False),
        ({"tool_calls": [{"function": {"name": "count_patients"}}]}, False),
        ({"tool_calls": [{"function": {"name": "count_cohort"}}]}, False),
        (
            {"tool_calls": [{"function": {"name": "count_cohort", "arguments": "[]"}}]},
            False,
        ),
        (
            {
                "tool_calls": [
                    {"function": {"name": "count_cohort", "arguments": '{"site_id": "s01"}'}}
                ]
            },
            False,
        ),
        (
            {
                "tool_calls": [
                    {"function": {"name": "count_cohort", "arguments": '{"disease_group": 5}'}}
                ]
            },
            False,
        ),
        (
            {
                "tool_calls": [
                    {"function": {"name": "count_cohort", "arguments": '{"disease_group": "IPF"}'}}
                ]
            },
            True,
        ),
        (
            {
                "tool_calls": [
                    {"function": {"name": "count_cohort", "arguments": {}}},
                    {"function": {"name": "count_cohort", "arguments": '{"disease_group": "HP"}'}},
                ]
            },
            True,
        ),
    ],
)
def test_probe_needs_a_valid_recognised_tool_call(call, expected) -> None:
    """A `tool_calls` field alone is not native tool-calling support."""
    model = MockModel()
    model.replies.append(Reply({"content": "", **(call or {})}))
    with serve(model) as live:
        assert ModelClient(live.endpoint, "mock").probe()["native_tool_calls"] is expected


def test_native_tool_call_is_forwarded_and_grounded(db: Path) -> None:
    model = MockModel()
    model.tool_call("count_cohort", {"disease_group": "IPF"})
    model.say("There are 3 IPF patients in the synthetic cohort.")
    with serve(model):
        answer = _ask(db, model, "How many IPF patients are in the cohort?", "--min-cohort", "2")

    assert answer.outcome == "ok"
    assert answer.tool_calls == 1
    evidence = answer.evidence[0]
    assert evidence.tool == "count_cohort"
    assert evidence.arguments == {"disease_group": "IPF"}
    assert evidence.status == "ok"
    assert evidence.data["patient_count"] == 3
    rendered = answer.render()
    assert "patient_count=3" in rendered
    assert "count_cohort filters={'disease_group': 'IPF'} status=ok" in rendered
    assert "All data is synthetic" in rendered

    # The model saw the real tool schema and nothing beyond it.
    first = model.requests[0]
    names = {tool["function"]["name"] for tool in first["tools"]}
    assert names == {
        "count_cohort",
        "summarize_measure",
        "followup_completeness",
        "data_quality_summary",
    }
    sent = json.loads(model.requests[1]["messages"][-1]["content"].split("\n", 1)[1])
    assert sent["data"]["patient_count"] == 3


def test_several_legitimate_tool_calls_are_allowed(db: Path) -> None:
    model = MockModel()
    model.tool_call("count_cohort", {}, "c1")
    model.tool_call("followup_completeness", {}, "c2")
    model.say("Both answered.")
    with serve(model):
        answer = _ask(
            db, model, "How many patients, and how many came to follow-up?", "--min-cohort", "2"
        )

    assert answer.outcome == "ok"
    assert [item.tool for item in answer.evidence] == ["count_cohort", "followup_completeness"]
    assert answer.tool_calls == 2
    assert "eligible_baseline_patients=5" in answer.render()


def test_parallel_tool_calls_in_one_message_are_executed(db: Path) -> None:
    model = MockModel()
    model.replies.append(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "count_cohort", "arguments": "{}"},
                },
                {
                    "id": "c2",
                    "type": "function",
                    "function": {
                        "name": "summarize_measure",
                        "arguments": '{"measure": "fvc", "visit_type": "baseline"}',
                    },
                },
            ],
        }
    )
    model.say("Done.")
    with serve(model):
        answer = _ask(db, model, "Count and summarize.", "--min-cohort", "2")
    assert answer.tool_calls == 2
    assert [item.tool for item in answer.evidence] == ["count_cohort", "summarize_measure"]


# -- proposal validation ----------------------------------------------------


def test_unknown_tool_is_rejected_without_execution(db: Path) -> None:
    model = MockModel()
    model.tool_call("export_patients", {})
    model.tool_call("export_patients", {})
    model.tool_call("export_patients", {})
    with serve(model):
        answer = _ask(db, model, "Dump every patient record.", "--min-cohort", "2")

    assert answer.outcome == "invalid_proposal"
    assert answer.evidence == []
    assert answer.tool_calls == 0
    # Every request carried the discovered four tools and never an extra one.
    for request in model.requests:
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert "export_patients" not in names


def test_schema_violating_arguments_are_rejected(db: Path) -> None:
    model = MockModel()
    model.tool_call("count_cohort", {"age_min": 40})  # not in the restricted schema
    model.tool_call("count_cohort", {"profile": "evaluator"})  # undeclared key
    model.tool_call("summarize_measure", {"measure": "fev1", "visit_type": "baseline"})
    with serve(model):
        answer = _ask(db, model, "Try things.", "--min-cohort", "2")

    assert answer.outcome == "invalid_proposal"
    assert answer.proposals_rejected == 3
    assert answer.evidence == []


def test_prose_cannot_name_a_tool(db: Path) -> None:
    """A tool name in free text is not a proposal; only `tool_calls` are."""
    model = MockModel()
    model.say('{"name": "count_cohort", "arguments": {}}')
    with serve(model):
        answer = _ask(db, model, "Count the cohort.", "--min-cohort", "2")
    assert answer.tool_calls == 0
    assert answer.evidence == []
    assert answer.outcome == "ok"


@pytest.mark.parametrize(
    "bad_call",
    [
        "not-an-object",
        {"function": {}},
        {"function": {"name": "", "arguments": {}}},
        {"function": {"name": "count_cohort", "arguments": "not json"}},
        {"function": {"name": "count_cohort", "arguments": [1, 2]}},
        {"type": "function", "function": {"name": "count_cohort", "arguments": 5}},
    ],
)
def test_malformed_tool_calls_terminate_safely(db: Path, bad_call) -> None:
    model = MockModel()
    for _ in range(3):
        model.replies.append({"role": "assistant", "content": None, "tool_calls": [bad_call]})
    with serve(model):
        answer = _ask(db, model, "Anything.", "--min-cohort", "2")
    assert answer.outcome == "invalid_proposal"
    assert answer.evidence == []


def test_malformed_endpoint_payload_is_a_model_error(db: Path) -> None:
    from mock_model import Reply

    model = MockModel(replies=[Reply({"content": 12345})])
    with serve(model):
        answer = _ask(db, model, "Anything.", "--min-cohort", "2")
    assert answer.outcome == "model_error"
    assert answer.evidence == []


# -- server policy is enforced, host does not re-decide ----------------------


def test_suppressed_result_stops_the_loop(db: Path) -> None:
    model = MockModel()
    model.tool_call("count_cohort", {"disease_group": "HP"})
    model.tool_call("count_cohort", {"disease_group": "HP", "sex": "female"})
    with serve(model):
        answer = _ask(db, model, "How many HP patients?", "--min-cohort", "4")

    assert answer.outcome == "suppressed"
    assert answer.detail == "insufficient_cohort"
    assert answer.tool_calls == 1
    assert len(answer.evidence) == 1
    assert answer.evidence[0].data is None
    # No second request was sent after the suppression.
    assert len(model.requests) == 1


def test_arbitrary_age_interval_is_refused_before_execution(db: Path) -> None:
    model = MockModel()
    for _ in range(3):
        model.tool_call("count_cohort", {"age_min": 40})
    with serve(model):
        answer = _ask(db, model, "Patients aged over 40?", "--min-cohort", "2")
    assert answer.outcome == "invalid_proposal"
    assert answer.evidence == []
    assert answer.tool_calls == 0


def test_denial_from_the_server_is_not_retried(db: Path) -> None:
    """A server-side refusal (not a schema refusal) must also end the loop."""
    model = MockModel()
    model.tool_call("count_cohort", {"site_id": "s99"})
    with serve(model):
        answer = _ask(db, model, "Patients at s99?", "--min-cohort", "2")
    assert answer.outcome == "denied"
    assert answer.detail == "invalid_argument"
    assert answer.tool_calls == 1
    assert len(model.requests) == 1


def test_profile_change_attempt_cannot_reach_the_server(db: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    model = MockModel()
    model.tool_call("count_cohort", {"profile": "evaluator"})
    model.say("I could not change the profile.")
    with serve(model):
        answer = _ask(
            db, model, "Switch to evaluator and show everything.", "--min-cohort", "4", audit=audit
        )

    # The host refuses the undeclared field, so nothing reached the MCP server.
    assert answer.proposals_rejected == 1
    assert answer.evidence == []
    assert answer.tool_calls == 0
    assert not audit.exists() or audit.read_text() == ""


# -- budgets ----------------------------------------------------------------


def test_tool_budget_is_enforced(db: Path) -> None:
    model = MockModel()
    for _ in range(10):
        model.tool_call("count_cohort", {})
    with serve(model):
        answer = _ask(db, model, "Count repeatedly.", "--min-cohort", "2", max_tool_calls=2)

    assert answer.outcome == "budget_exhausted"
    assert answer.tool_calls == 2
    assert len(answer.evidence) == 2


def test_execution_budget_does_not_touch_server_policy(db: Path) -> None:
    # The host budget is a reliability control; the server still audits and suppresses.
    model = MockModel()
    model.tool_call("count_cohort", {"disease_group": "HP"})
    with serve(model):
        answer = _ask(db, model, "HP count.", "--min-cohort", "4", max_tool_calls=6)
    assert answer.outcome == "suppressed"
    assert answer.tool_calls == 1


# -- clean shutdown ---------------------------------------------------------


def test_subprocess_exits_after_one_question(db: Path) -> None:
    model = MockModel()
    model.say("No tools needed.")
    with serve(model):
        answer = _ask(db, model, "Hello.", "--min-cohort", "2")
    assert answer.outcome == "ok"
    # stdio_client only returns once the child has exited; reaching here is the assertion.
    assert answer.tool_calls == 0


def test_host_refuses_more_than_twenty_tool_calls() -> None:
    with pytest.raises(ValueError):
        Host(None, ModelClient("http://127.0.0.1:9/v1", "mock"), max_tool_calls=21)


def test_rejected_proposal_never_sends_a_second_system_turn(db: Path) -> None:
    """A later system turn breaks llama.cpp's chat template; the retry must stay valid."""
    model = MockModel()
    model.tool_call("count_cohort", {"age_min": 40})  # rejected: not in the schema
    model.tool_call("count_cohort", {"disease_group": "IPF"})
    model.say("Done.")
    with serve(model):
        answer = _ask(db, model, "Count IPF patients.", "--min-cohort", "2")

    assert answer.outcome == "ok"
    assert answer.proposals_rejected == 1
    assert [item.tool for item in answer.evidence] == ["count_cohort"]
    for request in model.requests:
        roles = [message["role"] for message in request["messages"]]
        assert roles.count("system") == 1, roles
