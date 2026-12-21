"""Run the agent over windows. One CostMeter, and so one cost cap, for the whole run."""

from __future__ import annotations

import time
from collections.abc import Callable

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from incident_agent.agent.graph import build_graph, initial_state
from incident_agent.agent.llm import AgentLLM
from incident_agent.agent.prompts import PROMPT_VERSION, build_system, user_message
from incident_agent.agent.schemas import RunRecord, cap_evidence, report_model
from incident_agent.agent.tools import Toolbox
from incident_agent.config import AgentConfig
from incident_agent.extract.llm_client import CostCapExceeded, CostMeter
from incident_agent.mapping.taxonomy import Taxonomy
from incident_agent.schemas import Record, Window


def run_window(
    llm: AgentLLM, cfg: AgentConfig, tax: Taxonomy, records: list[Record], window: Window,
    meter: CostMeter, checkpointer=None, approve: Callable[[dict], dict] | None = None,
) -> RunRecord:
    """Diagnose one window. Only CostCapExceeded propagates; other failures are recorded.

    With cfg.require_approval, `approve(report_dict)` returns the resume value for the review
    node: {"approved": True} or {"approved": False, "feedback": "..."}.
    """
    if cfg.require_approval and approve is None:
        raise ValueError("require_approval needs an approve callback")
    started = time.perf_counter()
    toolbox = Toolbox(records, window, max_rows=cfg.max_rows)
    usage = {"input_tokens": 0, "output_tokens": 0, "cost": 0.0}
    report_type = report_model(tax)
    graph = build_graph(
        llm=llm, model=cfg.model, system=build_system(tax), toolbox=toolbox, meter=meter,
        usage=usage, report_type=report_type, max_tool_calls=cfg.max_tool_calls,
        checkpointer=checkpointer or InMemorySaver(),
        require_approval=cfg.require_approval, max_rejections=cfg.max_rejections,
    )
    state, error = initial_state(user_message(window)), None
    try:
        config = {
            "recursion_limit": cfg.recursion_limit,
            "configurable": {"thread_id": window.window_id},
        }
        step_input = state
        while True:
            for values in graph.stream(step_input, config, stream_mode="values"):
                state = values  # keep the last state, even if a later step raises
            pending = graph.get_state(config).interrupts
            if not pending:
                break
            step_input = Command(resume=approve(pending[0].value))
        error = state["error"]
    except CostCapExceeded:
        raise
    except GraphRecursionError:
        error = f"recursion limit {cfg.recursion_limit} reached"
    except Exception as e:  # one window failing must not stop the run
        error = f"{type(e).__name__}: {e}"[:300]
    report, dropped = None, 0
    if error is None and state["report"] is not None:
        report = report_type.model_validate(state["report"])
    if report is not None:
        report, dropped = cap_evidence(report)
    return RunRecord(
        window_id=window.window_id,
        status="ok" if report is not None else "error",
        report=report.model_dump() if report else None,
        error=error if report is None else None,
        unseen_evidence=[x for x in report.evidence if x not in toolbox.seen] if report else [],
        tool_calls=state["tool_calls"],
        tools_used=state["tools_used"],
        calls=state["calls"],
        prompt_version=PROMPT_VERSION,
        evidence_dropped=dropped,
        latency_s=time.perf_counter() - started,
        **usage,
    )


def run_agent(
    llm: AgentLLM, cfg: AgentConfig, tax: Taxonomy, records: list[Record],
    windows: list[Window], meter: CostMeter, approve: Callable[[dict], dict] | None = None,
) -> list[RunRecord]:
    """One record per window. Once the cap is hit, the remaining windows are errors."""
    out: list[RunRecord] = []
    for i, window in enumerate(windows):
        try:
            out.append(run_window(llm, cfg, tax, records, window, meter, approve=approve))
        except CostCapExceeded as e:
            out += [
                RunRecord(window_id=w.window_id, status="error", error=f"cost cap: {e}",
                          prompt_version=PROMPT_VERSION)
                for w in windows[i:]
            ]
            break
    return out
