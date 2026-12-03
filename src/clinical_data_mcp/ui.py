"""Loopback-only Streamlit UI over the bounded host and the real MCP server.

The UI is a thin presentation layer. It owns no query, no policy and no database handle: a
question goes to :func:`clinical_data_mcp.ask.ask_mcp`, which starts the MCP server as a stdio
subprocess and runs the same six-call host the CLI uses. There is no second loop, no SQL, no
path input, no profile switch and no evaluator access.

Presentation is deterministic by default: the answer is rendered from the authorized MCP
envelopes only. Model prose is available behind an explicit toggle and labelled as unverified.
Deterministic rendering cannot fix a wrong tool choice or a wrong filter; it only keeps the
prose from inventing numbers.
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
from clinical_data_mcp.render import SYNTHETIC_NOTICE, render_deterministic

EXAMPLES = (
    "How many IPF patients are in the cohort?",
    "What is the mean FVC percent predicted for IPF patients at 6 months?",
    "What is the follow-up completeness at 6 and 12 months?",
    "How complete is the dataset overall?",
    "How many other ILD patients were enrolled at site s02?",
)

OUTCOME_STYLE = {
    "ok": ("success", "Answered from authorized aggregates"),
    "suppressed": ("warning", "Suppressed by disclosure policy"),
    "denied": ("error", "Refused by server policy"),
    "model_unavailable": ("error", "Local model unavailable"),
    "model_error": ("error", "Local model returned an unusable response"),
    "budget_exhausted": ("error", "Stopped: tool-call budget exhausted"),
    "invalid_proposal": ("error", "Stopped: model proposals did not validate"),
}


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

    bootstrap.run(
        str(Path(__file__).resolve()),
        is_hello=False,
        args=[],
        flag_options={
            "server.address": "127.0.0.1",
            "server.port": int(port),
            "server.headless": True,
            "browser.gatherUsageStats": False,
        },
    )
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


def _show_answer(answer: Answer, latency: float) -> None:
    style, title = OUTCOME_STYLE.get(answer.outcome, ("error", "Unexpected outcome"))
    getattr(st, style)(f"**{title}** — `{answer.outcome}`")
    st.markdown(render_deterministic(answer))

    with st.expander("Evidence and tool-call summary"):
        st.caption(
            f"tool calls: {answer.tool_calls} · proposals rejected: "
            f"{answer.proposals_rejected} · execution latency: {latency:.2f} s"
        )
        for index, item in enumerate(answer.evidence, start=1):
            st.markdown(
                f"**{index}. `{item.tool}`** — status `{item.status}`"
                + (f", reason `{item.reason}`" if item.reason else "")
            )
            st.caption(f"arguments: {item.arguments or 'none'}")
            if item.data is not None:
                st.json(item.data, expanded=index == 1)

    st.caption(f"Execution latency: {latency:.2f} s (local model plus MCP server)")

    st.divider()
    show_prose = st.toggle(
        "Show experimental model-generated summary (unverified)", value=False, key="show_prose"
    )
    if show_prose:
        st.info(
            "Experimental model prose. It is not checked against the evidence above and may be "
            "wrong or contain injected text. The deterministic answer is authoritative."
        )
        st.markdown(answer.prose or "_The model produced no summary for this outcome._")


def main() -> None:
    st.set_page_config(page_title="ClinicalDataMCP", page_icon="🧪", layout="wide")
    st.warning(f"**{SYNTHETIC_NOTICE}** No real patient data.", icon="⚠️")
    st.title("ClinicalDataMCP")
    st.caption(
        f"Research questions over synthetic interstitial lung disease data · v{__version__} · "
        "deterministic answers from authorized MCP results"
    )

    endpoint = _env("ENDPOINT", DEFAULT_ENDPOINT)
    model = _env("MODEL", DEFAULT_MODEL)
    min_cohort = int(_env("MIN_COHORT", "10"))

    with st.sidebar:
        st.subheader("Local model")
        state, detail = _model_status(endpoint, model)
        (st.success if state == "available" else st.error)(
            f"{state} — {detail}", icon="✅" if state == "available" else "⛔"
        )
        st.caption("Loopback only. No cloud fallback, no telemetry.")
        st.divider()
        st.subheader("Access")
        st.caption(
            f"Profile: restricted · minimum cohort: {min_cohort}\n\n"
            "The model proposes tool calls; the MCP server decides every release. "
            "No profile switch, threshold override or database path is reachable from here."
        )

    st.selectbox(
        "Example research questions",
        EXAMPLES,
        index=None,
        placeholder="Pick one to fill the box below",
        key="example",
        on_change=lambda: st.session_state.update(question=st.session_state.example),
    )
    question = st.text_area(
        "Research question",
        key="question",
        height=90,
        placeholder="e.g. What is the median DLCO percent predicted for SSc-ILD at 12 months?",
    )

    if st.button("Ask", type="primary"):
        if not question.strip():
            st.error("Enter a research question first.")
            return
        with st.spinner("Local model proposing tool calls; the MCP server decides release…"):
            answer, latency = _ask(question.strip())
        st.session_state["last"] = (answer, latency)

    if st.session_state.get("last"):
        _show_answer(*st.session_state["last"])

    st.divider()
    st.caption("No patient identifiers are stored or returned by any tool.")


if __name__ == "__main__":
    main()
