"""Classifying lookback misses. No API calls."""

import pytest

from incident_agent.agent.schemas import RCAReport, RunRecord, ToolCall
from incident_agent.config import GenConfig, WindowConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.lookback_eval import LookbackRow, outcome, route, summary
from incident_agent.eval.rca_eval import window_truth
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows


@pytest.fixture(scope="module")
def hard():
    source = SyntheticDataSource(GenConfig(num_incidents=40, difficulty="hard"))
    records, _ = load_records(source)
    windows = build_windows(records, WindowConfig())
    truth = window_truth(windows, source.ground_truth())[0]
    return records, [(w, truth[w.window_id]) for w in windows
                     if truth.get(w.window_id) and truth[w.window_id].variant == "lookback"]


def test_routes_of_the_seed_42_lookback_windows(hard):
    records, pairs = hard
    routes = [route(records, w, t.root_ids) for w, t in pairs]
    assert (routes.count("id"), routes.count("namespace")) == (5, 3)


def run_record(evidence=(), calls=(), **kw):
    report = RCAReport(root_cause=None, evidence=list(evidence), confidence="low", rationale="r")
    return RunRecord(window_id="W", status="ok", report=report, calls=list(calls),
                     tool_calls=kw.get("tool_calls", len(calls)))


def lookup(resource_id, line_ids=()):
    return ToolCall(name="get_related_records", args={"resource_id": resource_id}, ok=True,
                    line_ids=list(line_ids))


def test_outcomes(hard):
    window, t = hard[1][0]
    ns, roots = window.keys["namespace"][0], t.root_ids
    root = sorted(roots)[0]
    cases = {
        "cited": run_record([root]),
        "not_queried": run_record(calls=[lookup("as-000000")]),
        "not_returned": run_record(calls=[lookup(ns, ["L0"])]),
        "not_cited": run_record(calls=[lookup(ns, [root])]),
        "unknown": run_record(tool_calls=2),
        "error": RunRecord(window_id="W", status="error"),
    }
    assert {k: outcome(v, window, roots) for k, v in cases.items()} == {k: k for k in cases}


def test_verdict_threshold():
    def rows(*outcomes):
        return [LookbackRow(window_id="W", route="namespace", outcome=o, fault_correct=False)
                for o in outcomes]

    assert ": CONFIRMED" in summary(rows(*["not_queried"] * 4, "not_cited", "cited", "error"))
    assert "NOT confirmed" in summary(rows(*["not_queried"] * 3, "not_cited"))
    assert "cannot tell" in summary(rows("unknown", "not_queried"))
