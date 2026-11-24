from collections.abc import Iterator

import pytest

from incident_agent.config import GenConfig, WindowConfig, load_settings
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.ingest.jsonl import JsonlDataSource, write_dataset
from incident_agent.ingest.source import DataSource
from incident_agent.schemas import K8sEvent, LogRecord


def test_jsonl_roundtrip(tmp_path):
    src = SyntheticDataSource(GenConfig(num_incidents=5))
    counts = write_dataset(src, tmp_path)
    assert counts["incidents"] == 5

    back = JsonlDataSource(tmp_path)
    assert list(back.logs()) == list(src.logs())
    assert list(back.events()) == list(src.events())
    assert back.ground_truth() == src.ground_truth()
    assert back.manifest()["synthetic"] is True


def test_datasource_is_abstract():
    with pytest.raises(TypeError):
        DataSource()  # type: ignore[abstract]


def test_minimal_custom_source_needs_no_ground_truth(tmp_path):
    """An adapter for a public dataset only implements logs() and events()."""

    class Tiny(DataSource):
        name = "tiny"

        def logs(self) -> Iterator[LogRecord]:
            yield LogRecord(line_id="L1", source="autoscaler", raw="2025-01-01T00:00:00.000Z x")

        def events(self) -> Iterator[K8sEvent]:
            return iter(())

    src = Tiny()
    assert src.ground_truth() is None
    counts = write_dataset(src, tmp_path)
    assert counts == {"logs": 1, "events": 0}
    assert JsonlDataSource(tmp_path).ground_truth() is None


def test_jsonl_source_requires_logs(tmp_path):
    with pytest.raises(FileNotFoundError):
        JsonlDataSource(tmp_path)


def test_settings_file_matches_defaults():
    settings = load_settings("config/settings.yaml")
    assert settings.datagen == GenConfig()
    assert settings.windowing == WindowConfig()
