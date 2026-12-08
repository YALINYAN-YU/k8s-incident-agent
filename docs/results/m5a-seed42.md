# M5a: root-cause results on seed 42

> **Correction (2026-12-08): the baseline numbers below are too low.** They were computed from an
> old extraction run with free-form labels (162 of 167 log lines outside the taxonomy), which
> handicapped both baselines. Do not rely on the agent's lead over them. In
> [M5a.2](m5a2-easy-vs-hard.md), with taxonomy-constrained extraction and 40 easy incidents, the
> rule baseline and the agent both score 32/32. These 20 windows were not re-scored.

One live run on 2026-12-08: `claude-haiku-5-5`, effort `low`, prompt `rca-v1`, 20 windows of
synthetic data (16 with a fault, 4 noise-only). Raw scores: [m5a-seed42.json](m5a-seed42.json).

| | Rule baseline | Earliest-line baseline | Agent |
|---|---|---|---|
| Fault type correct | 14/16 | 13/16 | 16/16 |
| Component correct | 14/16 | 13/16 | 16/16 |
| Noise answered as null | 4/4 | 4/4 | 4/4 |
| Root line cited | 14/16 | 15/16 | 16/16 |
| Evidence precision | 100% (32/32) | 85% (17/20) | 98% (141/144) |
| Error runs | 0 | 0 | 0 |
| Tool calls | - | - | 47 |
| Cost (USD) | 0 | 0 | 0.025 |

The agent also cited no line that a tool had not returned. It took 104 s in total.

## Caveats

- **Small sample, one run.** The agent beats the rule baseline by 2 of 16 windows.
- **Easy data.** The generator always emits the root cause first, which is what the prompt tells
  the agent to look for, and why the earliest-line baseline does well.
- **Author bias.** The prompt and fault descriptions were written after reading the generator.
  They were not changed after seeing these results.
- **No held-out test.** Another seed would reuse the same message templates.
- **Long evidence lists.** The agent cited 144 lines against 32 for the rule baseline, so
  "root line cited" is easier for it.

The baselines read an existing local extraction output (`out/extracted.jsonl`, not in the repo),
so their scores depend on that extraction run.

## Reproduce

```bash
python -m incident_agent gen
python -m incident_agent windows
python -m incident_agent extract     # paid; used by the baselines
python -m incident_agent agent-run   # paid
python -m incident_agent eval-rca
```

Model output varies between runs, so exact numbers may differ.
