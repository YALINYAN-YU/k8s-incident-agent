import json
import re
from collections import Counter

import pytest

from incident_agent.config import GenConfig
from incident_agent.datagen.faults import FAULTS, NOISE_FAULTS
from incident_agent.datagen.generate import (
    _FRAMES,  # noqa: PLC2701
    _ctx,
    generate,
    render,
)


@pytest.fixture(scope="module")
def data():
    return generate(GenConfig())


def test_scale_and_fault_mix(data):
    incs = data.truth.incidents
    assert len(incs) == 20
    assert sum(i.is_noise_only for i in incs) == 4
    assert len({i.fault_type for i in incs if not i.is_noise_only}) == 5
    for i in incs:
        assert (i.root_cause_component is None) == i.is_noise_only
        assert (i.evidence_ids == []) == i.is_noise_only


def test_scale_is_configurable():
    d = generate(GenConfig(num_incidents=6, num_fault_types=2, noise_incident_fraction=0.5))
    incs = d.truth.incidents
    assert len(incs) == 6
    assert sum(i.is_noise_only for i in incs) == 3
    assert len({i.fault_type for i in incs if not i.is_noise_only}) <= 2
    with pytest.raises(ValueError):
        generate(GenConfig(num_fault_types=len(FAULTS) + 1))


def test_deterministic_by_seed():
    a, b = generate(GenConfig(seed=7)), generate(GenConfig(seed=7))
    c = generate(GenConfig(seed=8))
    assert [x.raw for x in a.logs] == [x.raw for x in b.logs]
    assert [x.raw for x in a.logs] != [x.raw for x in c.logs]


def test_ids_unique_and_ground_truth_references_resolve(data):
    log_ids = {x.line_id for x in data.logs}
    ev_ids = {x.event_id for x in data.events}
    assert len(log_ids) == len(data.logs) and len(ev_ids) == len(data.events)
    assert {lb.line_id for lb in data.truth.labels} == log_ids
    for inc in data.truth.incidents:
        for ref in inc.evidence_ids + inc.symptom_ids:
            assert ref in log_ids | ev_ids


def test_cascades_have_more_symptoms_than_root_lines(data):
    for inc in data.truth.incidents:
        if not inc.is_noise_only:
            assert len(inc.symptom_ids) > len(inc.evidence_ids) >= 1


def test_incident_windows_do_not_overlap_and_are_separated(data):
    incs = sorted(data.truth.incidents, key=lambda i: i.start)
    for a, b in zip(incs, incs[1:], strict=False):
        assert (b.start - a.end).total_seconds() >= 30 * 60


def test_multiple_timestamp_formats_per_source(data):
    shapes = {
        "iso_z": re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z"),
        "iso_offset": re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}-08:00"),
        "slash": re.compile(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d"),
        "epoch": re.compile(r"^\d{10} "),
        "dmy": re.compile(r"\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d \+0000"),
        "naive": re.compile(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\]"),
    }
    seen = {src: set() for src in ("autoscaler", "job_template", "temporal", "status_sync")}
    for x in data.logs:
        for name, rx in shapes.items():
            if rx.search(x.raw):
                seen[x.source].add(name)
    assert all(len(v) >= 2 for v in seen.values()), seen


def test_every_log_line_has_a_timestamp(data):
    any_ts = re.compile(r"\d{4}[-/]\d\d[-/]\d\d|^\d{10} |\d\d/[A-Z][a-z]{2}/\d{4}")
    assert all(any_ts.search(x.raw) for x in data.logs)


def test_temporal_lines_are_valid_json(data):
    temporal = [x for x in data.logs if x.source == "temporal"]
    assert temporal
    for x in temporal:
        json.loads(x.raw)


def test_missing_fields_are_reflected_in_labels(data):
    by_id = {x.line_id: x for x in data.logs}
    missing = present = 0
    for lb in data.truth.labels:
        raw = by_id[lb.line_id].raw
        for value in (lb.resources.pod, lb.resources.autoscaler_id, lb.resources.workflow_id):
            if value:
                assert value in raw  # label never claims an id the text lacks
                present += 1
        if lb.level is None:
            missing += 1
    assert present > 0
    assert missing > 0  # status_sync lines sometimes omit the level
    # some incident lines omit ids that the incident itself has
    inc_labels = [lb for lb in data.truth.labels if lb.incident_id]
    assert any(lb.resources.pod is None for lb in inc_labels)
    assert any(lb.resources.autoscaler_id is None for lb in inc_labels)


def test_unrelated_noise_and_red_herrings_present(data):
    roles = Counter(lb.role for lb in data.truth.labels)
    assert roles["noise"] > roles["root"]
    herrings = [x for x, lb in zip(data.logs, data.truth.labels, strict=True)
                if lb.event_type == "noise_red_herring"]
    assert herrings
    assert any(re.search(r"error|timeout|mismatch|failure", x.raw, re.I) for x in herrings)


def test_phrasing_varies_within_a_fault_type(data):
    labels = {lb.line_id: lb for lb in data.truth.labels}
    msgs = set()
    for x in data.logs:
        lb = labels[x.line_id]
        if lb.event_type == "oom_killed" and lb.component == "job_template":
            msgs.add(re.sub(r"jt-\S+|\d+(Mi|Gi)", "", x.raw.split(": ", 1)[-1]))
    assert len(msgs) >= 2


def test_catalog_templates_render_and_have_phrasing_variety():
    import random

    ctx = _ctx(random.Random(0))
    for spec in (*FAULTS, *NOISE_FAULTS):
        for step in spec.steps:
            assert len(step.templates) >= 3, (spec.name, step.event_type)
            for t in step.templates:
                if step.source == "k8s":
                    render(t, ctx, set())
                else:
                    frame = _FRAMES[step.source].replace("{msg}", t)
                    vals = {**ctx, "ts": "T", "level": "ERROR", "level_lc": "error"}
                    render(frame, vals, set())


def test_render_optional_segments_and_presence():
    vals = {"pod": "p1", "ns": "n1"}
    text, present = render("x[[ pod={pod}]] y {ns}", vals, set())
    assert text == "x pod=p1 y n1" and present == {"pod", "ns"}
    text, present = render("x[[ pod={pod}]] y {ns}", vals, {"pod", "ns"})
    assert text == "x y <unknown>" and present == set()


def test_events_are_structured_and_cover_expected_reasons(data):
    reasons = {e.reason for e in data.events}
    assert {"OOMKilled", "FailedScheduling", "BackOff", "FailedMount", "Unhealthy"} <= reasons
    assert all(e.involved_name and e.namespace for e in data.events)


def test_manifest_flags_synthetic(data):
    assert data.manifest["synthetic"] is True
    assert data.manifest["counts"]["incidents"] == 20
