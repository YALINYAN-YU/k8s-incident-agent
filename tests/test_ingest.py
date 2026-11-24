from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from incident_agent.config import GenConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.ingest.load import load_records
from incident_agent.ingest.source import DataSource
from incident_agent.ingest.timestamps import parse_timestamp
from incident_agent.schemas import K8sEvent, LogRecord


@pytest.fixture(scope="module", params=[42, 7])
def loaded(request):
    src = SyntheticDataSource(GenConfig(seed=request.param))
    records, stats = load_records(src)
    return src, records, stats


def test_every_timestamp_format_parses_to_the_true_time(loaded):
    src, _, _ = loaded
    labels = {lb.line_id: lb for lb in src.ground_truth().labels}
    for x in src.logs():
        ts = parse_timestamp(x.raw)
        assert ts is not None, x.raw
        err = abs((ts - labels[x.line_id].timestamp).total_seconds())
        assert err < 1.0, (x.raw, err)  # seconds-resolution formats truncate


def test_parsed_fields_match_ground_truth_labels(loaded):
    src, records, _ = loaded
    labels = {lb.line_id: lb for lb in src.ground_truth().labels}
    n = 0
    for r in records:
        if r.kind != "log":
            continue
        lb = labels[r.rec_id]
        assert r.level == lb.level, r.text
        assert r.resources == lb.resources, (r.text, r.resources, lb.resources)
        n += 1
    assert n == len(labels)


def test_records_are_time_ordered_and_events_mapped(loaded):
    src, records, stats = loaded
    assert [r.timestamp for r in records] == sorted(r.timestamp for r in records)
    assert stats.n_unparsed_timestamp == 0
    assert len(records) == stats.n_logs + stats.n_events
    events = {e.event_id: e for e in src.events()}
    for r in records:
        if r.kind == "event":
            e = events[r.rec_id]
            assert r.source == "k8s"
            assert r.level == ("WARN" if e.type == "Warning" else "INFO")
            assert r.resources.pod == e.involved_name
            assert r.resources.namespace == e.namespace


def test_unparseable_timestamps_are_counted_not_fatal():
    class Src(DataSource):
        def logs(self) -> Iterator[LogRecord]:
            raw = "2025-03-01T00:00:00.000Z WARN x"
            yield LogRecord(line_id="L1", source="autoscaler", raw=raw)
            yield LogRecord(line_id="L2", source="autoscaler", raw="no timestamp here")

        def events(self) -> Iterator[K8sEvent]:
            return iter(())

    records, stats = load_records(Src())
    assert [r.rec_id for r in records] == ["L1"]
    assert stats.n_unparsed_timestamp == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2025-03-01T08:00:00.123Z INFO x", datetime(2025, 3, 1, 8, 0, 0, 123000, tzinfo=UTC)),
        ("2025-03-01T00:00:00.000-08:00 INFO x", datetime(2025, 3, 1, 8, 0, tzinfo=UTC)),
        ("2025/03/01 08:00:00 [INFO] x", datetime(2025, 3, 1, 8, 0, tzinfo=UTC)),
        ("1740816000 [INFO] x", datetime(2025, 3, 1, 8, 0, tzinfo=UTC)),
        ("[01/Mar/2025:08:00:00 +0000] x", datetime(2025, 3, 1, 8, 0, tzinfo=UTC)),
        ("[2025-03-01 08:00:00] INFO x", datetime(2025, 3, 1, 8, 0, tzinfo=UTC)),
        (
            '{"ts":"2025-03-01T08:00:00.000Z","level":"info"}',
            datetime(2025, 3, 1, 8, 0, tzinfo=UTC),
        ),
    ],
)
def test_parse_timestamp_formats(raw, expected):
    assert parse_timestamp(raw) == expected


def test_parse_timestamp_unknown():
    assert parse_timestamp("hello world") is None
