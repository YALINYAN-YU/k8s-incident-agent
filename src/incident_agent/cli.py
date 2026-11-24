from __future__ import annotations

import argparse
from pathlib import Path

from incident_agent.config import load_settings
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.ingest.jsonl import write_dataset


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

    args = parser.parse_args(argv)
    return args.func(args)
