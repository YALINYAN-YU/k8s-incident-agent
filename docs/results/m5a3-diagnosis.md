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

## Diagnostic rerun (paid, arguments recorded)

Same data, model and prompt `rca-v2`, code at the commit after step 2. The 16 `lookback` windows
of seeds 42 and 7, 3 runs each, 6 runs in all. Cost $0.075. The "confirmed" threshold (at least
80% of namespace-only misses never queried the namespace) was fixed before the runs.

| Root line is reachable by | Runs | Cited | Namespace never queried | Queried, not returned | Returned, not cited |
|---|---|---|---|---|---|
| an id the window shows | 30 | 30 | 0 | 0 | 0 |
| the namespace only | 18 | 3 | **15** | 0 | 0 |

**Confirmed: 15 of 15 namespace-only misses never queried the namespace, so the cause is not the
tool.** The 3 runs that did query it all cited the root line (seed 42 W-029 run 2; seed 7 W-030
runs 1 and 3). When the namespace is queried, the line comes back with the default look-back
(the agent always asked for 30 minutes).

What the agent did instead: it looked up the autoscaler, workflow or pod ids it had seen, found a
plausible timeout or similar fault, and answered. In the one run that kept going (W-029 run 2) the
first two lookups showed nothing earlier, and it went on to the namespace. The misses look like
stopping at the first plausible cause, not a failure to use the tool.

As before, 12 of the 15 misses name the right fault type without the root line, all of them
`workflow_timeout`. The `lookback` fault-type scores in M5a.2 should be read with that in mind.

## Limits
- Small numbers: 6 namespace-only windows (3 per seed), 3 runs that queried the namespace.
- The cause is "stops early", not proven to be "would find it if told to look"; that is what the
  next step tests.
- Tool arguments were recorded only from this run on; the 6 runs are a rerun, not the M5a.2 runs.
