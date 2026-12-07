from datetime import UTC, datetime, timedelta

import pytest

from incident_agent.eval.extraction_eval import evaluate_extraction
from incident_agent.mapping.taxonomy import load_taxonomy, normalize_text
from incident_agent.schemas import ExtractedLine, LineLabel, ResourceIds

TAX = load_taxonomy("config/taxonomy.yaml")
T0 = datetime(2025, 3, 1, 8, 0, tzinfo=UTC)


def ext(i="L1", et="x", fr=None, ts="2025-03-01T08:00:00Z", level="ERROR", **res):
    base = dict(namespace=None, pod=None, autoscaler_id=None, workflow_id=None)
    return ExtractedLine(line_id=i, timestamp=ts, level=level, event_type=et, failure_reason=fr,
                         **{**base, **res})


def lab(i="L1", et="noise", fr=None, level="ERROR", **res):
    return LineLabel(line_id=i, timestamp=T0, component="autoscaler", level=level, event_type=et,
                     failure_reason=fr, resources=ResourceIds(**res))


def test_normalize_text():
    assert normalize_text("OOMKilled") == "oom killed"
    assert normalize_text("pod_oom_killed") == "pod oom killed"


@pytest.mark.parametrize("et,fr,want", [
    ("pod_oom_killed", "oom", "oom_killed"),
    ("container_terminated", "memory_limit_exceeded", "oom_killed"),
    ("scale_up_failed", "max_nodes_reached", "autoscaler_scaleup_failed"),
    ("status_mismatch", "pod_crash_loop_backoff", "sync_mismatch"),
    ("status_sync_check_failed", "config_not_converged", "sync_mismatch"),
    ("status_sync_stale_cache_evicted", None, "noise"),  # no failure reason: not a failure
    ("workflow_task_retry", "transient_failure", "benign_retry"),
    ("workflow_task_retry", "waiting_for_nodes", "workflow_retry"),
    ("activity_task_failed", "pod_exited_nonzero", "workflow_activity_failed"),
    ("activity_task_completed", None, "noise"),
    ("totally_unknown_thing", None, "noise"),
    ("k8s_oom_killed", "oom_killed", "oom_killed"),
    ("k8s_back_off", "back_off", "pod_backoff"),
    ("job_not_started", "job_not_started", "sync_stuck"),  # was pod_started
    ("status_sync_stuck", "job_not_started", "sync_stuck"),
    ("pod_not_started", "never_started", "sync_stuck"),
    ("pod_started", None, "pod_started"),
    ("container_started", None, "pod_started"),
])
def test_event_type_mapping(et, fr, want):
    assert TAX.event_type(et, fr)[0] == want


def test_not_started_is_never_pod_started():
    for et, fr in [("job_not_started", "job_not_started"), ("job_start_delayed", "not_started"),
                   ("x", "never_started"), ("pod_not_started", None)]:
        assert TAX.event_type(et, fr)[0] != "pod_started"


def test_unmatched_event_type_is_flagged():
    assert TAX.event_type("totally_unknown_thing", None) == ("noise", False)
    assert TAX.event_type("daily_summary", None)[1] is False


@pytest.mark.parametrize("raw,want,cat", [
    ("memory_limit_exceeded", "memory_limit_exceeded", "resource_exhaustion"),
    ("activity_start_to_close_timeout", "activity_start_to_close_timeout", "timeout"),
    ("heartbeat_timeout", "activity_timeout", "timeout"),
    ("pod_crash_loop_backoff", "pod_crash_loop", "workload_failure"),
    ("schema_violation", "invalid_configuration", "config_error"),
    ("max_nodes_reached", "insufficient_capacity", "capacity_exhaustion"),
])
def test_failure_reason_mapping(raw, want, cat):
    got, ok = TAX.failure_reason(raw)
    assert (got, ok) == (want, True) and TAX.category(got) == cat


def test_unmapped_reason_and_none():
    assert TAX.failure_reason("cosmic_rays") == ("unmapped", False)
    assert TAX.category("unmapped") == "other"
    assert TAX.failure_reason(None) == (None, True) and TAX.category(None) is None


def test_every_taxonomy_regex_compiles_and_ids_unique():
    import re
    for r in TAX.event_types:
        [re.compile(p) for p in r.match + r.reason_match]
    ids = [r.id for r in TAX.failure_reasons]
    assert len(ids) == len(set(ids))


def test_perfect_extraction_scores_one():
    pod = "jt-a-12345678-abcde"
    labels = [lab("L1", "oom_killed", "memory_limit_exceeded", namespace="ml", pod=pod),
              lab("L2", "noise_red_herring", level="INFO")]
    out = [ext("L1", "pod_oom_killed", "oom", namespace="ml", pod=pod),
           ext("L2", "heartbeat", None, level="INFO")]
    ev = evaluate_extraction(out, labels, {}, TAX)
    assert ev.n_scored == 2 and ev.n_missing == 0 and not ev.mismatches
    for f, s in ev.scores.items():
        if s.tp + s.fp + s.fn:
            assert s.f1 == pytest.approx(1.0), f


def test_wrong_value_counts_as_fp_and_fn_and_hallucination_as_fp():
    labels = [lab("L1", namespace="ml", pod=None, workflow_id="wf-aaaaaaaa"), lab("L2")]
    out = [ext("L1", namespace="other", pod="jt-x", workflow_id=None), ext("L2")]
    ev = evaluate_extraction(out, labels, {"L1": "raw text"}, TAX)
    ns = ev.scores["namespace"]
    assert (ns.tp, ns.fp, ns.fn) == (0, 1, 1)
    pod = ev.scores["pod"]  # hallucinated pod where truth is absent
    assert (pod.tp, pod.fp, pod.fn) == (0, 1, 0)
    wf = ev.scores["workflow_id"]  # missed id
    assert (wf.tp, wf.fp, wf.fn) == (0, 0, 1)
    m = [x for x in ev.mismatches if x.field == "namespace"][0]
    assert m.raw == "raw text" and m.predicted == "other" and m.truth == "ml"


def test_timestamp_tolerance_and_missing_lines():
    labels = [lab("L1"), lab("L2"), lab("L3")]
    near = (T0 + timedelta(seconds=0.4)).isoformat().replace("+00:00", "Z")
    far = (T0 + timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    ev = evaluate_extraction([ext("L1", ts=near), ext("L2", ts=far), ext("E1", ts=far)],
                             labels, {}, TAX)
    assert ev.scores["timestamp"].tp == 1 and ev.scores["timestamp"].fp == 1
    assert ev.n_scored == 2 and ev.n_missing == 1  # L3 never extracted; E1 has no label


def test_unmapped_labels_are_reported():
    ev = evaluate_extraction([ext("L1", "daily_summary", "cosmic_rays")], [lab("L1")], {}, TAX)
    assert ev.unmapped_event_types == {"daily_summary": 1}
    assert ev.unmapped_failure_reasons == {"cosmic_rays": 1}


def test_in_scope_excludes_outside_lines_and_counts_lost_lines_as_misses():
    labels = [lab("L1", namespace="ml"), lab("L2", namespace="ml"), lab("L3", namespace="ml")]
    ev = evaluate_extraction([ext("L1", namespace="ml")], labels, {}, TAX, {"L1", "L2", "E1"})
    assert (ev.n_scored, ev.n_missing, ev.n_out_of_scope) == (1, 1, 1)
    ns = ev.scores["namespace"]  # L2 was in a window but lost; L3 was never sent
    assert (ns.tp, ns.fp, ns.fn, ns.n) == (1, 0, 1, 2)
    ts = ev.scores["timestamp"]
    assert (ts.tp, ts.fn, ts.n) == (1, 1, 2)
