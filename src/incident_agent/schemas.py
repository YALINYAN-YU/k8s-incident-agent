"""Shared data schemas. Everything the pipeline passes around is defined here."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LogSource = Literal["autoscaler", "job_template", "temporal", "status_sync"]
Level = Literal["DEBUG", "INFO", "WARN", "ERROR"]
# root = the true root-cause line, symptom = downstream fallout,
# benign = self-resolving transient in a noise-only incident, noise = unrelated.
Role = Literal["root", "symptom", "benign", "noise"]


class LogRecord(BaseModel):
    """One raw, unstructured log line. `raw` is exactly what the component emitted."""

    line_id: str
    source: LogSource
    raw: str


class K8sEvent(BaseModel):
    """A Kubernetes Event (already structured, like `kubectl get events -o json`)."""

    event_id: str
    timestamp: datetime
    namespace: str
    involved_kind: str
    involved_name: str
    type: Literal["Normal", "Warning"]
    reason: str
    message: str
    count: int = 1


class ResourceIds(BaseModel):
    namespace: str | None = None
    pod: str | None = None
    autoscaler_id: str | None = None
    workflow_id: str | None = None


class LineLabel(BaseModel):
    """Ground-truth extraction for one log line (what a perfect extractor returns).

    Resource ids are only set when they actually appear in the line text.
    `timestamp` is the true time; formats without sub-second precision lose <1s.
    """

    line_id: str
    timestamp: datetime
    component: LogSource
    level: Level | None
    event_type: str
    failure_reason: str | None
    resources: ResourceIds
    incident_id: str | None = None
    role: Role = "noise"


class IncidentTruth(BaseModel):
    incident_id: str
    fault_type: str
    is_noise_only: bool
    root_cause_component: str | None
    root_cause_category: str | None
    start: datetime
    end: datetime
    resources: ResourceIds  # the incident's full identity (some lines omit parts of it)
    evidence_ids: list[str] = Field(default_factory=list)  # root-cause line/event ids
    symptom_ids: list[str] = Field(default_factory=list)  # downstream (or benign) line/event ids


class GroundTruth(BaseModel):
    incidents: list[IncidentTruth]
    labels: list[LineLabel]


class Record(BaseModel):
    """A log line or K8s event after cheap parsing: the unit that windowing groups.

    Event level is WARN for Warning events and INFO for Normal ones. `level` is None when
    the line omits it.
    """

    rec_id: str  # line_id or event_id
    kind: Literal["log", "event"]
    timestamp: datetime
    source: str  # a LogSource, or "k8s"
    level: Level | None
    resources: ResourceIds
    text: str  # raw log line, or "Reason: message" for events


class Window(BaseModel):
    """Records believed to belong to one incident (or incident-like episode)."""

    window_id: str
    start: datetime
    end: datetime
    n_seeds: int  # WARN/ERROR records that anchor the window
    keys: dict[str, list[str]]  # union of resource ids seen, by kind
    records: list[Record]
