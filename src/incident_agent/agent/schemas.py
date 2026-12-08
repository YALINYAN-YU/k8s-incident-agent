"""RCA output types. `report_model` narrows the labels to the taxonomy's enums."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from incident_agent.mapping.taxonomy import Taxonomy

Confidence = Literal["low", "medium", "high"]


class RootCause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fault_type: str
    component: str


class RCAReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_cause: RootCause | None  # null: no real fault. Required, so it is never implied.
    evidence: list[str]  # line_ids
    confidence: Confidence
    rationale: str


class RunRecord(BaseModel):
    """Result of one window. A failed run has status "error" and no report: it is not
    the same as a report whose root_cause is null."""

    window_id: str
    status: Literal["ok", "error"]
    report: RCAReport | None = None
    error: str | None = None
    unseen_evidence: list[str] = Field(default_factory=list)  # cited, but no tool returned it
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    latency_s: float = 0.0


def report_model(tax: Taxonomy) -> type[RCAReport]:
    """RCAReport whose fault_type and component are enums from the taxonomy."""
    faults = Literal[tuple(x.id for x in tax.fault_types)]  # type: ignore[valid-type]
    comps = Literal[tuple(x.id for x in tax.components)]  # type: ignore[valid-type]
    cause = create_model(
        "ConstrainedRootCause", __base__=RootCause,
        fault_type=(faults, ...), component=(comps, ...),
    )
    return create_model("ConstrainedReport", __base__=RCAReport, root_cause=(cause | None, ...))
