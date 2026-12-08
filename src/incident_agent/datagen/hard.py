"""Make an easy dataset harder, without changing the incidents themselves.

Runs after generation with its own random stream, so a seed's easy and hard data hold the same
incidents. Fault incidents are split evenly into four groups:

  plain          unchanged (control)
  distractor     an unrelated warning on the same resource shortly before the root line
  symptom_first  the root line is logged late, after at least one symptom
  lookback       a single root line, minutes before everything else, so it falls outside the
                 incident window; other root lines are removed; plus a distractor in the window

Half of the noise-only incidents also get a distractor, so one does not give a fault away.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from incident_agent.datagen.faults import FaultSpec
from incident_agent.datagen.generate import _Rec, render_log
from incident_agent.datagen.noise import DISTRACTORS
from incident_agent.datagen.timefmt import SOURCE_FORMATS

GROUPS = ("plain", "distractor", "symptom_first", "lookback")
DISTRACTOR_LEAD_S = (15, 50)  # before the line it precedes
LATE_ROOT_S = (5, 30)  # after the first symptom
# before the in-window distractor; the minimum exceeds windowing's 150 s resource link
LOOKBACK_S = (180, 430)


@dataclass
class HardData:
    records: list[_Rec]
    variants: dict[str, str]  # incident id -> group
    distractors: dict[str, list[int]] = field(default_factory=dict)  # incident id -> record seqs


def _ts(rng: random.Random, anchor: datetime, seconds: tuple[float, float], sign: int) -> datetime:
    ms = round(rng.uniform(*seconds) * 1000)
    return anchor + sign * timedelta(milliseconds=ms)


def _is_anomaly(r: _Rec) -> bool:
    return r.level in ("WARN", "ERROR") if r.kind == "log" else r.etype == "Warning"


def _moved(r: _Rec, ts: datetime, *, all_ids: bool = False) -> _Rec:
    """The same record at another time; `all_ids` also restores omitted resource ids."""
    if r.kind == "event":
        return replace(r, ts=ts)
    if all_ids:
        dropped: set[str] = set()
    else:
        present = r.resources.model_dump()
        dropped = {
            k for k, name in (("ns", "namespace"), ("pod", "pod"),
                              ("asid", "autoscaler_id"), ("wf", "workflow_id"))
            if present[name] is None
        }
        if r.level is None:
            dropped.add("level")
    raw, shown, resources = render_log(
        r.source, ts, r.ts_fmt, r.step_level, r.template, r.values, dropped
    )
    return replace(r, ts=ts, raw=raw, level=shown, resources=resources)


def _distractor(
    rng: random.Random, seq: int, before: _Rec, ctx: dict, fault: str
) -> _Rec:
    source = before.source if before.source in DISTRACTORS else "job_template"
    template = rng.choice([t for t, mistaken in DISTRACTORS[source] if mistaken != fault])
    ts = _ts(rng, before.ts, DISTRACTOR_LEAD_S, -1)
    fmt = SOURCE_FORMATS[source][0]
    raw, level, resources = render_log(source, ts, fmt, "WARN", template, ctx, set())
    return _Rec(
        seq=seq, kind="log", ts=ts, incident_id=None, role="noise",
        event_type="noise_distractor", failure_reason=None, source=source, raw=raw,
        level=level, resources=resources, template=template, values=ctx, ts_fmt=fmt,
        step_level="WARN",
    )


def make_hard(
    records: list[_Rec], ctxs: dict[str, dict], specs: dict[str, FaultSpec], seed: int,
    seq: itertools.count,
) -> HardData:
    rng = random.Random(f"hard-{seed}")
    by_incident: dict[str, list[_Rec]] = {iid: [] for iid in specs}
    out = [r for r in records if r.incident_id is None]
    for r in records:
        if r.incident_id is not None:
            by_incident[r.incident_id].append(r)

    # sorted by fault type, then dealt round-robin: equal groups, spread over fault types
    faults = sorted((i for i in specs if specs[i].root_component), key=lambda i: (specs[i].name, i))
    variants = {iid: GROUPS[n % len(GROUPS)] for n, iid in enumerate(faults)}
    noise = [i for i in specs if not specs[i].root_component]
    variants.update({iid: "distractor" if n % 2 == 0 else "plain" for n, iid in enumerate(noise)})

    result = HardData(records=out, variants=variants)

    def add_distractor(iid: str, before: _Rec) -> _Rec:
        extra = _distractor(rng, next(seq), before, ctxs[iid], specs[iid].name)
        out.append(extra)
        result.distractors[iid] = [extra.seq]
        return extra

    for iid, mine in by_incident.items():
        mine.sort(key=lambda r: (r.ts, r.seq))
        group = variants[iid]
        roots = [r for r in mine if r.role == "root"]
        rest = [r for r in mine if r.role != "root"]
        if group == "distractor":
            add_distractor(iid, (roots or mine)[0])
        elif group == "symptom_first":
            first = next(r for r in rest if _is_anomaly(r))
            delay = _ts(rng, first.ts, LATE_ROOT_S, +1) - roots[0].ts
            if delay > timedelta(0):
                roots = [_moved(r, r.ts + delay) for r in roots]
        elif group == "lookback":
            extra = add_distractor(iid, next(r for r in rest if _is_anomaly(r)))
            early = _ts(rng, min(extra.ts, rest[0].ts), LOOKBACK_S, -1)
            roots = [_moved(rng.choice(roots), early, all_ids=True)]
        out += roots + rest
    return result
