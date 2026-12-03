"""Structured local audit log: one JSON object per line, metadata only.

Events carry no patient identifiers, no raw arguments, no clinical values and no filesystem
paths. A write failure raises :class:`AuditError`, which the server turns into a refusal
before any result is released: the restricted profile fails closed.

These are local append-only files on an operator-controlled disk. They are not tamper-proof
and are not a production compliance audit trail.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DECISIONS = ("allowed", "denied", "suppressed", "error")

# Audit metadata is bounded: `tool` and `request_id` carry caller-supplied text on the refusal
# path, and an audit record must not grow with it.
MAX_FIELD_CHARS = 64


def _bounded(value: object) -> str:
    """A single-line, length-capped string safe to serialize as audit metadata."""
    text = "".join(char for char in str(value) if char.isprintable())
    return text[:MAX_FIELD_CHARS] or "unknown"


class AuditError(RuntimeError):
    """The audit record could not be persisted; the caller must not disclose."""


@dataclass(frozen=True)
class AuditEvent:
    timestamp: str
    request_id: str
    tool: str
    profile: str
    policy_version: str
    decision: str
    reason: str
    duration_ms: float


def new_event(
    *,
    request_id: str,
    tool: str,
    profile: str,
    policy_version: str,
    decision: str,
    reason: str,
    duration_ms: float,
) -> AuditEvent:
    if decision not in DECISIONS:  # a caller bug, but never write an unknown decision
        raise ValueError(f"unknown audit decision: {decision}")
    return AuditEvent(
        timestamp=datetime.now(UTC).isoformat(timespec="milliseconds"),
        request_id=_bounded(request_id),
        tool=_bounded(tool),
        profile=profile,
        policy_version=policy_version,
        decision=decision,
        reason=reason,
        duration_ms=round(duration_ms, 3),
    )


class AuditLog:
    """Append-only JSONL sink, opened per record so a long run never holds a stale handle."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def write(self, event: AuditEvent) -> None:
        try:
            with self._path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(asdict(event), sort_keys=True) + "\n")
                handle.flush()
        except OSError as exc:
            raise AuditError("audit log unavailable") from exc
