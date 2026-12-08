"""On-disk dataset layout + a DataSource that reads it.

    logs.jsonl          LogRecord per line
    events.jsonl        K8sEvent per line
    labels.jsonl        LineLabel per line          (optional, ground truth)
    ground_truth.json   list of IncidentTruth       (optional, ground truth)
    manifest.json       provenance
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from incident_agent.ingest.source import DataSource
from incident_agent.schemas import (
    GroundTruth,
    IncidentTruth,
    K8sEvent,
    LineLabel,
    LogRecord,
)

M = TypeVar("M", bound=BaseModel)


def _write_jsonl(path: Path, items: Iterable[BaseModel]) -> int:
    n = 0
    with path.open("w") as f:
        for item in items:
            f.write(item.model_dump_json() + "\n")
            n += 1
    return n


def _read_jsonl(path: Path, model: type[M]) -> Iterator[M]:
    with path.open() as f:
        for line in f:
            if line.strip():
                yield model.model_validate_json(line)


def _truth_row(incident: IncidentTruth) -> dict:
    row = incident.model_dump(mode="json")
    for key in ("variant", "distractor_ids"):  # set only by the hard variant
        if not row[key]:
            del row[key]
    return row


def write_dataset(source: DataSource, out_dir: Path | str) -> dict[str, int]:
    """Materialize any DataSource to disk. Returns record counts."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    counts = {
        "logs": _write_jsonl(out / "logs.jsonl", source.logs()),
        "events": _write_jsonl(out / "events.jsonl", source.events()),
    }
    truth = source.ground_truth()
    if truth is not None:
        counts["labels"] = _write_jsonl(out / "labels.jsonl", truth.labels)
        counts["incidents"] = len(truth.incidents)
        (out / "ground_truth.json").write_text(
            json.dumps([_truth_row(i) for i in truth.incidents], indent=2)
        )
    (out / "manifest.json").write_text(json.dumps(source.manifest(), indent=2, default=str))
    return counts


class JsonlDataSource(DataSource):
    def __init__(self, directory: Path | str):
        self.dir = Path(directory)
        if not (self.dir / "logs.jsonl").exists():
            raise FileNotFoundError(f"no logs.jsonl in {self.dir}")
        self.name = f"jsonl:{self.dir}"

    def logs(self) -> Iterator[LogRecord]:
        return _read_jsonl(self.dir / "logs.jsonl", LogRecord)

    def events(self) -> Iterator[K8sEvent]:
        path = self.dir / "events.jsonl"
        return _read_jsonl(path, K8sEvent) if path.exists() else iter(())

    def ground_truth(self) -> GroundTruth | None:
        gt_path, labels_path = self.dir / "ground_truth.json", self.dir / "labels.jsonl"
        if not gt_path.exists():
            return None
        incidents = [IncidentTruth.model_validate(i) for i in json.loads(gt_path.read_text())]
        labels = list(_read_jsonl(labels_path, LineLabel)) if labels_path.exists() else []
        return GroundTruth(incidents=incidents, labels=labels)

    def manifest(self) -> dict:
        path = self.dir / "manifest.json"
        return json.loads(path.read_text()) if path.exists() else super().manifest()
