from __future__ import annotations

from collections.abc import Iterator
from functools import cached_property

from incident_agent.config import GenConfig
from incident_agent.datagen.generate import GeneratedData, generate
from incident_agent.ingest.source import DataSource
from incident_agent.schemas import GroundTruth, K8sEvent, LogRecord


class SyntheticDataSource(DataSource):
    """First DataSource implementation: seeded synthetic logs + events + ground truth."""

    name = "synthetic"

    def __init__(self, cfg: GenConfig | None = None):
        self.cfg = cfg or GenConfig()

    @cached_property
    def _data(self) -> GeneratedData:
        return generate(self.cfg)

    def logs(self) -> Iterator[LogRecord]:
        return iter(self._data.logs)

    def events(self) -> Iterator[K8sEvent]:
        return iter(self._data.events)

    def ground_truth(self) -> GroundTruth:
        return self._data.truth

    def manifest(self) -> dict:
        return self._data.manifest
