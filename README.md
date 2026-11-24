# k8s-incident-agent

An LLM pipeline that turns raw logs and Kubernetes events into structured incident
reports (root cause, impact, evidence, next steps), with evaluation against ground truth.

> **All sample data in this repo is synthetic.** It is produced by `incident_agent.datagen`
> from a seeded generator. No real company logs or cluster data are used.

**Status:** milestone 1 of 8 (skeleton, schemas, `DataSource` interface, synthetic generator).
The extraction, RCA, evaluation and Grafana stages are not built yet.

## Quick start

```bash
conda create -n incident-agent python=3.11   # or any Python >= 3.11
conda activate incident-agent
pip install -e '.[dev]'

make gen     # writes data/synthetic/ (20 incidents, 5 fault types by default)
make test
```

Scale is configuration, not code: edit `config/settings.yaml` or override on the CLI, e.g.
`python -m incident_agent gen --incidents 60 --fault-types 5 --seed 7`.

## Synthetic data

- Four log sources (autoscaler, job template, Temporal workflow, status sync) plus Kubernetes
  events (FailedScheduling, BackOff, OOMKilled, FailedMount, Unhealthy, ...).
- Five fault types, each a root cause with a cascade of noisy downstream symptoms,
  plus noise-only incidents (transient, self-resolving) that have no root cause.
- Realism knobs so keyword rules do not trivially win: three phrasings per message, unrelated
  background lines, "red herring" lines containing words like `error`/`timeout`, resource ids
  randomly missing from lines, and mixed timestamp formats (ISO UTC, ISO with -08:00 offset,
  slash date, epoch seconds, `dd/Mon/yyyy:`, and zone-less).
- Ground truth: per-incident fault type, root-cause component/category, window, resources,
  evidence ids; per-line extraction labels. Label timestamps are exact; formats without
  sub-second precision are off by <1s.

## Adding a data source

The pipeline only depends on `incident_agent.ingest.source.DataSource` (`logs()`, `events()`,
optional `ground_truth()`). `SyntheticDataSource` is the first implementation;
`JsonlDataSource` reads the on-disk layout (`logs.jsonl`, `events.jsonl`, ...), so an adapter
for a public log dataset can either implement `DataSource` or convert to that layout.

## Layout

```
config/settings.yaml          scale and generator knobs
src/incident_agent/
  schemas.py                  pydantic models shared by all stages
  config.py                   settings loading
  cli.py                      `incident-agent gen`
  ingest/source.py            DataSource interface
  ingest/jsonl.py             dataset writer + JsonlDataSource
  datagen/                    fault catalog, noise, timestamp formats, generator
tests/                        offline unit tests
```
