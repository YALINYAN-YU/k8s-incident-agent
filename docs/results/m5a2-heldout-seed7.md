# M5a.2: held-out check (hard data, seed 7)

Run after the seed 42 runs, with the same code and prompt (`87f99cf`, `rca-v2`,
`claude-haiku-5-5`) and no changes in between. **One agent run**, so no measure of variation.
40 windows: 32 fault, 8 noise-only. Raw scores:
[m5a2-heldout-seed7.json](m5a2-heldout-seed7.json).

| | Rule | Earliest line | Agent |
|---|---|---|---|
| Fault type correct (of 32) | 25 | 7 | 31 |
| Component correct (of 32) | 25 | 7 | 30 |
| Noise answered as null | 8/8 | 8/8 | 8/8 |
| Root line cited (of 32) | 24 | 7 | 30 |
| Evidence precision | 100% | 43% | 94% |
| Distractor lines cited | 0 | 18 | 8 |
| `lookback`: fault type (of 8) | 1 | 0 | 7 |
| `lookback`: root cited (of 8) | 0 | 0 | 6 |

The pattern matches seed 42. The two missed root lines are again in windows where only a namespace
lookup reaches them. The agent cited one line id that no tool had returned.

A new seed changes the incidents, ids, timing and phrasing choices, but **not the message templates
or the way the data was made hard**. It guards against tuning to particular incidents, not against
the data being unlike real logs.
