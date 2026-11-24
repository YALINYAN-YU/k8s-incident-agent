"""DataSource -> time-ordered Records (cheap parsing only, no LLM)."""

from __future__ import annotations

from dataclasses import dataclass

from incident_agent.ingest.parse import (
    explicit_namespace,
    namespace_phrase_regex,
    parse_level,
    parse_resources,
)
from incident_agent.ingest.source import DataSource
from incident_agent.ingest.timestamps import parse_timestamp
from incident_agent.schemas import Record, ResourceIds


@dataclass
class LoadStats:
    n_logs: int = 0
    n_events: int = 0
    n_unparsed_timestamp: int = 0  # log lines dropped because no timestamp could be read


def load_records(source: DataSource) -> tuple[list[Record], LoadStats]:
    logs = list(source.logs())
    events = list(source.events())
    stats = LoadStats(n_logs=len(logs), n_events=len(events))

    # Pass 1: learn namespaces from explicit forms and events, so pass 2 can also
    # recognise "in <namespace>" phrases.
    known = {e.namespace for e in events}
    known |= {ns for x in logs if (ns := explicit_namespace(x.raw))}
    ns_phrase = namespace_phrase_regex(known)

    records: list[Record] = []
    for x in logs:
        ts = parse_timestamp(x.raw)
        if ts is None:
            stats.n_unparsed_timestamp += 1
            continue
        records.append(Record(
            rec_id=x.line_id, kind="log", timestamp=ts, source=x.source,
            level=parse_level(x.raw), resources=parse_resources(x.raw, ns_phrase), text=x.raw,
        ))
    for e in events:
        pod = e.involved_name if e.involved_kind == "Pod" else None
        records.append(Record(
            rec_id=e.event_id, kind="event", timestamp=e.timestamp, source="k8s",
            level="WARN" if e.type == "Warning" else "INFO",
            resources=ResourceIds(namespace=e.namespace, pod=pod),
            text=f"{e.reason}: {e.message}",
        ))
    records.sort(key=lambda r: (r.timestamp, r.rec_id))
    return records, stats
