from datetime import UTC, datetime, timedelta

import pytest

from incident_agent.config import GenConfig, WindowConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.window_eval import evaluate_windows
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows
from incident_agent.schemas import Record, ResourceIds

T0 = datetime(2025, 3, 1, 8, 0, tzinfo=UTC)
_n = iter(range(10_000))


def rec(sec, level="WARN", kind="log", **res):
    return Record(
        rec_id=f"R{next(_n):04d}", kind=kind, timestamp=T0 + timedelta(seconds=sec),
        source="autoscaler", level=level, resources=ResourceIds(**res), text=f"t={sec}",
    )


def ids(w):
    return {r.rec_id for r in w.records}


def test_two_separated_clusters_make_two_windows():
    a = [rec(0, pod="p1"), rec(30, pod="p1"), rec(60, pod="p1")]
    b = [rec(3600, pod="p2"), rec(3630, pod="p2"), rec(3660, pod="p2")]
    ws = build_windows(a + b)
    assert [ids(w) for w in ws] == [{r.rec_id for r in a}, {r.rec_id for r in b}]
    assert ws[0].window_id == "W-001" and ws[1].window_id == "W-002"


def test_shared_strong_id_links_over_longer_gap_than_namespace_only():
    strong = [rec(0, pod="p1"), rec(120, pod="p1")]  # 120s apart, same pod
    assert len(build_windows(strong)) == 1
    weak = [rec(0, namespace="n1"), rec(120, namespace="n1"), rec(240, namespace="n1")]
    assert build_windows(weak) == []  # 120s > gap_close_seconds, never linked


def test_conflicting_strong_ids_do_not_link():
    seeds = [
        rec(0, pod="p1", namespace="n"), rec(10, pod="p1", namespace="n"),
        rec(5, pod="p2", namespace="n"), rec(15, pod="p2", namespace="n"),
    ]
    ws = build_windows(seeds)
    assert len(ws) == 2
    assert {tuple(sorted(w.keys["pod"])) for w in ws} == {("p1",), ("p2",)}


def test_info_traffic_never_starts_or_extends_a_window():
    quiet = [rec(t, level="INFO", namespace="n") for t in range(0, 600, 10)]
    assert build_windows(quiet) == []
    seeds = [rec(300, pod="p"), rec(320, pod="p")]
    (w,) = build_windows(quiet + seeds)
    assert w.n_seeds == 2
    # only INFO within the context pad (60s) is pulled in; the other 5 minutes stay out
    assert w.start >= T0 + timedelta(seconds=240) and w.end <= T0 + timedelta(seconds=380)


def test_context_attachment_rules():
    seeds = [rec(100, pod="p", namespace="n"), rec(110, pod="p", namespace="n")]
    same_pod = rec(150, level="INFO", pod="p")
    same_ns = rec(120, level="INFO", namespace="n")
    keyless = rec(130, level="INFO")
    other_pod = rec(125, level="INFO", pod="other")
    other_ns = rec(126, level="INFO", namespace="elsewhere")
    too_far = rec(110 + 61, level="INFO")
    (w,) = build_windows(
        seeds + [same_pod, same_ns, keyless, other_pod, other_ns, too_far]
    )
    assert ids(w) == {r.rec_id for r in (*seeds, same_pod, same_ns, keyless)}
    assert w.end == same_pod.timestamp  # context widens start/end of records, not the cluster


def test_namespace_only_clusters_need_more_seeds():
    two = [rec(0, namespace="n"), rec(20, namespace="n")]
    assert build_windows(two) == []
    three = two + [rec(40, namespace="n")]
    assert len(build_windows(three)) == 1
    with_event = [rec(0, namespace="n", pod="p", kind="event"), rec(20, namespace="n", pod="x")]
    assert len(build_windows(with_event)) == 0  # conflicting pods
    event_pair = [rec(0, namespace="n", kind="event"), rec(20, namespace="n")]
    assert len(build_windows(event_pair)) == 1  # a K8s event corroborates


def test_fragments_with_disjoint_id_kinds_are_merged_when_compatible():
    pod_fragment = [rec(0, pod="p", namespace="n"), rec(20, pod="p", namespace="n")]
    asid_fragment = [rec(40, autoscaler_id="a"), rec(60, autoscaler_id="a")]
    (w,) = build_windows(pod_fragment + asid_fragment)
    assert len(w.records) == 4
    other_ns = [
        rec(40, autoscaler_id="a", namespace="m"),
        rec(60, autoscaler_id="a", namespace="m"),
    ]
    assert len(build_windows(pod_fragment + other_ns)) == 2  # both name namespaces, disjoint


def test_config_is_respected():
    seeds = [rec(0, pod="p"), rec(100, pod="p")]
    assert len(build_windows(seeds, WindowConfig(gap_strong_seconds=150))) == 1
    assert len(build_windows(seeds, WindowConfig(gap_strong_seconds=50))) == 0
    assert len(build_windows(seeds, WindowConfig(min_seeds=3))) == 0


@pytest.fixture(scope="module")
def sweep():
    """Ground-truth evaluation over 10 seeds (deterministic)."""
    evals = []
    for seed in range(1, 11):
        src = SyntheticDataSource(GenConfig(seed=seed))
        records, _ = load_records(src)
        evals.append(evaluate_windows(build_windows(records), src.ground_truth()))
    return evals


def test_windows_recover_fault_incidents(sweep):
    fault = [m for e in sweep for m in e.matches if not m.is_noise_only]
    found = sum(m.coverage >= 0.9 for m in fault) / len(fault)
    mean_cov = sum(m.coverage for m in fault) / len(fault)
    assert found >= 0.95, found
    assert mean_cov >= 0.98, mean_cov
    assert sum(m.n_windows > 1 for m in fault) / len(fault) <= 0.03


def test_windows_do_not_merge_incidents_or_invent_many_windows(sweep):
    assert all(not e.merged_windows for e in sweep)
    assert sum(len(e.spurious_windows) for e in sweep) <= 2
    purity = [p for e in sweep for w, p in e.window_purity.items() if w not in e.spurious_windows]
    # Keyless unrelated lines legitimately land inside small (noise-only) windows.
    assert sum(purity) / len(purity) >= 0.85
    assert min(purity) >= 0.4, min(purity)


def test_noise_only_incidents_are_mostly_found(sweep):
    # Some have too few linkable lines (ids dropped) to clear the window threshold;
    # that limitation is accepted and reported rather than hidden.
    noise = [m for e in sweep for m in e.matches if m.is_noise_only]
    found = sum(m.coverage >= 0.9 for m in noise) / len(noise)
    assert found >= 0.6, found


def test_default_dataset_window_summary_mentions_every_metric():
    src = SyntheticDataSource()
    records, _ = load_records(src)
    text = evaluate_windows(build_windows(records), src.ground_truth()).summary()
    for key in ("windows:", "fault incidents found", "noise-only", "fragmented", "merged",
                "spurious", "unrelated"):
        assert key in text
