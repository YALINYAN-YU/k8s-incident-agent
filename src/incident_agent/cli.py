from __future__ import annotations

import argparse
import json
from pathlib import Path

from incident_agent.agent.baseline import BASELINES
from incident_agent.agent.estimate import estimate_run
from incident_agent.agent.schemas import RunRecord, report_model
from incident_agent.config import load_pricing, load_settings
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.extraction_eval import evaluate_extraction
from incident_agent.eval.lookback_eval import lookback_rows, summary
from incident_agent.eval.rca_eval import score, table, window_truth
from incident_agent.eval.window_eval import evaluate_windows
from incident_agent.extract.fake import FakeLLMClient
from incident_agent.extract.llm_client import (
    AnthropicClient,
    CostMeter,
    ExtractionService,
    load_api_key,
)
from incident_agent.extract.namespace import with_parsed_namespace
from incident_agent.extract.prompts import SYSTEM, build_system
from incident_agent.extract.runner import run_extraction
from incident_agent.extract.schema import constrained_model, freeform_model
from incident_agent.ingest.jsonl import JsonlDataSource, write_dataset
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows
from incident_agent.mapping.taxonomy import load_taxonomy
from incident_agent.schemas import Window, WindowExtraction


def _cmd_gen(args: argparse.Namespace) -> int:
    cfg = load_settings(args.config).datagen
    overrides = {
        "num_incidents": args.incidents,
        "num_fault_types": args.fault_types,
        "seed": args.seed,
        "difficulty": args.difficulty,
    }
    cfg = cfg.model_copy(update={k: v for k, v in overrides.items() if v is not None})
    counts = write_dataset(SyntheticDataSource(cfg), args.out)
    summary = ", ".join(f"{k}={v}" for k, v in counts.items())
    print(f"Wrote SYNTHETIC dataset to {args.out}: {summary}")
    return 0


def _cmd_windows(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    source = JsonlDataSource(args.data)
    records, stats = load_records(source)
    print(
        f"loaded {stats.n_logs} logs + {stats.n_events} events "
        f"({stats.n_unparsed_timestamp} lines without a parsable timestamp)"
    )
    windows = build_windows(records, settings.windowing)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as f:
        for w in windows:
            f.write(w.model_dump_json() + "\n")
    print(f"wrote {len(windows)} windows to {args.out}")
    truth = source.ground_truth()
    if truth is not None:
        print(evaluate_windows(windows, truth).summary())
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    cfg = load_settings(args.config).extract
    model = args.model or cfg.model
    workers = args.workers or cfg.workers
    if not args.windows.exists():
        print(f"{args.windows} not found; run `incident-agent windows` first")
        return 2
    windows = [Window.model_validate_json(x) for x in args.windows.read_text().splitlines() if x]
    if args.limit is not None:
        windows = windows[: args.limit]
    tax = None if args.free_form else load_taxonomy(args.taxonomy)
    if args.fake:
        client, model = FakeLLMClient(), "fake"
    else:
        key = load_api_key()
        if not key:
            print("ANTHROPIC_API_KEY not found in the environment or .env (use --fake to dry-run)")
            return 2
        client = AnthropicClient(
            key, max_tokens=cfg.max_tokens, effort=cfg.effort, max_retries=cfg.api_max_retries,
            schema_model=constrained_model(tax) if tax else freeform_model(),
        )
    meter = CostMeter(load_pricing(), max_cost=args.max_cost)
    svc = ExtractionService(
        client, model=model, meter=meter, validation_retries=cfg.validation_retries,
        cache_dir=None if args.no_cache else cfg.cache_dir,
        system=build_system(tax) if tax else SYSTEM,
    )
    print(f"extracting {len(windows)} windows with model={model} workers={workers}")
    results = run_extraction(svc, windows, workers=workers, chunk_lines=cfg.chunk_lines)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as f:
        for r in results:
            f.write(r.extraction.model_dump_json() + "\n")
    for r in results:
        e = r.extraction
        print(f"  {e.window_id}: {len(e.lines)} lines, {e.n_chunks} chunks, "
              f"${r.cost:.5f}" + (f"  ERROR {e.error}" if e.error else ""))
    n_lines = sum(len(r.extraction.lines) for r in results)
    print(f"wrote {n_lines} extracted lines to {args.out}")
    print(meter.summary())
    return 1 if any(r.extraction.error for r in results) else 0


def _cmd_eval_extract(args: argparse.Namespace) -> int:
    source = JsonlDataSource(args.data)
    truth = source.ground_truth()
    if truth is None or not truth.labels:
        print(f"no labels.jsonl in {args.data}")
        return 2
    exts = [WindowExtraction.model_validate_json(x) for x in args.extracted.read_text().splitlines()
            if x]
    lines = [x for e in exts for x in e.lines]
    raw = {x.line_id: x.raw for x in source.logs()}
    if not args.windows.exists():
        print(f"{args.windows} not found; run `incident-agent windows` first")
        return 2
    records = [
        r for x in args.windows.read_text().splitlines() if x
        for r in Window.model_validate_json(x).records
    ]
    in_scope = {r.rec_id for r in records}
    if args.parsed_namespace:  # re-score old extractions as if namespace came from the parser
        lines = with_parsed_namespace(lines, records)
    ev = evaluate_extraction(lines, truth.labels, raw, load_taxonomy(args.taxonomy), in_scope)
    print(ev.summary())
    if ev.unmapped_event_types:
        print("unmapped event types:", dict(list(ev.unmapped_event_types.items())[:15]))
    if ev.unmapped_failure_reasons:
        print("unmapped failure reasons:", dict(list(ev.unmapped_failure_reasons.items())[:15]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(ev.model_dump_json(indent=1))
    print(f"wrote {args.out} ({len(ev.mismatches)} mismatches)")
    return 0


def _ask_approval(report: dict) -> dict:
    print(json.dumps(report, indent=2))
    if input("approve? [y/N] ").strip().lower() in ("y", "yes"):
        return {"approved": True}
    return {"approved": False, "feedback": input("feedback for the agent: ").strip()}


def _cmd_agent_run(args: argparse.Namespace) -> int:
    cfg = load_settings(args.config).agent
    overrides = {"model": args.model, "max_total_cost_usd": args.max_cost,
                 "require_approval": True if args.approve else None}
    cfg = cfg.model_copy(update={k: v for k, v in overrides.items() if v is not None})
    if not args.windows.exists():
        print(f"{args.windows} not found; run `incident-agent windows` first")
        return 2
    windows = [Window.model_validate_json(x) for x in args.windows.read_text().splitlines() if x]
    if args.window_ids:
        unknown = sorted(set(args.window_ids) - {w.window_id for w in windows})
        if unknown:
            print(f"no such window in {args.windows}: {', '.join(unknown)}")
            return 2
        windows = [w for w in windows if w.window_id in args.window_ids]
    if args.limit is not None:
        windows = windows[: args.limit]
    records, _ = load_records(JsonlDataSource(args.data))
    tax, pricing = load_taxonomy(args.taxonomy), load_pricing()
    est = estimate_run(records, windows, cfg, tax, pricing)
    print(f"model={cfg.model}\n{est.summary(cfg.max_total_cost_usd)}")
    if args.estimate:
        return 0
    if est.expected_usd > cfg.max_total_cost_usd:
        print("expected cost exceeds the total cap; not starting")
        return 2
    key = load_api_key()
    if not key:
        print("ANTHROPIC_API_KEY not found in the environment or .env")
        return 2
    # imported here so the other commands do not need langgraph
    from incident_agent.agent.llm import AnthropicAgentClient
    from incident_agent.agent.runner import run_agent

    client = AnthropicAgentClient(
        key, max_tokens=cfg.max_tokens, effort=cfg.effort, max_retries=cfg.api_max_retries,
        schema_model=report_model(tax),
    )
    meter = CostMeter(pricing, max_cost=cfg.max_total_cost_usd)
    runs = run_agent(client, cfg, tax, records, windows, meter,
                    approve=_ask_approval if cfg.require_approval else None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(r.model_dump_json() + "\n" for r in runs))
    for r in runs:
        cause = r.report.root_cause if r.report else None
        answer = f"ERROR {r.error}" if r.error else (cause.fault_type if cause else "null")
        print(f"  {r.window_id}: {answer} ({r.tool_calls} tool calls, ${r.cost:.5f})")
    print(f"wrote {args.out}")
    print(meter.summary())
    return 1 if any(r.status == "error" for r in runs) else 0


def _cmd_eval_rca(args: argparse.Namespace) -> int:
    truth = JsonlDataSource(args.data).ground_truth()
    if truth is None:
        print(f"no ground_truth.json in {args.data}")
        return 2
    for path in (args.windows, args.extracted):
        if not path.exists():
            print(f"{path} not found; run `windows` and `extract` first")
            return 2
    windows = [Window.model_validate_json(x) for x in args.windows.read_text().splitlines() if x]
    tax = load_taxonomy(args.taxonomy)
    mapped = {
        line.line_id: tax.map_line(line)
        for x in args.extracted.read_text().splitlines() if x
        for line in WindowExtraction.model_validate_json(x).lines
    }
    per_window, excluded, missed = window_truth(windows, truth)
    scores = {
        name: score([fn(w, mapped) for w in windows], per_window)
        for name, fn in BASELINES.items()
    }
    repeats = {}
    for n, path in enumerate(args.runs, start=1):
        if not path.exists():
            print(f"{path} not found: skipped")
            continue
        runs = [RunRecord.model_validate_json(x) for x in path.read_text().splitlines() if x]
        name = f"agent-{n}" if len(args.runs) > 1 else "agent"
        repeats[name] = score(runs, per_window)
    print(table(scores, repeats))
    print(f"excluded windows: {excluded or 'none'}; incidents without a window: {missed or 'none'}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out = {k: v.model_dump() for k, v in {**scores, **repeats}.items()}
    args.out.write_text(json.dumps(out, indent=1))
    return 0


def _cmd_eval_lookback(args: argparse.Namespace) -> int:
    source = JsonlDataSource(args.data)
    truth = source.ground_truth()
    if truth is None:
        print(f"no ground_truth.json in {args.data}")
        return 2
    missing = [p for p in (args.windows, *args.runs) if not p.exists()]
    if missing:
        print(f"not found: {', '.join(map(str, missing))}")
        return 2
    windows = [Window.model_validate_json(x) for x in args.windows.read_text().splitlines() if x]
    records, _ = load_records(source)
    per_window = window_truth(windows, truth)[0]
    rows = []
    for path in args.runs:
        runs = [RunRecord.model_validate_json(x) for x in path.read_text().splitlines() if x]
        found = lookback_rows(runs, windows, records, per_window)
        for r in found:
            print(f"  {path.name} {r.window_id}: root by {r.route}, {r.outcome}")
        rows += found
    print(summary(rows))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="incident-agent")
    parser.add_argument("--config", type=Path, default=None, help="settings YAML")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("gen", help="generate a synthetic dataset with ground truth")
    gen.add_argument("--out", type=Path, default=Path("data/synthetic"))
    gen.add_argument("--incidents", type=int, help="override datagen.num_incidents")
    gen.add_argument("--fault-types", type=int, help="override datagen.num_fault_types")
    gen.add_argument("--seed", type=int, help="override datagen.seed")
    gen.add_argument("--difficulty", choices=["easy", "hard"], help="override datagen.difficulty")
    gen.set_defaults(func=_cmd_gen)

    win = sub.add_parser("windows", help="group a dataset into incident windows")
    win.add_argument("--data", type=Path, default=Path("data/synthetic"))
    win.add_argument("--out", type=Path, default=Path("out/windows.jsonl"))
    win.set_defaults(func=_cmd_windows)

    ext = sub.add_parser("extract", help="LLM-extract structured fields from window log lines")
    ext.add_argument("--windows", type=Path, default=Path("out/windows.jsonl"))
    ext.add_argument("--out", type=Path, default=Path("out/extracted.jsonl"))
    ext.add_argument("--limit", type=int, help="only the first N windows")
    ext.add_argument("--workers", type=int, help="override extract.workers")
    ext.add_argument("--model", help="override extract.model")
    ext.add_argument("--no-cache", action="store_true", help="disable the on-disk cache")
    ext.add_argument("--max-cost", type=float, default=0.25,
                     help="abort when spend exceeds this many USD (default 0.25)")
    ext.add_argument("--free-form", action="store_true",
                     help="no taxonomy constraint: free-form labels (the extract-v1 style)")
    ext.add_argument("--taxonomy", type=Path, default=None, help="taxonomy YAML for the vocabulary")
    ext.add_argument("--fake", action="store_true", help="offline fake LLM (no key, no cost)")
    ext.set_defaults(func=_cmd_extract)

    ev = sub.add_parser("eval-extract", help="score extraction output against labels.jsonl")
    ev.add_argument("--data", type=Path, default=Path("data/synthetic"))
    ev.add_argument("--extracted", type=Path, default=Path("out/extracted.jsonl"))
    ev.add_argument("--windows", type=Path, default=Path("out/windows.jsonl"),
                    help="score only lines inside these windows")
    ev.add_argument("--taxonomy", type=Path, default=None)
    ev.add_argument("--parsed-namespace", action="store_true",
                    help="replace each line's namespace with the parser's (as `extract` now does)")
    ev.add_argument("--out", type=Path, default=Path("out/extraction_eval.json"))
    ev.set_defaults(func=_cmd_eval_extract)

    agent = sub.add_parser("agent-run", help="diagnose each window with the RCA agent (paid)")
    agent.add_argument("--data", type=Path, default=Path("data/synthetic"))
    agent.add_argument("--windows", type=Path, default=Path("out/windows.jsonl"))
    agent.add_argument("--out", type=Path, default=Path("out/agent_runs.jsonl"))
    agent.add_argument("--limit", type=int, help="only the first N windows")
    agent.add_argument("--window-ids", nargs="+", help="run only these windows")
    agent.add_argument("--model", help="override agent.model")
    agent.add_argument("--max-cost", type=float,
                       help="override agent.max_total_cost_usd (cap for this whole run)")
    agent.add_argument("--taxonomy", type=Path, default=None)
    agent.add_argument("--approve", action="store_true",
                       help="pause on each report; approve or reject it with feedback")
    agent.add_argument("--estimate", action="store_true",
                       help="print the cost estimate for the whole run and exit")
    agent.set_defaults(func=_cmd_agent_run)

    rca = sub.add_parser("eval-rca", help="score baselines (and agent runs) on root cause")
    rca.add_argument("--data", type=Path, default=Path("data/synthetic"))
    rca.add_argument("--windows", type=Path, default=Path("out/windows.jsonl"))
    rca.add_argument("--extracted", type=Path, default=Path("out/extracted.jsonl"))
    rca.add_argument("--runs", type=Path, nargs="+", default=[Path("out/agent_runs.jsonl")],
                     help="one or more agent run files (repeats get a mean and min-max)")
    rca.add_argument("--taxonomy", type=Path, default=None)
    rca.add_argument("--out", type=Path, default=Path("out/rca_eval.json"))
    rca.set_defaults(func=_cmd_eval_rca)

    look = sub.add_parser("eval-lookback", help="why were roots outside the window missed?")
    look.add_argument("--data", type=Path, required=True, help="a hard dataset")
    look.add_argument("--windows", type=Path, required=True)
    look.add_argument("--runs", type=Path, nargs="+", required=True)
    look.set_defaults(func=_cmd_eval_lookback)

    args = parser.parse_args(argv)
    return args.func(args)
