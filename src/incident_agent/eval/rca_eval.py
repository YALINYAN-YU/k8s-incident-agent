"""Score RCA run records against ground truth, one window at a time."""

from __future__ import annotations

from pydantic import BaseModel, Field

from incident_agent.agent.schemas import RunRecord
from incident_agent.eval.window_eval import evaluate_windows
from incident_agent.schemas import GroundTruth, Window


class WindowTruth(BaseModel):
    window_id: str
    fault_type: str | None  # None: no root cause expected
    component: str | None
    root_ids: set[str]
    incident_ids: set[str]  # every line of the incident
    variant: str | None = None  # hard dataset group
    distractor_ids: set[str] = Field(default_factory=set)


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
    evidence_dropped: int = 0
    distractor_cited: int = 0  # unrelated same-resource warnings cited as evidence
    windows_with_lookup: int = 0  # windows where get_related_records ran
    capped: int = 0  # windows not run because the cost cap was hit
    # fault windows per hard-dataset group
    group_n: dict[str, int] = Field(default_factory=dict)
    group_correct: dict[str, int] = Field(default_factory=dict)
    group_root_cited: dict[str, int] = Field(default_factory=dict)
    group_lookup: dict[str, int] = Field(default_factory=dict)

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
                variant=inc.variant,
                distractor_ids=set(inc.distractor_ids),
            )
        else:
            excluded.append(wid)
    missed = [m.incident_id for m in ev.matches if m.best_window is None]
    return out, excluded, missed


def score(runs: list[RunRecord], truth: dict[str, WindowTruth]) -> RCAScore:
    """Score every window in `truth`. A missing or failed run is wrong, even on noise."""
    by_id = {r.window_id: r for r in runs}
    groups = {k: {} for k in RCAScore.model_fields if k.startswith("group_")}
    s = {**dict.fromkeys(RCAScore.model_fields, 0), **groups}

    def add(key: str, group: str, value: bool) -> None:
        s[key][group] = s[key].get(group, 0) + value

    for wid, t in truth.items():
        run = by_id.get(wid)
        fault = t.fault_type is not None
        s["n_fault" if fault else "n_noise"] += 1
        group = t.variant if fault else None
        if group:
            for key in groups:
                add(key, group, key == "group_n")
        if run is not None:
            for key in ("tool_calls", "input_tokens", "output_tokens", "cost", "latency_s",
                        "evidence_dropped"):
                s[key] += getattr(run, key)
            looked = "get_related_records" in run.tools_used
            s["windows_with_lookup"] += looked
            if group:
                add("group_lookup", group, looked)
        if run is None or run.status != "ok" or run.report is None:
            s["errors"] += 1
            s["capped"] += bool(run and run.error and run.error.startswith("cost cap"))
            continue
        cause, cited = run.report.root_cause, set(run.report.evidence)
        s["cited"] += len(cited)
        s["cited_in_incident"] += len(cited & t.incident_ids)
        s["distractor_cited"] += len(cited & t.distractor_ids)
        s["unseen_ids"] += len(run.unseen_evidence)
        if not fault:
            s["noise_correct"] += cause is None
            continue
        correct = cause is not None and cause.fault_type == t.fault_type
        found = bool(cited & t.root_ids)
        s["fault_correct"] += correct
        s["component_correct"] += cause is not None and cause.component == t.component
        s["root_line_found"] += found
        if group:
            add("group_correct", group, correct)
            add("group_root_cited", group, found)
    return RCAScore(**s)


# (label, value, denominator or None)
_ROWS = (
    ("fault_type correct", lambda s: s.fault_correct, lambda s: s.n_fault),
    ("noise -> null correct", lambda s: s.noise_correct, lambda s: s.n_noise),
    ("component correct", lambda s: s.component_correct, lambda s: s.n_fault),
    ("root line cited", lambda s: s.root_line_found, lambda s: s.n_fault),
    ("evidence precision %", lambda s: 100 * (s.evidence_precision or 0), None),
    ("distractor lines cited", lambda s: s.distractor_cited, None),
    ("evidence ids dropped", lambda s: s.evidence_dropped, None),
    ("unseen ids cited", lambda s: s.unseen_ids, None),
    ("error runs", lambda s: s.errors, None),
    ("tool calls", lambda s: s.tool_calls, None),
    ("windows with lookup", lambda s: s.windows_with_lookup, None),
    ("cost (USD)", lambda s: s.cost, None),
    ("latency, total s", lambda s: s.latency_s, None),
)
_GROUP_ROWS = (
    ("fault_type", "group_correct"),
    ("root cited", "group_root_cited"),
    ("lookup used", "group_lookup"),
)


def _num(x: float) -> str:
    if isinstance(x, int) or x == int(x):
        return str(int(x))
    return f"{x:.4f}" if x < 1 else f"{x:.1f}"


def rows(scores: list[RCAScore]) -> list[tuple[str, list[float], int | None]]:
    """(label, one value per score, denominator) for the overall and per-group metrics."""
    out = [
        (label, [value(s) for s in scores], denom(scores[0]) if denom else None)
        for label, value, denom in _ROWS
    ]
    for group in scores[0].group_n:
        for label, key in _GROUP_ROWS:
            out.append((f"{group}: {label}", [getattr(s, key)[group] for s in scores],
                        scores[0].group_n[group]))
    return out


def table(scores: dict[str, RCAScore], repeats: dict[str, RCAScore] | None = None) -> str:
    """One column per method. With several `repeats`, also their mean and min-max.

    Runs stopped by the cost cap are shown but left out of the mean.
    """
    repeats = repeats or {}
    cols = {**scores, **repeats}
    full = [s for s in repeats.values() if not s.capped]
    header = f"{'':<30}" + "".join(f"{name:>12}" for name in cols)
    if len(full) > 1:
        header += f"{'mean':>9}{'min-max':>17}"
    lines = [header]
    full_rows = rows(full) if len(full) > 1 else None
    for i, (label, values, denom) in enumerate(rows(list(cols.values()))):
        suffix = f"/{denom}" if denom is not None else ""
        line = f"{label:<30}" + "".join(f"{_num(v) + suffix:>12}" for v in values)
        if full_rows:
            v = full_rows[i][1]
            line += f"{_num(round(sum(v) / len(v), 4)):>9}{_num(min(v)) + '-' + _num(max(v)):>17}"
        lines.append(line)
    if len(full) < len(repeats):
        names = [n for n, s in repeats.items() if s.capped]
        lines.append(f"INCOMPLETE (cost cap hit), excluded from the mean: {', '.join(names)}")
    return "\n".join(lines)
