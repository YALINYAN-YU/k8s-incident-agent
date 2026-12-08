"""Seeded synthetic data generator with ground-truth labels."""

from __future__ import annotations

import itertools
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from incident_agent.config import GenConfig
from incident_agent.datagen.faults import FAULTS, NOISE_FAULTS, FaultSpec, Step
from incident_agent.datagen.noise import BACKGROUND, K8S_BACKGROUND, RED_HERRINGS
from incident_agent.datagen.timefmt import SOURCE_FORMATS, format_ts
from incident_agent.schemas import (
    GroundTruth,
    IncidentTruth,
    K8sEvent,
    LineLabel,
    LogRecord,
    ResourceIds,
)

_OPT = re.compile(r"\[\[(.*?)\]\]")
_PH = re.compile(r"\{([a-z_0-9]+)\}")
_UNKNOWN = "<unknown>"
_DROPPABLE = ("ns", "pod", "asid", "wf")  # resource ids that may be omitted from a line
_FIELD_OF = {
    "ns": "namespace",
    "pod": "pod",
    "asid": "autoscaler_id",
    "wf": "workflow_id",
}

# One frame per source. {msg} is replaced by the (already chosen) message template first,
# so optional segments in either part are handled by a single render pass.
_FRAMES: dict[str, str] = {
    "autoscaler": "{ts} {level} controller.autoscaler[[ autoscaler_id={asid}]][[ ns={ns}]] {msg}",
    "job_template": "{ts} [{level}] jobtemplate-reconciler[[ ns={ns}]]: {msg}",
    "temporal": (
        '{"ts":"{ts}","level":"{level_lc}","logger":"temporal.worker"'
        '[[,"namespace":"{ns}"]][[,"workflow_id":"{wf}"]],"msg":"{msg}"}'
    ),
    "status_sync": "[{ts}][[ {level}]] status-sync-checker:[[ autoscaler={asid}]] {msg}",
}

_WORDS = ("etl", "ingest", "train", "report", "index", "backup", "sync", "render")
_NAMESPACES = ("team-alpha", "team-beta", "data-platform", "ml-jobs", "batch", "infra-system")
_CFG_KEYS = ("scaleDownDelay", "maxNodes", "minNodes", "targetUtilization", "cooldownSeconds")


def render(template: str, values: dict, dropped: set[str]) -> tuple[str, set[str]]:
    """Render a template. Returns (text, fields that actually appear in the text).

    Optional `[[...]]` segments vanish if any field in them is dropped; a dropped field
    outside an optional segment becomes "<unknown>". Presence of `level`/`level_lc`
    is reported as "level".
    """

    def opt(m: re.Match) -> str:
        return "" if set(_PH.findall(m.group(1))) & dropped else m.group(1)

    text = _OPT.sub(opt, template)
    present: set[str] = set()

    def ph(m: re.Match) -> str:
        name = m.group(1)
        if name in dropped:
            return _UNKNOWN
        if name in _DROPPABLE:
            present.add(name)
        elif name in ("level", "level_lc"):
            present.add("level")
        return str(values[name])

    return _PH.sub(ph, text), present


def _hex(rng: random.Random, n: int) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(n))


def _ctx(rng: random.Random) -> dict:
    word = rng.choice(_WORDS)
    minor = rng.randint(28, 31)
    return {
        "ns": rng.choice(_NAMESPACES),
        "pod": f"jt-{word}-{_hex(rng, 8)}-{_hex(rng, 5)}",
        "asid": f"as-{_hex(rng, 6)}",
        "wf": f"wf-{_hex(rng, 8)}",
        "node": f"ip-10-0-{rng.randint(0, 255)}-{rng.randint(1, 254)}.ec2.internal",
        "pvc": f"data-{word}-{rng.randint(0, 9)}",
        "mem": rng.choice(["512Mi", "1Gi", "2Gi", "4Gi"]),
        "cpu": rng.choice([2, 4, 8, 16]),
        "nodes": rng.randint(6, 40),
        "cfgkey": rng.choice(_CFG_KEYS),
        "rev": rng.randint(10, 99),
        "podip": f"10.0.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
        "minor": minor,
        "minor_old": minor - 1,
        "tmpl": f"{word}-template",
        "ms": rng.randint(5, 900),
        "n": rng.randint(1, 40),
        "attempt": 1,
        "pending": rng.randint(60, 900),
        "backoff": rng.choice([5, 10, 20, 40]),
    }


def _ms(ts: datetime) -> datetime:
    return ts.replace(microsecond=(ts.microsecond // 1000) * 1000)


@dataclass
class _Rec:
    seq: int
    kind: str  # "log" | "event"
    ts: datetime
    incident_id: str | None
    role: str
    event_type: str
    failure_reason: str | None
    # log fields
    source: str = ""
    raw: str = ""
    level: str | None = None
    resources: ResourceIds = field(default_factory=ResourceIds)
    template: str = ""  # with `values` and `ts_fmt`, lets the hard variant re-render a line
    values: dict = field(default_factory=dict)
    ts_fmt: str = ""
    step_level: str = ""  # level asked for; `level` is None when the line omits it
    # event fields
    namespace: str = ""
    involved_name: str = ""
    etype: str = "Warning"
    reason: str = ""
    message: str = ""


def _resources(values: dict, present: set[str]) -> ResourceIds:
    return ResourceIds(**{_FIELD_OF[k]: values[k] for k in _DROPPABLE if k in present})


def render_log(
    source: str, ts: datetime, fmt: str, level: str, template: str, values: dict,
    dropped: set[str],
) -> tuple[str, str | None, ResourceIds]:
    """Return (raw line, level as it appears or None, resource ids that appear)."""
    vals = {**values, "ts": format_ts(ts, fmt), "level": level, "level_lc": level.lower()}
    raw, present = render(_FRAMES[source].replace("{msg}", template), vals, dropped)
    return raw, level if "level" in present else None, _resources(values, present)


class _Generator:
    def __init__(self, cfg: GenConfig):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.seq = itertools.count()

    # ---- record construction -------------------------------------------------

    def _log(
        self, source: str, ts: datetime, level: str, template: str, values: dict,
        incident_id: str | None, role: str, event_type: str, reason: str | None,
    ) -> _Rec:
        rng, cfg = self.rng, self.cfg
        dropped = {f for f in _DROPPABLE if rng.random() < cfg.missing_field_rate}
        if source == "status_sync" and rng.random() < cfg.missing_field_rate:
            dropped.add("level")
        primary, secondary = SOURCE_FORMATS[source]
        fmt = secondary if rng.random() < cfg.alt_timestamp_rate else primary
        raw, shown, resources = render_log(source, ts, fmt, level, template, values, dropped)
        return _Rec(
            seq=next(self.seq), kind="log", ts=ts, incident_id=incident_id, role=role,
            event_type=event_type, failure_reason=reason, source=source, raw=raw,
            level=shown, resources=resources, template=template, values=values, ts_fmt=fmt,
            step_level=level,
        )

    def _event(
        self, ts: datetime, reason: str, etype: str, template: str, values: dict,
        incident_id: str | None, role: str, event_type: str, failure_reason: str | None,
    ) -> _Rec:
        message, _ = render(template, values, set())
        return _Rec(
            seq=next(self.seq), kind="event", ts=ts, incident_id=incident_id, role=role,
            event_type=event_type, failure_reason=failure_reason, namespace=values["ns"],
            involved_name=values["pod"], etype=etype, reason=reason, message=message,
        )

    def _step_recs(self, step: Step, start: datetime, ctx: dict, incident_id: str) -> list[_Rec]:
        rng = self.rng
        out: list[_Rec] = []
        offset = rng.uniform(*step.offset)
        for r in range(rng.randint(*step.repeat)):
            if r:
                offset += rng.uniform(*step.interval)
            ts = _ms(start + timedelta(seconds=offset))
            values = {
                **ctx,
                "attempt": r + 1,
                "pending": rng.randint(60, 900),
                "backoff": rng.choice([5, 10, 20, 40]),
            }
            template = rng.choice(step.templates)
            if step.source == "k8s":
                assert step.k8s_reason
                out.append(self._event(
                    ts, step.k8s_reason, step.k8s_type, template, values,
                    incident_id, step.role, step.event_type, step.failure_reason,
                ))
            else:
                out.append(self._log(
                    step.source, ts, step.level, template, values,
                    incident_id, step.role, step.event_type, step.failure_reason,
                ))
        return out

    def _background(self, begin: datetime, end: datetime) -> list[_Rec]:
        rng, cfg = self.rng, self.cfg
        out: list[_Rec] = []
        span = (end - begin).total_seconds()

        def times(rate_per_min: float):
            t = 0.0
            while rate_per_min > 0:
                t += rng.expovariate(rate_per_min / 60)
                if t > span:
                    return
                yield _ms(begin + timedelta(seconds=t))

        for source in BACKGROUND:
            for ts in times(cfg.background_logs_per_min):
                pool = (
                    RED_HERRINGS[source] if rng.random() < cfg.red_herring_fraction
                    else BACKGROUND[source]
                )
                level, template = rng.choice(pool)
                red = pool is RED_HERRINGS[source]
                out.append(self._log(
                    source, ts, level, template, _ctx(rng), None, "noise",
                    "noise_red_herring" if red else "noise", None,
                ))
        for ts in times(cfg.background_events_per_min):
            reason, template = rng.choice(K8S_BACKGROUND)
            out.append(self._event(
                ts, reason, "Normal", template, _ctx(rng), None, "noise", "noise", None,
            ))
        return out

    # ---- top level -----------------------------------------------------------

    def run(self) -> GeneratedData:
        cfg, rng = self.cfg, self.rng
        if cfg.num_fault_types > len(FAULTS):
            raise ValueError(
                f"num_fault_types={cfg.num_fault_types} exceeds catalog size {len(FAULTS)}"
            )
        if cfg.max_gap_minutes < cfg.min_gap_minutes:
            raise ValueError("max_gap_minutes must be >= min_gap_minutes")

        types = FAULTS[: cfg.num_fault_types]
        n_noise = round(cfg.num_incidents * cfg.noise_incident_fraction)
        n_fault = cfg.num_incidents - n_noise
        plan: list[FaultSpec] = [types[i % len(types)] for i in range(n_fault)]
        plan += [NOISE_FAULTS[i % len(NOISE_FAULTS)] for i in range(n_noise)]
        rng.shuffle(plan)

        recs: list[_Rec] = []
        ctxs: dict[str, dict] = {}
        specs: dict[str, FaultSpec] = {}
        t = cfg.start
        begin = t
        for i, spec in enumerate(plan, start=1):
            iid = f"INC-{i:03d}"
            t += timedelta(minutes=rng.uniform(cfg.min_gap_minutes, cfg.max_gap_minutes))
            ctx = _ctx(rng)
            ctxs[iid], specs[iid] = ctx, spec
            inc = [r for step in spec.steps for r in self._step_recs(step, t, ctx, iid)]
            recs += inc
            t = max(r.ts for r in inc)
        recs += self._background(begin, t + timedelta(minutes=10))

        hard = None
        if cfg.difficulty == "hard":
            from incident_agent.datagen.hard import make_hard  # imports from this module

            hard = make_hard(recs, ctxs, specs, cfg.seed, self.seq)
            recs = hard.records

        recs.sort(key=lambda r: (r.ts, r.seq))
        return self._finalize(recs, ctxs, specs, hard)

    def _finalize(
        self, recs: list[_Rec], ctxs: dict[str, dict], specs: dict[str, FaultSpec], hard=None
    ) -> GeneratedData:
        logs: list[LogRecord] = []
        events: list[K8sEvent] = []
        labels: list[LineLabel] = []
        ids: dict[int, str] = {}
        for r in recs:
            if r.kind == "log":
                rid = f"L{len(logs):06d}"
                logs.append(LogRecord(line_id=rid, source=r.source, raw=r.raw))
                labels.append(LineLabel(
                    line_id=rid, timestamp=r.ts, component=r.source, level=r.level,
                    event_type=r.event_type, failure_reason=r.failure_reason,
                    resources=r.resources, incident_id=r.incident_id, role=r.role,
                ))
            else:
                rid = f"E{len(events):05d}"
                events.append(K8sEvent(
                    event_id=rid, timestamp=r.ts, namespace=r.namespace,
                    involved_kind="Pod", involved_name=r.involved_name, type=r.etype,
                    reason=r.reason, message=r.message,
                ))
            ids[r.seq] = rid

        incidents: list[IncidentTruth] = []
        for iid, spec in specs.items():
            mine = [r for r in recs if r.incident_id == iid]
            ctx = ctxs[iid]
            incidents.append(IncidentTruth(
                incident_id=iid,
                fault_type=spec.name,
                is_noise_only=spec.root_component is None,
                root_cause_component=spec.root_component,
                root_cause_category=spec.root_category,
                start=min(r.ts for r in mine),
                end=max(r.ts for r in mine),
                resources=ResourceIds(
                    namespace=ctx["ns"], pod=ctx["pod"],
                    autoscaler_id=ctx["asid"], workflow_id=ctx["wf"],
                ),
                evidence_ids=[ids[r.seq] for r in mine if r.role == "root"],
                symptom_ids=[ids[r.seq] for r in mine if r.role != "root"],
                variant=hard.variants[iid] if hard else None,
                distractor_ids=[ids[s] for s in hard.distractors.get(iid, [])] if hard else [],
            ))

        manifest = {
            "synthetic": True,
            "note": "Entirely synthetic data produced by incident_agent.datagen; "
            "no real logs or company data.",
            "seed": self.cfg.seed,
            "config": self.cfg.model_dump(mode="json"),
            "counts": {
                "logs": len(logs), "events": len(events), "incidents": len(incidents),
                "noise_only_incidents": sum(i.is_noise_only for i in incidents),
            },
        }
        return GeneratedData(
            logs=logs, events=events,
            truth=GroundTruth(incidents=incidents, labels=labels), manifest=manifest,
        )


@dataclass
class GeneratedData:
    logs: list[LogRecord]
    events: list[K8sEvent]
    truth: GroundTruth
    manifest: dict


def generate(cfg: GenConfig) -> GeneratedData:
    return _Generator(cfg).run()
