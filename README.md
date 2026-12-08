# k8s-incident-agent

An LLM pipeline that turns raw logs and Kubernetes events into structured incident
reports (root cause, impact, evidence, next steps), with evaluation against ground truth.

> **All sample data in this repo is synthetic.** It is produced by `incident_agent.datagen`
> from a seeded generator. No real company logs or cluster data are used.

**Status:** milestone 5 of 8 (data source interface, synthetic generator, ingestion and windowing, LLM extraction, taxonomy mapping, extraction eval, and an RCA agent with two rule baselines, tested on easy and hard data). Grafana dashboards and the concurrency benchmark are not built.

On hard data the agent (`claude-haiku-5-5`) gets 30.7 of 32 fault types (mean of 3 runs) against 25 for the rule baseline and 8 for the earliest-line baseline; on easy data it ties the rule baseline at 32/32. The lead comes from root lines outside the window, which only the agent can look up. All data is synthetic: see [the results and their limits](docs/results/m5a2-easy-vs-hard.md).

## How this was built

I set the requirements, architecture and eval design, reviewed every plan and requested changes.
Claude Code implemented. [docs/decisions.md](docs/decisions.md) lists the key decisions, why they
were made, and which were mine and which Claude Code proposed.

## Quick start

```bash
conda create -n incident-agent python=3.11   # or any Python >= 3.11
conda activate incident-agent
pip install -e '.[dev]'

make gen     # writes data/synthetic/ (20 incidents, 5 fault types by default)
python -m incident_agent windows   # group into incident windows, score against ground truth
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

## Ingestion and windowing

`load_records(source)` parses every line cheaply (no LLM): timestamp in any of the formats
above, level, and resource ids by pattern. `build_windows(records)` then groups records:

- WARN/ERROR records (and Warning events) are *seeds*; quiet INFO traffic never opens a window.
- Seeds link when close in time and related: a shared pod / autoscaler / workflow id over
  150s, or a shared namespace alone over 60s. Conflicting ids never link.
- Different components log different ids, so one incident can fragment. Compatible
  fragments are merged.
- A cluster becomes a window with 2 seeds if corroborated (shared id or K8s event), or 3 if
  linked by namespace alone.
- Compatible INFO / id-less records within 60s are attached as context.

All thresholds are in `config/settings.yaml` (`windowing:`). `incident-agent windows` scores
the result against ground truth. Measured over 20 seeds x 20 incidents (400 incidents):
91.8% of incidents recovered at >= 90% record coverage (about 97% for real faults;
incidents that fall short are mostly noise-only ones), 1% fragmented, no windows merging two incidents, 1 spurious window.
About 70% of noise-only incidents are windowed: those that lose most ids to missing fields are
too weakly linked to clear the threshold.

## Root-cause agent

A LangGraph loop (agent node and tool node) reads one window and returns `root_cause`
(`fault_type` and `component` from `config/taxonomy.yaml`, or `null` when there is no real
fault) with the `line_id`s that show it. Its two tools, `get_timeline` and
`get_related_records`, return only `line_id`, `timestamp` and `text`.

```bash
python -m incident_agent agent-run --estimate   # cost estimate, no API calls
python -m incident_agent agent-run              # paid; needs ANTHROPIC_API_KEY
python -m incident_agent eval-rca               # baselines, plus agent runs if present
```

`eval-rca` needs `windows` and `extract` to have been run. Model and limits are under `agent:`
in `config/settings.yaml`. `max_total_cost_usd` caps one whole run, all windows together; it is
checked after each call, so spend can pass it by one call.

Two baselines work from the extraction output: `rule` takes the highest-priority fault signal
anywhere in the window; `earliest` takes the first WARN/ERROR line as the root cause. Answers are
cut to 5 evidence line_ids, for the agent and the baselines alike.

The easy generator always emits the root cause first. `gen --difficulty hard` adds unrelated
warnings on the same resource, root lines logged after a symptom, and root lines that fall outside
the window (see `datagen/hard.py`).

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
  cli.py                      command line
  extract/                    LLM field extraction
  mapping/                    taxonomy mapping
  agent/                      RCA agent: tools, prompt, graph, runner, baselines, estimate
  ingest/source.py            DataSource interface
  ingest/jsonl.py             dataset writer + JsonlDataSource
  ingest/timestamps.py        tolerant multi-format timestamp parser
  ingest/parse.py             level and resource-id extraction (regex)
  ingest/load.py              DataSource -> time-ordered Records
  ingest/windowing.py         incident windows
  eval/window_eval.py         windows vs ground truth
  eval/extraction_eval.py     extraction vs labels
  eval/rca_eval.py            root cause vs ground truth
  datagen/                    fault catalog, noise, timestamp formats, generator
tests/                        offline unit tests
```
