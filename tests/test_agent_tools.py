import json

import pytest

from incident_agent.agent.tools import Toolbox, tool_definitions
from incident_agent.config import GenConfig, WindowConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows


class _NoTruth(SyntheticDataSource):
    def ground_truth(self):
        raise AssertionError("the agent's inputs must not read ground truth")


@pytest.fixture(scope="module")
def data():
    records, _ = load_records(_NoTruth(GenConfig()))
    return records, build_windows(records, WindowConfig())


def _box(data, i=0, **kw):
    records, windows = data
    return Toolbox(records, windows[i], **kw)


def test_rows_hold_only_id_timestamp_and_text(data):
    records, windows = data
    for w in windows:
        box = Toolbox(records, w, max_rows=1000)
        pods = w.keys.get("pod") or ["none"]
        for out in (box.get_timeline(), box.get_related_records(pods[0])):
            assert set(out) == {"ok", "total", "truncated", "rows"}
            for row in out["rows"]:
                assert set(row) == {"line_id", "timestamp", "text"}


def test_timeline_is_ordered_paged_and_tracks_seen_ids(data):
    box = _box(data, max_rows=3)
    first = box.get_timeline()
    assert first["truncated"] and first["next_offset"] == 3
    second = box.get_timeline(offset=3)
    times = [r["timestamp"] for r in first["rows"] + second["rows"]]
    assert times == sorted(times)
    assert box.seen == {r["line_id"] for r in first["rows"] + second["rows"]}


def test_timeline_filters(data):
    box = _box(data, max_rows=1000)
    k8s = {r.rec_id for r in box.window.records if r.source == "k8s"}
    assert {r["line_id"] for r in box.get_timeline(source="k8s")["rows"]} == k8s
    assert box.get_timeline(contains="no such text")["rows"] == []


def test_related_records_reach_before_the_window(data):
    records, windows = data
    w = windows[5]
    ns = w.keys["namespace"][0]
    box = Toolbox(records, w, max_rows=1000)
    got = {r["line_id"] for r in box.get_related_records(ns, minutes_before=30)["rows"]}
    inside = {r.rec_id for r in w.records if r.resources.namespace == ns}
    assert inside <= got


@pytest.mark.parametrize("name,args", [
    ("get_timeline", {"source": "prometheus"}),
    ("get_timeline", {"window_id": "W-002"}),
    ("get_timeline", {"offset": -1}),
    ("get_related_records", {}),
    ("get_related_records", {"resource_id": "x", "minutes_before": 90}),
    ("get_related_records", {"resource_id": "x", "minutes_before": "ten"}),
    ("read_ground_truth", {}),
])
def test_bad_calls_return_errors(data, name, args):
    out = _box(data).call(name, args)
    assert out["ok"] is False and out["error"]["code"] and out["error"]["message"]


def test_two_tools_with_docstrings():
    defs = tool_definitions()
    assert [d["name"] for d in defs] == ["get_timeline", "get_related_records"]
    assert all("line_id" in d["description"] and "Args:" in d["description"] for d in defs)
    json.dumps(defs)
