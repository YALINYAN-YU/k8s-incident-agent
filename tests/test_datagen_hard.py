import hashlib
from collections import Counter

import pytest

from incident_agent.agent.tools import Toolbox
from incident_agent.config import GenConfig, WindowConfig
from incident_agent.datagen.noise import DISTRACTORS
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.rca_eval import window_truth
from incident_agent.ingest.jsonl import write_dataset
from incident_agent.ingest.load import load_records
from incident_agent.ingest.timestamps import parse_timestamp
from incident_agent.ingest.windowing import build_windows

# Easy output at the commit before the hard variant was added (main f57e629).
EASY_SHA256 = {
    20: "7814963f443cf5fb1c014cac74a4d8cdc447c3d2f2bcd2039f8ebccb84625e97",
    40: "537487ee555d8e5118a010e8dd52cc2abd5678424759a740e933b41ad2008bea",
}


@pytest.mark.parametrize("n", EASY_SHA256)
def test_easy_output_is_unchanged(tmp_path, n):
    write_dataset(SyntheticDataSource(GenConfig(num_incidents=n)), tmp_path)
    h = hashlib.sha256()
    for name in ("logs.jsonl", "events.jsonl", "labels.jsonl", "ground_truth.json"):
        h.update((tmp_path / name).read_bytes())
    assert h.hexdigest() == EASY_SHA256[n]


@pytest.fixture(scope="module", params=[42, 7], ids=["seed42", "seed7"])
def hard(request):
    source = SyntheticDataSource(
        GenConfig(num_incidents=40, seed=request.param, difficulty="hard")
    )
    records, stats = load_records(source)
    assert stats.n_unparsed_timestamp == 0
    windows = build_windows(records, WindowConfig())
    truth = source.ground_truth()
    per_window, excluded, missed = window_truth(windows, truth)
    best = {}
    for inc in truth.incidents:
        ids = set(inc.evidence_ids) | set(inc.symptom_ids)
        best[inc.incident_id] = max(windows, key=lambda w: len(ids & {r.rec_id for r in w.records}))
    return source, records, windows, truth, best, (per_window, excluded, missed)


def _faults(truth, group):
    return [i for i in truth.incidents if not i.is_noise_only and i.variant == group]


def test_groups_are_equal_and_noise_gets_some_distractors(hard):
    truth = hard[3]
    fault = Counter(i.variant for i in truth.incidents if not i.is_noise_only)
    assert fault == {"plain": 8, "distractor": 8, "symptom_first": 8, "lookback": 8}
    noise = [i for i in truth.incidents if i.is_noise_only]
    assert sum(bool(i.distractor_ids) for i in noise) == 4 and len(noise) == 8


def test_every_incident_has_a_scorable_window(hard):
    per_window, excluded, missed = hard[5]
    # at most one leftover fragment: windowing splits the same incident in the easy data too
    assert len(excluded) <= 1 and not missed
    assert sum(t.fault_type is not None for t in per_window.values()) == 32


def test_distractors_are_unrelated_lines_in_the_window_on_a_shared_resource(hard):
    source, records, _, truth, best, _ = hard
    by_id = {r.rec_id: r for r in records}
    labels = {x.line_id: x for x in truth.labels}
    templates = [t for pool in DISTRACTORS.values() for t, _ in pool]
    for inc in truth.incidents:
        for did in inc.distractor_ids:
            d = by_id[did]
            assert d.level == "WARN" and labels[did].role == "noise"
            assert did in {r.rec_id for r in best[inc.incident_id].records}
            shared = set(d.resources.model_dump().values()) - {None}
            assert shared <= set(inc.resources.model_dump().values()) and shared
            if inc.variant == "distractor" and not inc.is_noise_only:
                assert d.timestamp < min(by_id[x].timestamp for x in inc.evidence_ids)
    assert len(templates) == len(set(templates))


def test_symptom_first_puts_a_symptom_before_the_root(hard):
    _, records, _, truth, _, _ = hard
    by_id = {r.rec_id: r for r in records}
    for inc in _faults(truth, "symptom_first"):
        root = min(by_id[x].timestamp for x in inc.evidence_ids)
        assert any(
            by_id[x].timestamp < root and by_id[x].level in ("WARN", "ERROR")
            for x in inc.symptom_ids
        )


def test_lookback_root_is_outside_the_window_but_reachable(hard):
    _, records, _, truth, best, _ = hard
    for inc in _faults(truth, "lookback"):
        (root,) = inc.evidence_ids
        window = best[inc.incident_id]
        assert root not in {r.rec_id for r in window.records}
        reachable = set()
        for values in window.keys.values():
            for resource_id in values:
                box = Toolbox(records, window, max_rows=1000)
                rows = box.get_related_records(resource_id)["rows"]
                assert all(set(r) == {"line_id", "timestamp", "text"} for r in rows)
                reachable |= {r["line_id"] for r in rows}
        assert root in reachable


def test_moved_lines_show_their_new_time(hard):
    source = hard[0]
    labels = {x.line_id: x.timestamp for x in source.ground_truth().labels}
    for line in source.logs():
        assert abs((parse_timestamp(line.raw) - labels[line.line_id]).total_seconds()) < 1


def test_only_lookback_hides_the_root_from_the_window(hard):
    _, _, _, truth, best, _ = hard
    hidden = {
        i.variant for i in truth.incidents
        if not i.is_noise_only
        and not set(i.evidence_ids) & {r.rec_id for r in best[i.incident_id].records}
    }
    assert hidden == {"lookback"}
