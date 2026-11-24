"""The DataSource interface: the only thing the pipeline knows about where data comes from.

To add a new source (e.g. a public log dataset), write an adapter that implements
`DataSource` or converts the dataset to the JSONL layout read by `JsonlDataSource`.
No pipeline code needs to change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator

from incident_agent.schemas import GroundTruth, K8sEvent, LogRecord


class DataSource(ABC):
    name: str = "unnamed"

    @abstractmethod
    def logs(self) -> Iterator[LogRecord]:
        """Raw log lines, in any order."""

    @abstractmethod
    def events(self) -> Iterator[K8sEvent]:
        """Kubernetes events (may be empty)."""

    def ground_truth(self) -> GroundTruth | None:
        """Labels for evaluation. Real-world sources usually have none."""
        return None

    def manifest(self) -> dict:
        """Free-form provenance info (seed, config, 'synthetic' flag, ...)."""
        return {"source": self.name}
