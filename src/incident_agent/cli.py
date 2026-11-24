from __future__ import annotations

import argparse
from pathlib import Path

from incident_agent.config import load_settings
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.eval.window_eval import evaluate_windows
from incident_agent.ingest.jsonl import JsonlDataSource, write_dataset
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows


def _cmd_gen(args: argparse.Namespace) -> int:
    cfg = load_settings(args.config).datagen
    overrides = {
        "num_incidents": args.incidents,
        "num_fault_types": args.fault_types,
        "seed": args.seed,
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="incident-agent")
    parser.add_argument("--config", type=Path, default=None, help="settings YAML")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("gen", help="generate a synthetic dataset with ground truth")
    gen.add_argument("--out", type=Path, default=Path("data/synthetic"))
    gen.add_argument("--incidents", type=int, help="override datagen.num_incidents")
    gen.add_argument("--fault-types", type=int, help="override datagen.num_fault_types")
    gen.add_argument("--seed", type=int, help="override datagen.seed")
    gen.set_defaults(func=_cmd_gen)

    win = sub.add_parser("windows", help="group a dataset into incident windows")
    win.add_argument("--data", type=Path, default=Path("data/synthetic"))
    win.add_argument("--out", type=Path, default=Path("out/windows.jsonl"))
    win.set_defaults(func=_cmd_windows)

    args = parser.parse_args(argv)
    return args.func(args)
