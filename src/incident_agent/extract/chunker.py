"""Split a window's log records into LLM-sized chunks. K8s events are not chunked: they are
already structured and are converted directly (see `event_to_extracted`)."""

from __future__ import annotations

from incident_agent.schemas import ExtractedLine, Record, Window


def log_chunks(window: Window, chunk_lines: int) -> list[list[Record]]:
    logs = [r for r in window.records if r.kind == "log"]
    return [logs[i : i + chunk_lines] for i in range(0, len(logs), chunk_lines)]


def event_to_extracted(r: Record) -> ExtractedLine:
    reason = r.text.split(":", 1)[0].strip()
    snake = "".join("_" + c.lower() if c.isupper() else c for c in reason).lstrip("_")
    warn = r.level == "WARN"
    return ExtractedLine(
        line_id=r.rec_id,
        timestamp=r.timestamp.isoformat().replace("+00:00", "Z"),
        level=r.level,
        event_type=f"k8s_{snake}",
        failure_reason=snake if warn else None,
        namespace=r.resources.namespace,
        pod=r.resources.pod,
        autoscaler_id=None,
        workflow_id=None,
    )
