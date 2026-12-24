"""The agent loop as a LangGraph: agent, tools and validate nodes."""

from __future__ import annotations

import json
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from incident_agent.agent.llm import AgentLLM
from incident_agent.agent.schemas import RCAReport
from incident_agent.agent.tools import Toolbox, error_result, tool_definitions
from incident_agent.extract.llm_client import CostMeter


class State(TypedDict):
    messages: list[dict]
    tool_calls: int  # calls actually executed
    tools_used: list[str]
    calls: list[dict]  # ToolCall fields, one per executed call
    repaired: bool  # the one re-ask for an invalid report has been used
    report: dict | None  # model_dump(): a create_model class can't be rebuilt from a checkpoint
    error: str | None
    rejections: int  # reports a human has sent back


def initial_state(user: str) -> State:
    return State(
        messages=[{"role": "user", "content": user}],
        tool_calls=0, tools_used=[], calls=[], repaired=False, report=None, error=None,
        rejections=0,
    )


def _tool_uses(message: dict) -> list[dict]:
    if message["role"] != "assistant":
        return []
    return [b for b in message["content"] if b["type"] == "tool_use"]


def build_graph(
    *, llm: AgentLLM, model: str, system: str, toolbox: Toolbox, meter: CostMeter,
    usage: dict, report_type: type[RCAReport], max_tool_calls: int, checkpointer=None,
    require_approval: bool = False, max_rejections: int = 2,
):
    """`usage` is updated in place, so spend is known even when a run fails part way."""
    tools = tool_definitions()

    def agent(state: State) -> dict:
        reply = llm.complete(model=model, system=system, messages=state["messages"], tools=tools)
        usage["input_tokens"] += reply.input_tokens
        usage["output_tokens"] += reply.output_tokens
        usage["cost"] += meter.cost(model, reply.input_tokens, reply.output_tokens)
        meter.add(model, reply)  # raises CostCapExceeded once the whole run is over the cap
        if reply.stop_reason in ("refusal", "max_tokens"):
            return {"error": f"model stopped with stop_reason={reply.stop_reason}"}
        content = reply.content or [{"type": "text", "text": "(empty)"}]
        messages = state["messages"] + [{"role": "assistant", "content": content}]
        return {"messages": messages}

    def validate(state: State) -> dict:
        blocks = state["messages"][-1]["content"]
        text = "".join(b.get("text", "") for b in blocks if b["type"] == "text")
        try:
            return {"report": report_type.model_validate_json(text).model_dump()}
        except ValidationError as e:
            if state["repaired"]:
                return {"error": f"invalid report: {str(e)[:300]}"}
            ask = f"That report was invalid: {str(e)[:500]}\nReply with the corrected JSON."
            messages = state["messages"] + [{"role": "user", "content": ask}]
            return {"messages": messages, "repaired": True}

    def run_tools(state: State) -> dict:
        done, used, results = state["tool_calls"], list(state["tools_used"]), []
        calls = list(state["calls"])
        for call in _tool_uses(state["messages"][-1]):
            if done >= max_tool_calls:
                out = error_result(
                    "tool_budget_exhausted",
                    "No tool calls left. Reply with your report now, using what you have.",
                )
            else:
                done += 1
                used.append(call["name"])
                out = toolbox.call(call["name"], call["input"])
                calls.append({
                    "name": call["name"], "args": call["input"], "ok": out["ok"],
                    "line_ids": [row["line_id"] for row in out.get("rows", [])],
                })
            results.append({
                "type": "tool_result", "tool_use_id": call["id"],
                "content": json.dumps(out), "is_error": not out["ok"],
            })
        messages = state["messages"] + [{"role": "user", "content": results}]
        return {"messages": messages, "tool_calls": done, "tools_used": used, "calls": calls}

    def review(state: State) -> dict:
        answer = interrupt(state["report"])  # first line: the node re-runs from the top on resume
        if answer["approved"]:
            return {}
        if state["rejections"] >= max_rejections:
            return {"report": None, "error": f"report rejected {state['rejections'] + 1} times"}
        ask = (f"A reviewer rejected that report: {answer.get('feedback', '')}\n"
               "Reply with a corrected JSON report.")
        return {
            "report": None, "rejections": state["rejections"] + 1, "repaired": False,
            "messages": state["messages"] + [{"role": "user", "content": ask}],
        }

    def route_after_agent(state: State) -> str:
        if state["error"] is not None:
            return END
        return "tools" if _tool_uses(state["messages"][-1]) else "validate"

    def route_after_validate(state: State) -> str:
        if state["error"] is not None:
            return END
        if state["report"] is not None:
            return "review" if require_approval else END
        return "agent"  # the re-ask

    def route_after_review(state: State) -> str:
        done = state["report"] is not None or state["error"] is not None
        return END if done else "agent"

    # 3 route to decide where to go in the next step

    g = StateGraph(State)
    g.add_node("agent", agent)
    g.add_node("tools", run_tools)
    g.add_node("validate", validate)
    g.add_node("review", review)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route_after_agent, ["tools", "validate", END])
    g.add_edge("tools", "agent")
    g.add_conditional_edges("validate", route_after_validate, ["agent", "review", END])
    g.add_conditional_edges("review", route_after_review, ["agent", END])
    return g.compile(checkpointer=checkpointer)
