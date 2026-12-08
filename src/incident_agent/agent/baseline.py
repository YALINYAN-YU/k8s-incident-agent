"""Two rule baselines over the mapped extraction output. No LLM calls.

rule      the first fault (in priority order) that any line in the window signals.
earliest  the earliest WARN/ERROR line in the window is taken as the root cause, and only that
          line is classified. The generator always emits the root cause first, so a high score
          here shows how much of a result is due to the data being easy.
"""

from __future__ import annotations

from incident_agent.agent.schemas import RCAReport, RootCause, RunRecord, cap_evidence
from incident_agent.mapping.taxonomy import MappedLine
from incident_agent.schemas import Window

# (fault_type, usual component, event types, failure reasons), in priority order
SIGNALS = (
    ("oom_kill", "job_template", {"oom_killed"}, {"memory_limit_exceeded"}),
    ("insufficient_capacity", "autoscaler",
     {"scheduling_failed", "autoscaler_scaleup_failed"}, {"insufficient_capacity"}),
    ("mount_failure", "job_template", {"mount_failed"}, {"volume_attach_failed"}),
    ("bad_config_rollout", "autoscaler", {"config_invalid"}, {"invalid_configuration"}),
    ("workflow_timeout", "temporal", set(), {"activity_start_to_close_timeout"}),
)


def classify(line: MappedLine) -> tuple[str, str] | None:
    """(fault_type, usual component) signalled by one line, if any."""
    for fault, component, event_types, reasons in SIGNALS:
        if line.event_type in event_types or line.failure_reason in reasons:
            return fault, component
    return None


def _record(window: Window, cause: RootCause | None, evidence: list[str]) -> RunRecord:
    report, dropped = cap_evidence(RCAReport(
        root_cause=cause, evidence=evidence, confidence="low", rationale="rule baseline",
    ))
    return RunRecord(window_id=window.window_id, status="ok", report=report,
                     evidence_dropped=dropped)


def rule_baseline(window: Window, mapped: dict[str, MappedLine]) -> RunRecord:
    hits: dict[str, list[str]] = {}
    for r in window.records:
        if (line := mapped.get(r.rec_id)) and (found := classify(line)):
            hits.setdefault(found[0], []).append(r.rec_id)
    for fault, component, _, _ in SIGNALS:
        if fault in hits:
            cause = RootCause(fault_type=fault, component=component)
            return _record(window, cause, hits[fault])
    return _record(window, None, [])


def earliest_baseline(window: Window, mapped: dict[str, MappedLine]) -> RunRecord:
    anomalies = [r for r in window.records if r.level in ("WARN", "ERROR")]
    if not anomalies:
        return _record(window, None, [])
    first = min(anomalies, key=lambda r: (r.timestamp, r.rec_id))
    found = classify(mapped[first.rec_id]) if first.rec_id in mapped else None
    if found is None:
        return _record(window, None, [first.rec_id])
    fault, usual = found
    component = usual if first.source == "k8s" else first.source  # k8s is not a component
    cause = RootCause(fault_type=fault, component=component)
    return _record(window, cause, [first.rec_id])


BASELINES = {"rule": rule_baseline, "earliest": earliest_baseline}
