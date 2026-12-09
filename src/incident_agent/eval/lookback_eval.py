"""Why did the agent miss a root line that lies outside the window?

Each `lookback` root line is reachable either through an id the window shows, or only through its
namespace. A miss on a namespace-only window is then one of: (a) the namespace was never queried,
(b) queried but the line was not returned, (c) returned but not cited.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from incident_agent.agent.schemas import RunRecord
from incident_agent.agent.tools import MAX_MINUTES_BEFORE, Toolbox
from incident_agent.eval.rca_eval import WindowTruth
from incident_agent.schemas import Record, Window

CONFIRM_SHARE = 0.8  # (a) share of misses needed to confirm "never queried"; fixed in the plan
Route = Literal["id", "namespace", "unreachable"]
Outcome = Literal["cited", "not_queried", "not_returned", "not_cited", "unknown", "error"]
_TEXT_ID = re.compile(r"\b(?:jt|as|wf)-[A-Za-z0-9-]+")


class LookbackRow(BaseModel):
    window_id: str
    route: Route
    outcome: Outcome
    fault_correct: bool


def _returns(box: Toolbox, resource_id: str, wanted: set[str]) -> bool:
    rows = box.get_related_records(resource_id, MAX_MINUTES_BEFORE)["rows"]
    return any(r["line_id"] in wanted for r in rows)


def route(records: list[Record], window: Window, root_ids: set[str]) -> Route:
    """How the root line can be found, using only what the window shows the agent."""
    box = Toolbox(records, window, max_rows=len(records))
    ids = {v for k, vs in window.keys.items() if k != "namespace" for v in vs}
    ids |= {m for r in window.records for m in _TEXT_ID.findall(r.text)}
    if any(_returns(box, i, root_ids) for i in ids):
        return "id"
    if any(_returns(box, ns, root_ids) for ns in window.keys.get("namespace", [])):
        return "namespace"
    return "unreachable"


def outcome(run: RunRecord, window: Window, root_ids: set[str]) -> Outcome:
    if run.report is None:
        return "error"
    if root_ids & set(run.report.evidence):
        return "cited"
    if run.tool_calls and not run.calls:  # saved before arguments were recorded
        return "unknown"
    if any(root_ids & set(c.line_ids) for c in run.calls):
        return "not_cited"
    namespaces = set(window.keys.get("namespace", []))
    queried = any(
        c.name == "get_related_records" and c.args.get("resource_id") in namespaces
        for c in run.calls
    )
    return "not_returned" if queried else "not_queried"


def lookback_rows(
    runs: list[RunRecord], windows: list[Window], records: list[Record],
    truth: dict[str, WindowTruth],
) -> list[LookbackRow]:
    """One row per run of a `lookback` window."""
    by_id = {w.window_id: w for w in windows}
    out = []
    for run in runs:
        t = truth.get(run.window_id)
        if t is None or t.variant != "lookback":
            continue
        window = by_id[run.window_id]
        cause = run.report.root_cause if run.report else None
        out.append(LookbackRow(
            window_id=run.window_id,
            route=route(records, window, t.root_ids),
            outcome=outcome(run, window, t.root_ids),
            fault_correct=cause is not None and cause.fault_type == t.fault_type,
        ))
    return out


def summary(rows: list[LookbackRow]) -> str:
    """Counts of outcomes per route, then the verdict on namespace-only misses."""
    outcomes = ("cited", "not_queried", "not_returned", "not_cited", "unknown", "error")
    lines = [f"{'root reachable by':<20}{'runs':>6}" + "".join(f"{o:>14}" for o in outcomes)
             + f"{'right w/o root':>16}"]
    for r in ("id", "namespace", "unreachable"):
        of = [x for x in rows if x.route == r]
        if of:
            guessed = sum(x.fault_correct and x.outcome != "cited" for x in of)
            lines.append(f"{r:<20}{len(of):>6}"
                         + "".join(f"{sum(x.outcome == o for x in of):>14}" for o in outcomes)
                         + f"{guessed:>16}")
    misses = [x for x in rows if x.route == "namespace" and x.outcome not in ("cited", "error")]
    if not misses:
        lines.append("no namespace-only misses")
    elif any(x.outcome == "unknown" for x in misses):
        lines.append("cannot tell: arguments were not recorded for some misses")
    else:
        n = sum(x.outcome == "not_queried" for x in misses)
        verdict = "CONFIRMED" if n >= CONFIRM_SHARE * len(misses) else "NOT confirmed"
        lines.append(f"namespace never queried in {n}/{len(misses)} namespace-only misses: "
                     f"{verdict} (needs {CONFIRM_SHARE:.0%})")
    return "\n".join(lines)
