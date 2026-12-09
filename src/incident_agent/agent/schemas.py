"""RCA output types. `report_model` narrows the labels to the taxonomy's enums."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from incident_agent.mapping.taxonomy import Taxonomy

Confidence = Literal["low", "medium", "high"]
MAX_EVIDENCE = 5  # line_ids per answer, for the agent and the baselines alike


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


class ToolCall(BaseModel):
    """One executed tool call: what was asked and which lines came back."""

    name: str
    args: dict
    ok: bool
    line_ids: list[str] = Field(default_factory=list)


class RunRecord(BaseModel):
    """Result of one window. A failed run has status "error" and no report: it is not
    the same as a report whose root_cause is null."""

    window_id: str
    status: Literal["ok", "error"]
    report: RCAReport | None = None
    error: str | None = None
    unseen_evidence: list[str] = Field(default_factory=list)  # cited, but no tool returned it
    tool_calls: int = 0
    tools_used: list[str] = Field(default_factory=list)  # names of executed calls, in order
    calls: list[ToolCall] = Field(default_factory=list)  # same calls, with arguments
    prompt_version: str = ""
    evidence_dropped: int = 0  # line_ids beyond MAX_EVIDENCE
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    latency_s: float = 0.0


def cap_evidence(report: RCAReport) -> tuple[RCAReport, int]:
    """Keep the first MAX_EVIDENCE ids; also return how many were dropped.

    Cutting rather than rejecting: a long list must not turn a correct diagnosis into an error.
    """
    extra = max(len(report.evidence) - MAX_EVIDENCE, 0)
    if extra:
        report = report.model_copy(update={"evidence": report.evidence[:MAX_EVIDENCE]})
    return report, extra


def report_model(tax: Taxonomy) -> type[RCAReport]:
    """RCAReport whose fault_type and component are enums from the taxonomy."""
    faults = Literal[tuple(x.id for x in tax.fault_types)]  # type: ignore[valid-type]
    comps = Literal[tuple(x.id for x in tax.components)]  # type: ignore[valid-type]
    cause = create_model(
        "ConstrainedRootCause", __base__=RootCause,
        fault_type=(faults, ...), component=(comps, ...),
    )
    return create_model("ConstrainedReport", __base__=RCAReport, root_cause=(cause | None, ...))
