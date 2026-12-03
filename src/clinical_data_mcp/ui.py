"""Loopback-only Streamlit UI over the bounded host and the real MCP server.

The UI is a thin presentation layer. It owns no query, no policy and no database handle: a
question goes to :func:`clinical_data_mcp.ask.ask_mcp`, which starts the MCP server as a stdio
subprocess and runs the same six-call host the CLI uses. There is no second loop, no SQL, no
path input, no profile switch and no evaluator access.

Presentation is deterministic by default: answers are rendered from the authorized MCP
envelopes only, with the question that produced them. Model prose is available behind an
explicit toggle and labelled as unverified. Deterministic rendering cannot fix a wrong tool
choice or a wrong filter; it only keeps the prose from inventing numbers.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import streamlit as st

from clinical_data_mcp import __version__
from clinical_data_mcp.ask import DEFAULT_ENDPOINT, DEFAULT_MODEL, ask_mcp
from clinical_data_mcp.host import Answer
from clinical_data_mcp.model_api import (
    InvalidEndpoint,
    ModelClient,
    ModelError,
    ModelUnavailable,
    validate_endpoint,
)
from clinical_data_mcp.render import SYNTHETIC_NOTICE
from clinical_data_mcp.views import explanation, request_rows, status, summary

EXAMPLES = (
    "How many IPF patients are in the cohort?",
    "What is the mean FVC percent predicted for IPF patients at 6 months?",
    "What is the follow-up completeness at 6 and 12 months?",
    "How complete is the dataset overall?",
    "How many other ILD patients were enrolled at site s02?",
)

TOOLS = ("count_cohort", "summarize_measure", "followup_completeness", "data_quality_summary")

METHODOLOGY = (
    "Tool calls are schema-validated before execution; the MCP server decides every release.",
    "Disclosure control is a static allow-list plus k-cell suppression on the exact numbers.",
    "Missing visits are counted separately from missing measurements.",
    "No authenticated identity; the audit log is local JSONL and not tamper-proof.",
    "Synthetic data only: no clinical validation, no medical advice, no production claim.",
)


def _env(name: str, default: str) -> str:
    return os.environ.get(f"CDM_{name}") or default


def launch(
    *,
    db: Path,
    endpoint: str,
    model: str,
    min_cohort: int,
    audit_log: Path,
    port: int,
) -> int:
    """Configure the UI from trusted CLI flags and serve it on 127.0.0.1 only."""
    os.environ.update(
        CDM_DB=str(db),
        CDM_ENDPOINT=endpoint,
        CDM_MODEL=model,
        CDM_MIN_COHORT=str(min_cohort),
        CDM_AUDIT_LOG=str(audit_log),
        # Usage telemetry is off; the flags below pin the bind address too.
        STREAMLIT_BROWSER_GATHER_USAGE_STATS="false",
    )
    from streamlit.web import bootstrap

    flags = {
        "server.address": "127.0.0.1",
        "server.port": int(port),
        "server.headless": True,
        "browser.gatherUsageStats": False,
        # Pinned here as well as in .streamlit/config.toml: that file is only discovered from
        # the working directory, so a launch from elsewhere would otherwise show error internals.
        "client.showErrorDetails": "none",
    }
    # bootstrap.run installs the config watcher but does not apply the flags itself; without
    # this call the port and bind address would be silently ignored.
    bootstrap.load_config_options(flags)
    bootstrap.run(str(Path(__file__).resolve()), is_hello=False, args=[], flag_options=flags)
    return 0


@st.cache_data(ttl=30, show_spinner=False)
def _model_status(endpoint: str, model: str) -> tuple[str, str]:
    """Reachable / unusable / unavailable, plus a short operator-facing detail."""
    try:
        report = ModelClient(validate_endpoint(endpoint), model).probe()
    except InvalidEndpoint as exc:
        return "invalid", str(exc)
    except ModelUnavailable:
        return "unavailable", "no local endpoint at this loopback address"
    except ModelError as exc:
        return "unusable", str(exc)[:120]
    calls = "native tool calls" if report["native_tool_calls"] else "no native tool calls"
    return "available", f"{model} via loopback, {calls}"


def _ask(question: str) -> tuple[Answer, float]:
    started = time.perf_counter()
    answer = asyncio.run(
        ask_mcp(
            question,
            db=Path(_env("DB", "data/build/clinical.sqlite3")),
            endpoint=_env("ENDPOINT", DEFAULT_ENDPOINT),
            model=_env("MODEL", DEFAULT_MODEL),
            min_cohort=int(_env("MIN_COHORT", "10")),
            audit_log=Path(_env("AUDIT_LOG", "data/build/audit.jsonl")),
        )
    )
    return answer, time.perf_counter() - started


def _use_example(text: str) -> None:
    """Fill the question box from an example; the click never submits a question."""
    st.session_state["question"] = text


def _sidebar(min_cohort: int) -> None:
    endpoint = _env("ENDPOINT", DEFAULT_ENDPOINT)
    model = _env("MODEL", DEFAULT_MODEL)

    st.subheader("ClinicalDataMCP")
    st.caption(f"v{__version__} · local-first MCP demonstrator · loopback only")

    st.subheader("Local model")
    state, detail = _model_status(endpoint, model)
    if state == "available":
        st.success(f"Available — {detail}", icon=":material/check_circle:")
    else:
        st.error(f"{state.capitalize()} — {detail}", icon=":material/error:")
    st.caption("No cloud fallback, no telemetry, no automatic model download.")

    st.subheader("Access policy")
    st.caption(
        f"Restricted profile · k = {min_cohort}\n\n"
        "The model proposes tool calls; the MCP server decides every release. No profile "
        "switch, threshold override or database path is reachable from this page."
    )

    st.subheader("Read-only tool surface")
    st.caption(", ".join(TOOLS))

    st.subheader("Demonstration dataset")
    st.caption(
        "Synthetic only. Seeded generator (seed 20240601): 500 invented patients, 3 fictional "
        "sites, disease groups IPF, SSc-ILD, HP and other ILD. Distributions are plausible by "
        "construction, not epidemiological, and say nothing about real patients."
    )

    st.subheader("Methodology and limitations")
    st.caption("\n\n".join(f"- {line}" for line in METHODOLOGY))


def _result_header(answer: Answer, latency: float) -> None:
    _, title, color = status(answer.outcome)
    with st.container(border=True):
        st.badge(title, color=color)
        st.caption(explanation(answer))
        calls = "call" if answer.tool_calls == 1 else "calls"
        rejected = (
            f" · {answer.proposals_rejected} rejected proposal(s)"
            if answer.proposals_rejected
            else ""
        )
        st.caption(f"Latency {latency:.1f} s · {answer.tool_calls} tool {calls}{rejected}")


def _metrics(item) -> None:
    view = summary(item)
    if view is None:
        return
    st.caption(f"`{item.tool}`")
    st.caption(view["context"])
    if view["metrics"]:
        with st.container(horizontal=True):
            for label, value in view["metrics"]:
                st.metric(label, value, border=True)
    if view["table"] and view["progress"]:
        st.dataframe(
            view["table"],
            hide_index=True,
            column_config={
                "Completeness %": st.column_config.ProgressColumn(
                    "Completeness %", min_value=0, max_value=100, format="%.1f%%"
                )
            },
            alt=view["alt"],
        )
    elif view["table"]:
        st.table(view["table"], alt=view["alt"])
    for note in view["notes"]:
        st.caption(note)


def _evidence(answer: Answer) -> None:
    with st.expander("Evidence and method", icon=":material/fact_check:", key="evidence"):
        if not answer.evidence:
            st.caption(
                "No tool call was made, so no authorized evidence exists. This is not a "
                "zero result."
            )
        for index, item in enumerate(answer.evidence, start=1):
            st.caption(f"{index}. `{item.tool}` · status `{item.status}`")
            rows = request_rows(item)
            if rows:
                st.table(rows, alt=f"Requested fields for tool call {index}.")
            if item.status != "ok":
                st.caption("No values were released for this call.")
        if answer.evidence:
            raw = st.toggle("Show raw authorized envelopes", key="show_raw")
        for item in answer.evidence:
            if raw and item.status == "ok" and item.data is not None:
                st.json({"tool": item.tool, "status": item.status, "data": item.data})


def _prose(answer: Answer) -> None:
    st.divider()
    show_prose = st.toggle(
        "Show experimental model-generated summary (unverified)", value=False, key="show_prose"
    )
    if show_prose:
        st.info(
            "Experimental model prose. It is not checked against the evidence above and may be "
            "wrong or contain injected text. The deterministic answer is authoritative.",
            icon=":material/warning:",
        )
        # Untrusted model output: plain text, so it cannot create links, images or markup.
        st.text(answer.prose or "The model produced no summary for this outcome.")


def _result(answer: Answer, latency: float) -> None:
    """Attributed result: the question shown is the one that produced this answer."""
    _result_header(answer, latency)
    current = str(st.session_state.get("question") or "").strip()
    if current != answer.question:
        st.caption(
            "Previous result. The question box has been edited since this ran; the result "
            "below still belongs to the question shown."
        )
    st.caption("Question that produced this result")
    # User-controlled text: rendered as plain text, never as markdown or HTML.
    st.text(answer.question)
    if answer.outcome == "ok":
        for item in answer.evidence:
            _metrics(item)
    _evidence(answer)
    _prose(answer)


def main() -> None:
    st.set_page_config(
        page_title="ClinicalDataMCP",
        page_icon=":material/science:",
        layout="wide",
        initial_sidebar_state="auto",
    )
    min_cohort = int(_env("MIN_COHORT", "10"))

    with st.sidebar:
        _sidebar(min_cohort)

    st.title("ClinicalDataMCP")
    st.caption(f"**{SYNTHETIC_NOTICE}** No real patient data.")

    st.header("Research question")
    st.caption("Example questions — a click fills the box; it does not submit.")
    with st.container(horizontal=True, wrap=True):
        for index, example in enumerate(EXAMPLES):
            st.button(example, key=f"example_{index}", on_click=_use_example, args=(example,))
    with st.form("ask", enter_to_submit=True, border=False):
        question = st.text_area(
            "Research question",
            key="question",
            height=90,
            placeholder="e.g. What is the median DLCO percent predicted for SSc-ILD at 12 months?",
        )
        submitted = st.form_submit_button(
            "Ask", type="primary", key="ask", icon=":material/search:"
        )
    st.caption("Ctrl+Enter (Cmd+Enter on macOS) submits from the question box.")

    if submitted:
        text = question.strip()
        if not text:
            st.warning("Enter a research question first.", icon=":material/edit:")
        else:
            with st.status("Running — local model and MCP server…", expanded=False) as running:
                try:
                    answer, latency = _ask(text)
                except (InvalidEndpoint, TimeoutError, OSError, ValueError) as exc:
                    running.update(label="Not completed", state="error")
                    st.error(
                        f"The question could not be completed ({type(exc).__name__}). "
                        "The previous result, if any, is unchanged.",
                        icon=":material/error:",
                    )
                else:
                    kind = status(answer.outcome)[0]
                    if kind in ("unavailable", "failed"):
                        running.update(label="Not completed", state="error")
                    else:
                        running.update(label="Finished", state="complete")
                    st.session_state["last"] = (answer, latency)

    st.header("Result")
    if st.session_state.get("last"):
        _result(*st.session_state["last"])
    else:
        st.caption("No question has been answered in this session yet.")

    st.caption(
        "Source files carry synthetic internal record identifiers. The research tools return "
        "aggregates only and never return individual patient identifiers."
    )


if __name__ == "__main__":
    main()
