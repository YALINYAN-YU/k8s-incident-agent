# Key decisions

**Who** says where a decision came from: **Me** is the project author (a requirement, or a change
requested at plan review). **Claude** is a choice Claude Code proposed, which I approved with the
plan or accepted afterwards.

## Foundations (milestones 1-4)

| Decision | Why | Who |
|---|---|---|
| Synthetic data only, from a seeded generator | No real company logs; faults come with ground truth | Me |
| Data loading behind a `DataSource` interface | Other sources can be added without touching the pipeline | Me |
| Varied phrasings, noise lines, missing fields, mixed timestamps | So a regex baseline does not trivially reach 100% | Me |
| Fake LLM first, then a small live run; cost estimated before larger ones | Control spend and catch bugs without paying | Me |
| Extraction output constrained to taxonomy enums (I asked for the comparison with more synonym rules) | Free-form labels did not match the taxonomy; `failure_reason` F1 rose from 0.56 to 0.79 on seed 42 | Claude |
| Namespace comes from the parser, not the model | Deterministic, and null when unsure; F1 1.000 on both seeds | Me |

## M5a: the RCA agent

The first plan had four tools and runbook retrieval. I made these seven corrections before any
agent code was written.

| # | Decision | Why | Who |
|---|---|---|---|
| 1 | Tools return only `line_id`, `timestamp`, `text` | Root/symptom/benign tags are the answers; they are for eval only | Me |
| 2 | `root_cause` may be `null` | Noise-only incidents have no root cause, and inventing one is an error | Me |
| 3 | `fault_type` and `component` are taxonomy enums; evidence is a list of line_ids | Answers can be scored exactly and traced to lines | Me |
| 4 | Recursion limit and max tool calls; Haiku by default; model set in config | Bound loops and cost; change model without code changes | Me |
| 5 | Unit tests use a scripted fake LLM | Tests are free, offline and repeatable | Me |
| 6 | Two or three tools with clear docstrings (two were built) | A small surface; runbook retrieval and extra tools were dropped | Me |
| 7 | Prompt says to trace back to the earliest anomaly | The loudest message is usually a downstream symptom | Me |

| Decision | Why | Who |
|---|---|---|
| Two baselines: a rule baseline, and "earliest error/warning line is the root cause" | The rule shows what needs no LLM; earliest-line exposes data that is too easy because the root always comes first | Me |
| The cost cap covers a whole run, not each window | A per-window cap does not limit total spend | Me |

## M5a.2: a harder test

| Decision | Why | Who |
|---|---|---|
| Keep the easy data unchanged and add a hard variant: a distractor warning before the root, root lines outside the window, root not always first | Easy data could not show whether the agent does more than read the first warning | Me |
| Four equal groups (`plain`, `distractor`, `symptom_first`, `lookback`); half of noise incidents also get a distractor | Each difficulty is scored separately against a control; a distractor alone must not signal a fault | Claude |
| At most 5 evidence line_ids, for agent and baselines | Long lists inflate "root line cited" (the agent cited 144 lines against the rule's 32) | Me |
| Extra ids are dropped and counted, not treated as an error | A long list should not turn a correct diagnosis into a failure | Claude |
| Three agent runs per dataset | One run says nothing about variation | Me |
| Prompt, code and data frozen before the first hard run | So results cannot be tuned towards | Claude |
| Held-out check on seed 7, reported separately | Checks the pattern on a second set of incidents that no agent run had seen (generator tests had checked its structure) | Me |
| Correct the M5a baseline numbers with a note, keeping the original table | The baselines had read an old free-form extraction, so they were too low and the agent's lead is unreliable | Claude |

## M5b step 2: in-memory checkpointer

| Decision | Why | Who |
|---|---|---|
| `run_window` uses `InMemorySaver`, `thread_id` = window_id; a caller may pass its own saver | Per-step state can be read after a run (`get_state`, `get_state_history`); SQLite comes later | Me |
| `State.report` holds `model_dump()`, not the model; `run_window` rebuilds the model | `report_model()` classes come from `create_model` and can't be imported by name, so a checkpoint loaded them as a dict with a "will be blocked" warning | Me |

Not in State, so **not restored if a run is resumed** (known, not fixed): the `usage` dict (tokens and
cost restart at 0); `CostMeter` spend (the cap only sees spend after the resume); `Toolbox.seen`
(`unseen_evidence` would flag lines the model already saw); the `started` timer (`latency_s`); and
the closure args (`llm`, `toolbox`, `system`, `model`, `max_tool_calls`), which the caller must
rebuild identically. Moving `usage` and `seen` into State is the likely fix.

## M5b step 3: human approval

| Decision | Why | Who |
|---|---|---|
| Opt-in `require_approval` (default off); a `review` node after `validate` calls `interrupt(report)` | A person can check a diagnosis before it is final; off, the graph is unchanged | Me |
| `review` does nothing before `interrupt()` | The node re-runs from its first line on resume, so anything earlier (spend, counters) would happen twice | Me |
| At most 2 rejections (`max_rejections`); one more reject ends the window as an error | Each rejection costs a full agent turn, the tool budget is shared so a rewrite mostly re-reasons over lines already read, and an uncapped loop has no end. A report is never made final without an approve | Claude |
| Reject clears the report, resets the bad-JSON re-ask, and sends the feedback as a user message | The new report is judged like a fresh one | Claude |
| `agent-run --approve` asks in the terminal | Smallest way to try it; no new dependency | Me |

Known: with approval on, `latency_s` includes the time a person took to answer.

## Deferred

| Decision | Why | Who |
|---|---|---|
| Auto-remediation waits for a later version | The agent is read-only and has been measured only on synthetic data; acting on a wrong diagnosis can make an incident worse. Suggested next steps as text are not built either | Me |
| Checkpointer, interrupts and LangSmith are milestone 5b | Version A is the smallest loop that can be evaluated | Me |
