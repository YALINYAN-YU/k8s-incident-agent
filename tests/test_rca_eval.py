import pytest

from incident_agent.agent.baseline import BASELINES, classify, earliest_baseline, rule_baseline
from incident_agent.agent.schemas import RCAReport, RootCause, RunRecord
from incident_agent.config import GenConfig, WindowConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.rca_eval import score, table, window_truth
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows
from incident_agent.mapping.taxonomy import MappedLine


@pytest.fixture(scope="module")
def data():
    source = SyntheticDataSource(GenConfig())
    records, _ = load_records(source)
    return build_windows(records, WindowConfig()), source.ground_truth()


def _mapped(line_id, event_type="noise", reason=None):
    return MappedLine(line_id=line_id, event_type=event_type, failure_reason=reason,
                      failure_category=None, event_type_matched=True,
                      failure_reason_matched=True)


def _run(wid, cause, evidence=()):
    report = RCAReport(root_cause=cause, evidence=list(evidence), confidence="low", rationale="")
    return RunRecord(window_id=wid, status="ok", report=report)


def test_seed_42_truth_has_4_noise_windows(data):
    truth, excluded, missed = window_truth(*data)
    assert not excluded and not missed and len(truth) == 20
    assert sum(t.fault_type is None for t in truth.values()) == 4


def test_perfect_runs_score_full_marks(data):
    truth, _, _ = window_truth(*data)
    runs = [
        _run(w, RootCause(fault_type=t.fault_type, component=t.component) if t.fault_type else None,
             t.root_ids if t.fault_type else [])
        for w, t in truth.items()
    ]
    s = score(runs, truth)
    assert (s.fault_correct, s.noise_correct, s.component_correct) == (16, 4, 16)
    assert s.root_line_found == 16 and s.evidence_precision == 1.0 and s.errors == 0
    assert "16/16" in table({"x": s})


def test_error_and_missing_runs_are_wrong_even_on_noise(data):
    truth, _, _ = window_truth(*data)
    runs = [RunRecord(window_id=w, status="error", error="boom") for w in list(truth)[:10]]
    s = score(runs, truth)
    assert s.errors == 20 and s.noise_correct == 0 and s.fault_correct == 0


def test_classify():
    assert classify(_mapped("a", "oom_killed"))[0] == "oom_kill"
    assert classify(_mapped("a", reason="invalid_configuration"))[0] == "bad_config_rollout"
    assert classify(_mapped("a", "pod_backoff", "container_restart_backoff")) is None


def test_baselines_differ_when_the_first_anomaly_is_not_the_cause(data):
    windows, _ = data
    w = next(w for w in windows if sum(r.level in ("WARN", "ERROR") for r in w.records) >= 2)
    first, second = [r for r in w.records if r.level in ("WARN", "ERROR")][:2]
    mapped = {first.rec_id: _mapped(first.rec_id),
              second.rec_id: _mapped(second.rec_id, "oom_killed")}
    assert rule_baseline(w, mapped).report.root_cause.fault_type == "oom_kill"
    early = earliest_baseline(w, mapped).report
    assert early.root_cause is None and early.evidence == [first.rec_id]


def test_baselines_report_taxonomy_components(data):
    windows, _ = data
    for w in windows:
        mapped = {r.rec_id: _mapped(r.rec_id, "oom_killed") for r in w.records}
        for fn in BASELINES.values():
            cause = fn(w, mapped).report.root_cause
            assert cause is None or cause.component != "k8s"


def test_baselines_obey_the_evidence_cap(data):
    windows, _ = data
    w = max(windows, key=lambda w: len(w.records))
    mapped = {r.rec_id: _mapped(r.rec_id, "oom_killed") for r in w.records}
    run = rule_baseline(w, mapped)
    assert run.report.evidence == [r.rec_id for r in w.records[:5]]
    assert run.evidence_dropped == len(w.records) - 5


def test_groups_distractors_and_lookups_are_scored():
    source = SyntheticDataSource(GenConfig(num_incidents=40, difficulty="hard"))
    records, _ = load_records(source)
    truth, _, _ = window_truth(build_windows(records, WindowConfig()), source.ground_truth())
    runs = []
    for wid, t in truth.items():
        cause = (RootCause(fault_type=t.fault_type, component=t.component)
                 if t.fault_type and t.variant != "lookback" else None)
        run = _run(wid, cause, sorted(t.distractor_ids))
        run.tools_used = ["get_related_records"] if t.variant == "lookback" else []
        runs.append(run)
    s = score(runs, truth)
    assert s.group_n == dict.fromkeys(["plain", "distractor", "symptom_first", "lookback"], 8)
    assert s.group_correct["lookback"] == 0 and s.group_correct["plain"] == 8
    assert s.group_lookup["lookback"] == 8 and s.windows_with_lookup == 8
    assert s.distractor_cited >= 16


def test_repeats_get_mean_and_range_and_capped_runs_are_excluded(data):
    truth, _, _ = window_truth(*data)
    good = score([_run(w, None) for w in truth], truth)
    bad = score([], truth)
    capped = score(
        [RunRecord(window_id=w, status="error", error="cost cap: x") for w in truth], truth
    )
    assert capped.capped == 20
    text = table({"rule": good}, {"agent-1": good, "agent-2": bad, "agent-3": capped})
    noise = next(x for x in text.splitlines() if x.startswith("noise"))
    assert noise.split()[-2:] == ["2", "0-4"]
    assert "INCOMPLETE" in text and "agent-3" in text.splitlines()[-1]
