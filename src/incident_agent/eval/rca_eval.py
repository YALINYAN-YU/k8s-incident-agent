"""Score RCA run records against ground truth, one window at a time."""

from __future__ import annotations

from pydantic import BaseModel

from incident_agent.agent.schemas import RunRecord
from incident_agent.eval.window_eval import evaluate_windows
from incident_agent.schemas import GroundTruth, Window


class WindowTruth(BaseModel):
    window_id: str
    fault_type: str | None  # None: no root cause expected
    component: str | None
    root_ids: set[str]
    incident_ids: set[str]  # every line of the incident


class RCAScore(BaseModel):
    n_fault: int
    n_noise: int
    fault_correct: int
    noise_correct: int
    component_correct: int
    root_line_found: int  # fault windows citing at least one root line
    cited: int
    cited_in_incident: int
    unseen_ids: int
    errors: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cost: float
    latency_s: float

    @property
    def evidence_precision(self) -> float | None:
        return self.cited_in_incident / self.cited if self.cited else None


def window_truth(
    windows: list[Window], truth: GroundTruth
) -> tuple[dict[str, WindowTruth], list[str], list[str]]:
    """Return (truth per scorable window, excluded window ids, incidents without a window).

    A window is excluded when it is the best window of two incidents (merged) or holds only a
    fragment of an incident. A window with no incident records expects no root cause.
    """
    ev = evaluate_windows(windows, truth)
    incidents = {i.incident_id: i for i in truth.incidents}
    best: dict[str, list[str]] = {}
    for m in ev.matches:
        if m.best_window:
            best.setdefault(m.best_window, []).append(m.incident_id)
    out: dict[str, WindowTruth] = {}
    excluded: list[str] = []
    for w in windows:
        wid = w.window_id
        if wid in ev.spurious_windows:
            out[wid] = WindowTruth(window_id=wid, fault_type=None, component=None,
                                   root_ids=set(), incident_ids=set())
        elif len(best.get(wid, [])) == 1:
            inc = incidents[best[wid][0]]
            noise = inc.is_noise_only
            out[wid] = WindowTruth(
                window_id=wid,
                fault_type=None if noise else inc.fault_type,
                component=None if noise else inc.root_cause_component,
                root_ids=set(inc.evidence_ids),
                incident_ids=set(inc.evidence_ids) | set(inc.symptom_ids),
            )
        else:
            excluded.append(wid)
    missed = [m.incident_id for m in ev.matches if m.best_window is None]
    return out, excluded, missed


def score(runs: list[RunRecord], truth: dict[str, WindowTruth]) -> RCAScore:
    """Score every window in `truth`. A missing or failed run is wrong, even on noise."""
    by_id = {r.window_id: r for r in runs}
    s = dict.fromkeys(RCAScore.model_fields, 0)
    for wid, t in truth.items():
        run = by_id.get(wid)
        s["n_noise" if t.fault_type is None else "n_fault"] += 1
        if run is not None:
            for key in ("tool_calls", "input_tokens", "output_tokens", "cost", "latency_s"):
                s[key] += getattr(run, key)
        if run is None or run.status != "ok" or run.report is None:
            s["errors"] += 1
            continue
        cause, cited = run.report.root_cause, set(run.report.evidence)
        s["cited"] += len(cited)
        s["cited_in_incident"] += len(cited & t.incident_ids)
        s["unseen_ids"] += len(run.unseen_evidence)
        if t.fault_type is None:
            s["noise_correct"] += cause is None
        else:
            s["fault_correct"] += cause is not None and cause.fault_type == t.fault_type
            s["component_correct"] += cause is not None and cause.component == t.component
            s["root_line_found"] += bool(cited & t.root_ids)
    return RCAScore(**s)


def table(scores: dict[str, RCAScore]) -> str:
    def row(label: str, fmt) -> str:
        return f"{label:<26}" + "".join(f"{fmt(s):>14}" for s in scores.values())

    def pct(s: RCAScore) -> str:
        p = s.evidence_precision
        return "-" if p is None else f"{p:.0%}"

    return "\n".join([
        f"{'':<26}" + "".join(f"{name:>14}" for name in scores),
        row("fault_type correct", lambda s: f"{s.fault_correct}/{s.n_fault}"),
        row("noise -> null correct", lambda s: f"{s.noise_correct}/{s.n_noise}"),
        row("component correct", lambda s: f"{s.component_correct}/{s.n_fault}"),
        row("root line cited", lambda s: f"{s.root_line_found}/{s.n_fault}"),
        row("evidence precision", pct),
        row("unseen ids cited", lambda s: str(s.unseen_ids)),
        row("error runs", lambda s: str(s.errors)),
        row("tool calls", lambda s: str(s.tool_calls)),
        row("input tokens", lambda s: str(s.input_tokens)),
        row("output tokens", lambda s: str(s.output_tokens)),
        row("cost (USD)", lambda s: f"{s.cost:.4f}"),
        row("latency, total s", lambda s: f"{s.latency_s:.1f}"),
    ])
