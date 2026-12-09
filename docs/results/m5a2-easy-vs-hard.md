# M5a.2: easy vs hard data (seed 42)

`claude-haiku-5-5`, effort `low`, prompt `rca-v2` (evidence capped at 5), code and data frozen at
`87f99cf`. 40 incidents per dataset (32 fault, 8 noise-only), run on 2026-12-08. Three agent runs
per dataset; the baselines read one extraction run per dataset. Raw scores:
[m5a2-easy-vs-hard.json](m5a2-easy-vs-hard.json). Held-out seed:
[m5a2-heldout-seed7.md](m5a2-heldout-seed7.md).

Easy has 39 scorable windows (one noise incident forms no window); hard has 40. Both also have one
leftover window fragment, which is not scored.

## Overall

Agent values are the mean of 3 runs, with min-max where the runs differ.

| | Easy: rule | Easy: earliest | Easy: agent | Hard: rule | Hard: earliest | Hard: agent |
|---|---|---|---|---|---|---|
| Fault type correct (of 32) | 32 | 30 | 32 | 25 | 8 | 30.7 (30-31) |
| Component correct (of 32) | 32 | 30 | 32 | 25 | 8 | 30.7 (30-31) |
| Noise answered as null | 7/7 | 7/7 | 7/7 | 8/8 | 8/8 | 8/8 |
| Root line cited (of 32) | 32 | 30 | 32 | 24 | 8 | 29 |
| Evidence precision | 100% | 95% | 99.6% (99.5-100) | 97% | 48% | 95% (94-95) |
| Distractor lines cited | 0 | 0 | 0 | 0 | 19 | 7.3 (7-8) |
| Error runs | 0 | 0 | 0 | 0 | 0 | 0 |

## Hard data by group (8 fault incidents each)

| Group | Fault type: rule | earliest | agent | Root cited: rule | earliest | agent |
|---|---|---|---|---|---|---|
| plain | 8 | 8 | 8 | 8 | 8 | 8 |
| distractor | 8 | 0 | 8 | 8 | 0 | 8 |
| symptom_first | 8 | 0 | 7.7 (7-8) | 8 | 0 | 8 |
| lookback | 1 | 0 | 7 | 0 | 0 | 5 |

## Reading the results

- **Easy data does not separate the agent from the rule baseline:** both get 32/32.
- **The agent's lead on hard data comes entirely from `lookback`,** where the root line is outside
  the window. The rule baseline sees only the window, so this shows what the lookback tool adds,
  not that the agent reasons better over the same lines.
- **`distractor` and `symptom_first` defeat only the earliest-line baseline.** The rule baseline
  ignores order, so it is unaffected. Neither group tests the agent against it.
- **The agent is distracted sometimes:** it cites about 7 distractor lines per run, though this
  rarely changes the fault type.
- **Its misses are consistent.** Every wrong fault type was answered as `workflow_timeout`. The same
  three `lookback` windows missed the root line in all three runs. In all three, only a namespace
  lookup reaches that line (pod, autoscaler and workflow ids do not). The likely cause is that the
  agent does not search by namespace, but tool arguments are not recorded, so this is unconfirmed.
  See [the M5a.3 diagnosis](m5a3-diagnosis.md).
- **Some correct answers lack proof:** `lookback` has 7 correct fault types but 5 cited root lines.
- The evidence cap was never exceeded, and no agent run cited a line it had not been shown.

## Limits

- The hard data was designed by the same author as the prompt and tools, knowing both. `lookback`
  fits the tool's default 10 minutes.
- 8 incidents per group is small. Three runs measure model variation, not data variation.
- Messages come from the same templates as the easy data.

## Cost

About $0.05 per agent run ($0.049 easy, $0.054 hard) and $0.045 per extraction. Everything for this
milestone, including the held-out seed, cost $0.50 against a $1.00 limit.
