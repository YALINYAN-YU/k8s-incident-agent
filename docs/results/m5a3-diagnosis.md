# M5a.3: why were lookback root lines missed?

In the `lookback` group the root line is outside the window. M5a.2 guessed that the agent misses it
because it does not search by namespace.

## What the saved M5a.2 runs show (offline, no API calls)

Hard data, seeds 42 (3 runs) and 7 (1 run), prompt `rca-v2`.

| Root line is reachable by | Windows | Agent runs citing it | Fault type right without it |
|---|---|---|---|
| an id the window shows | 10 | 20 of 20 | 0 |
| the namespace only | 6 | 1 of 12 | 7 |

```bash
python -m incident_agent eval-lookback --data data/synthetic-hard \
  --windows out/hard/windows.jsonl --runs out/hard/agent_runs_{1,2,3}.jsonl
```

- **The agent does query namespaces sometimes.** It cited lines that only a namespace query
  returns (seed 7 W-037; seed 42 run 3 W-011), so "never searches by namespace" is wrong as stated.
- **The saved runs cannot explain the misses.** They kept tool names, not arguments or returned
  lines, so "never asked" and "saw it and did not cite it" look the same.
- **`lookback` fault-type scores overstate what was found.** The 7 right-without-the-root answers
  are all `workflow_timeout` (seed 42 W-012 and W-035, seed 7 W-013), which is also what every
  wrong fault type in M5a.2 said.
