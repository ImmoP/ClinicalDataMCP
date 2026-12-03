"""Deterministic authorization and disclosure policy for the MCP research tools.

The policy is operator configuration read once at startup. No MCP argument can select a
profile, move a threshold or add a tool: there is no such input, and the input schemas reject
undeclared keys. Every tool result passes :meth:`Policy.release` before it is serialized, so
the disclosure checks run on the exact numbers that would otherwise be released.

This is a demonstrator policy for synthetic data, not production disclosure control. See
``docs/threat-model.md`` for the residual differencing risks.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

POLICY_VERSION = "m3.1"

RESTRICTED = "restricted"
EVALUATOR = "evaluator"
PROFILES: tuple[str, ...] = (RESTRICTED, EVALUATOR)

DEFAULT_MIN_COHORT = 10
MIN_COHORT_LIMIT = 2
MAX_COHORT_LIMIT = 1000

# Static and explicit. The security authority is this table, never the live tool registry.
TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    "count_cohort": frozenset(
        {"disease_group", "site_id", "sex", "age_band", "age_min", "age_max"}
    ),
    "summarize_measure": frozenset(
        {"measure", "visit_type", "disease_group", "site_id", "age_band", "age_min", "age_max"}
    ),
    "followup_completeness": frozenset(
        {"disease_group", "site_id", "age_band", "age_min", "age_max"}
    ),
    "data_quality_summary": frozenset(),
}
TOOL_NAMES = frozenset(TOOL_ARGUMENTS)


class PolicyError(Exception):
    """A refusal with a stable reason code and no client-supplied text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Envelope(TypedDict):
    status: Literal["ok", "suppressed"]
    reason: str | None
    profile: str
    policy_version: str
    data: dict[str, Any] | None


def validate_profile(value: str) -> str:
    if value not in PROFILES:
        raise PolicyError("invalid_profile")
    return value


def validate_min_cohort(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolicyError("invalid_min_cohort")
    if not MIN_COHORT_LIMIT <= value <= MAX_COHORT_LIMIT:
        raise PolicyError("invalid_min_cohort")
    return value


class Policy:
    """Profile, tool allow-list and small-cell rules; immutable after startup."""

    def __init__(self, profile: str = RESTRICTED, min_cohort: int = DEFAULT_MIN_COHORT) -> None:
        self.profile = validate_profile(profile)
        self.min_cohort = validate_min_cohort(min_cohort)

    @property
    def restricted(self) -> bool:
        return self.profile == RESTRICTED

    def check_arguments(self, tool: str, arguments: dict[str, object]) -> None:
        """Reject undeclared keys and filters this profile does not grant."""
        if tool not in TOOL_ARGUMENTS:
            raise PolicyError("unknown_tool")
        if set(arguments) - TOOL_ARGUMENTS[tool]:
            raise PolicyError("unknown_argument")
        if "age_band" in arguments and ({"age_min", "age_max"} & set(arguments)):
            raise PolicyError("conflicting_age_filters")
        if self.restricted and ({"age_min", "age_max"} & set(arguments)):
            # Arbitrary intervals let a caller isolate a one-patient age cell.
            raise PolicyError("arbitrary_age_interval")

    def release(self, tool: str, payload: dict[str, Any]) -> Envelope:
        """Return the releasable envelope, or an explicit suppression with no data."""
        if self.profile == EVALUATOR:
            return self._allowed(payload)
        handlers = {
            "count_cohort": self._release_count,
            "summarize_measure": self._release_summary,
            "followup_completeness": self._release_followup,
            "data_quality_summary": self._release_quality,
        }
        handler = handlers.get(tool)
        if handler is None:
            raise PolicyError("unknown_tool")
        return handler(payload)

    def _small(self, value: int) -> bool:
        """A positive cell smaller than k. Zero is reported, not suppressed."""
        return 0 < value < self.min_cohort

    def _allowed(self, payload: dict[str, Any]) -> Envelope:
        return {
            "status": "ok",
            "reason": None,
            "profile": self.profile,
            "policy_version": POLICY_VERSION,
            "data": payload,
        }

    def _suppressed(self, reason: str) -> Envelope:
        return {
            "status": "suppressed",
            "reason": reason,
            "profile": self.profile,
            "policy_version": POLICY_VERSION,
            "data": None,
        }

    def _release_count(self, payload: dict[str, Any]) -> Envelope:
        if self._small(int(payload["patient_count"])):
            return self._suppressed("insufficient_cohort")
        return self._allowed(payload)

    def _release_summary(self, payload: dict[str, Any]) -> Envelope:
        # Every patient cell in the response, including the complements of a partition:
        # eligible + patients_without_visit = cohort, stored + missing = visits.
        cells = (
            int(payload["cohort_patients"]),
            int(payload["eligible_patients"]),
            int(payload["patients_without_visit"]),
            int(payload["patients_with_measurement"]),
            int(payload["missing_measurements"]),
        )
        if any(self._small(cell) for cell in cells):
            return self._suppressed("small_cell")
        if self._small(int(payload["visits_in_scope"])):
            return self._suppressed("small_cell")
        # Extrema can single out one patient; the restricted profile never releases them.
        data = dict(payload)
        data["minimum"] = None
        data["maximum"] = None
        return self._allowed(data)

    def _release_followup(self, payload: dict[str, Any]) -> Envelope:
        cells = [int(payload["eligible_baseline_patients"])]
        for interval in payload["intervals"]:
            cells.append(int(interval["observed_patients"]))
            cells.append(int(interval["missing_patients"]))
        if any(self._small(cell) for cell in cells):
            return self._suppressed("small_cell")
        return self._allowed(payload)

    def _release_quality(self, payload: dict[str, Any]) -> Envelope:
        total = int(payload["patients"])
        cells = [total]
        for value in payload["patients_with_measure"].values():
            cells.append(int(value))
            # Complements of a partition: patients with a measure versus patients without one.
            cells.append(total - int(value))
        for visit_type in payload["by_visit_type"]:
            cells.append(int(visit_type["patients_with_visit"]))
            cells.append(int(visit_type["patients_without_visit"]))
        if any(self._small(cell) for cell in cells):
            return self._suppressed("small_cell")
        return self._allowed(payload)
