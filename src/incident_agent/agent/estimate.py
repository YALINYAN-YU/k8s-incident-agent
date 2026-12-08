"""Offline cost estimate for a whole agent run (all windows). No API calls.

Tokens are approximated as characters / 4. `expected` assumes three model calls per window
(timeline, one related-records lookup, report). `worst` assumes every call is used and every
reply hits max_tokens. The cap applies to the total over all windows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from incident_agent.agent.prompts import build_system, user_message
from incident_agent.agent.tools import Toolbox, tool_definitions
from incident_agent.config import AgentConfig
from incident_agent.mapping.taxonomy import Taxonomy
from incident_agent.schemas import Record, Window

CHARS_PER_TOKEN = 4
EXPECTED_CALLS = 3
EXPECTED_OUTPUT_TOKENS = 600  # per model call, thinking included


@dataclass
class Estimate:
    n_windows: int
    expected_usd: float  # total over all windows
    worst_usd: float  # total over all windows

    def summary(self, cap: float) -> str:
        return (
            f"estimate for the whole run ({self.n_windows} windows): "
            f"expected ${self.expected_usd:.4f}, worst case ${self.worst_usd:.4f}; "
            f"total cap ${cap:.2f}"
        )


def estimate_run(
    records: list[Record], windows: list[Window], cfg: AgentConfig, tax: Taxonomy,
    pricing: dict[str, dict[str, float]],
) -> Estimate:
    if cfg.model not in pricing:
        raise ValueError(f"no price for {cfg.model} in config/pricing.yaml: cap cannot be applied")
    price = pricing[cfg.model]
    fixed = len(build_system(tax)) + len(json.dumps(tool_definitions()))
    worst_calls = cfg.max_tool_calls + 3  # allowed calls, one refused, report, one re-ask
    expected = worst = 0.0
    for w in windows:
        base = (fixed + len(user_message(w))) / CHARS_PER_TOKEN
        result = len(json.dumps(Toolbox(records, w, max_rows=cfg.max_rows).get_timeline()))
        result /= CHARS_PER_TOKEN
        for calls, output in ((EXPECTED_CALLS, EXPECTED_OUTPUT_TOKENS),
                              (worst_calls, cfg.max_tokens)):
            # call i re-sends the prompt, i earlier tool results and i earlier replies
            inp = sum(base + i * (result + output) for i in range(calls))
            usd = (inp * price["input"] + calls * output * price["output"]) / 1e6
            if calls == EXPECTED_CALLS and output == EXPECTED_OUTPUT_TOKENS:
                expected += usd
            else:
                worst += usd
    return Estimate(len(windows), expected, worst)
