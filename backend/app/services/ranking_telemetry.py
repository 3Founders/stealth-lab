"""Slice 28 — Idempotent ranking & discussion telemetry ingestion.

Rules:
- Every event carries an idempotent `event_id` (duplicate deliveries are no-ops).
- Separates `customer`, `test`, and `benchmark` cohorts.
- Never infers an impression merely because an item was returned by the backend —
  impressions must be explicitly reported by the client when visible.
- Outcomes are attributed at most once per `(request_id, subject_id, event_kind)` window.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

Cohort = Literal["customer", "test", "benchmark"]

ALLOWED_EVENT_KINDS = frozenset({
    "impression",
    "click",
    "save",
    "open_solution",
    "start_run",
    "insert_child",
    "helpful_vote",
    "hide",
    "report",
    "verified_completion",
    "refund",
    "contract_failure",
})


@dataclass
class InMemoryTelemetryStore:
    events_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    attributed_outcomes: set[tuple[str, str, str]] = field(default_factory=set)

    def ingest(
        self,
        *,
        event_id: str,
        request_id: str,
        surface: str,
        subject_type: str,
        subject_id: str,
        event_kind: str,
        viewer_pseudo_id: str,
        policy_version: str = "slice28.v1",
        experiment_flag: Optional[str] = None,
        position: Optional[int] = None,
        cohort: Cohort = "customer",
        propensity: Optional[float] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if event_kind not in ALLOWED_EVENT_KINDS:
            raise ValueError(f"unsupported event_kind: {event_kind!r}")
        if event_id in self.events_by_id:
            return {"recorded": True, "duplicate": True, "event_id": event_id}
        if event_kind in ("verified_completion", "refund", "contract_failure"):
            attr_key = (request_id, subject_id, event_kind)
            if attr_key in self.attributed_outcomes:
                return {"recorded": False, "duplicate_outcome": True, "event_id": event_id}
            self.attributed_outcomes.add(attr_key)
        rec = {
            "event_id": event_id,
            "request_id": request_id,
            "surface": surface,
            "policy_version": policy_version,
            "experiment_flag": experiment_flag,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "position": position,
            "event_kind": event_kind,
            "viewer_pseudo_id": viewer_pseudo_id,
            "cohort": cohort,
            "propensity": propensity,
            "metadata": dict(metadata or {}),
            "created_ts": time.time(),
        }
        self.events_by_id[event_id] = rec
        return {"recorded": True, "duplicate": False, "event_id": event_id}
