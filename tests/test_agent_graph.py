"""The agent loop, driven by scripted replies. No API calls."""

import json
import warnings

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from incident_agent.agent.graph import build_graph, initial_state
from incident_agent.agent.llm import AnthropicAgentClient, ScriptedLLM, ToolReply
from incident_agent.agent.runner import run_agent, run_window
from incident_agent.agent.schemas import RunRecord, report_model
from incident_agent.agent.tools import Toolbox, tool_definitions
from incident_agent.config import AgentConfig, GenConfig, WindowConfig
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.extract.llm_client import CostMeter
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows
from incident_agent.mapping.taxonomy import load_taxonomy

TAX = load_taxonomy("config/taxonomy.yaml")
PRICES = {"claude-haiku-5-5": {"input": 0.10, "output": 0.50}}


@pytest.fixture(scope="module")
def data():
    records, _ = load_records(SyntheticDataSource(GenConfig()))
    return records, build_windows(records, WindowConfig())


def call(name="get_timeline", n=1, **args):
    block = {"type": "tool_use", "id": f"t{n}", "name": name, "input": args}
    return ToolReply([block], "tool_use", 100, 10)


def say(text):
    return ToolReply([{"type": "text", "text": text}], "end_turn", 100, 10)


def report(evidence, cause=None):
    return say(json.dumps({"root_cause": cause, "evidence": evidence, "confidence": "high",
                           "rationale": "r"}))


def run(data, replies, checkpointer=None, **cfg):
    records, windows = data
    llm = ScriptedLLM(replies)
    out = run_window(llm, AgentConfig(**cfg), TAX, records, windows[0], CostMeter(PRICES),
                     checkpointer=checkpointer)
    return llm, out


def last_results(llm):
    return llm.requests[-1][-1]["content"]


def test_tool_call_then_report(data):
    first = data[1][0].records[0].rec_id
    cause = {"fault_type": "oom_kill", "component": "job_template"}
    _, out = run(data, [call(), report([first, "L999999"], cause)])
    assert out.status == "ok" and out.report.root_cause.fault_type == "oom_kill"
    assert out.tool_calls == 1 and out.unseen_evidence == ["L999999"]
    assert out.input_tokens == 200 and out.cost > 0


def test_null_root_cause_is_ok(data):
    _, out = run(data, [report([])])
    assert out.status == "ok" and out.report.root_cause is None


def test_tool_error_reaches_model_and_loop_continues(data):
    llm, out = run(data, [call("nope"), report([])])
    assert last_results(llm)[0]["is_error"] is True and out.status == "ok"


def test_tool_budget_is_enforced(data):
    llm, out = run(data, [call(n=1), call(n=2), report([])], max_tool_calls=1)
    assert out.tool_calls == 1 and out.status == "ok"
    assert "tool_budget_exhausted" in last_results(llm)[0]["content"]


def test_worst_normal_path_fits_the_default_recursion_limit(data):
    replies = [call(n=i) for i in range(7)] + [say("not json"), report([])]
    _, out = run(data, replies)
    assert out.status == "ok" and out.tool_calls == 6


def test_recursion_limit_gives_error_not_null(data):
    _, out = run(data, [call(n=i) for i in range(20)], recursion_limit=6)
    assert out.status == "error" and out.report is None and "recursion" in out.error


def test_invalid_report_is_reasked_once(data):
    llm, out = run(data, [say("not json"), report([])])
    assert out.status == "ok" and "invalid" in llm.requests[-1][-1]["content"]
    _, out = run(data, [say("not json"), say("still not")])
    assert out.status == "error" and "invalid report" in out.error


def test_invalid_report_reask_goes_through_validate(data):
    records, windows = data
    llm = ScriptedLLM([say("not json"), report([])])
    toolbox = Toolbox(records, windows[0], max_rows=40)
    graph = build_graph(
        llm=llm, model="claude-haiku-5-5", system="s", toolbox=toolbox, meter=CostMeter(PRICES),
        usage={"input_tokens": 0, "output_tokens": 0, "cost": 0.0},
        report_type=report_model(TAX), max_tool_calls=6,
    )
    steps = [
        (node, update)
        for chunk in graph.stream(initial_state("go"), stream_mode="updates")
        for node, update in chunk.items()
    ]
    assert [n for n, _ in steps] == ["agent", "validate", "agent", "validate"]
    assert not any("report" in u or "repaired" in u for n, u in steps if n == "agent")
    assert steps[1][1]["repaired"] is True and "invalid" in steps[1][1]["messages"][-1]["content"]
    assert steps[3][1]["report"] is not None


def scripted_graph(data, replies, saver, **kw):
    records, windows = data
    graph = build_graph(
        llm=ScriptedLLM(replies), model="claude-haiku-5-5", system="s",
        toolbox=Toolbox(records, windows[0], max_rows=40), meter=CostMeter(PRICES),
        usage={"input_tokens": 0, "output_tokens": 0, "cost": 0.0},
        report_type=report_model(TAX), max_tool_calls=6, checkpointer=saver, **kw,
    )
    return graph, {"configurable": {"thread_id": windows[0].window_id}}


def test_final_state_is_readable_by_thread_id(data):
    saver = InMemorySaver()
    _, out = run(data, [call(), report([])], checkpointer=saver)
    config = {"configurable": {"thread_id": data[1][0].window_id}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no "unregistered type" warning on load
        values = saver.get_tuple(config).checkpoint["channel_values"]
    assert values["report"] == out.report.model_dump() and values["tool_calls"] == 1


def test_history_shows_agent_tools_agent_validate(data):
    saver = InMemorySaver()
    graph, config = scripted_graph(data, [call(), report([])], saver)
    graph.invoke(initial_state("go"), config)
    history = list(graph.get_state_history(config))
    # one checkpoint per step; each one's `next` is the node that runs from it
    steps = [h for h in reversed(history) if h.metadata["source"] == "loop"]
    assert [h.next for h in steps] == [("agent",), ("tools",), ("agent",), ("validate",), ()]
    final = graph.get_state(config)
    assert final.values["report"] is not None and final.next == ()


def approval_graph(data, replies, **kw):
    graph, config = scripted_graph(data, replies, InMemorySaver(), require_approval=True, **kw)
    return graph, config


def go(graph, config, first=None):
    """Stream to the next pause or the end; return the interrupt value, or None."""
    list(graph.stream(first or initial_state("go"), config, stream_mode="values"))
    pending = graph.get_state(config).interrupts
    return pending[0].value if pending else None


def test_review_pauses_with_the_report(data):
    graph, config = approval_graph(data, [report([], None)])
    value = go(graph, config)
    snap = graph.get_state(config)
    assert value == snap.values["report"] and value["confidence"] == "high"
    assert snap.next == ("review",)


def test_approve_ends_with_the_report(data):
    graph, config = approval_graph(data, [report([])])
    shown = go(graph, config)
    assert go(graph, config, Command(resume={"approved": True})) is None
    snap = graph.get_state(config)
    assert snap.next == () and snap.values["report"] == shown and snap.values["error"] is None


def test_reject_sends_feedback_to_agent_and_a_new_report_returns(data):
    llm_replies = [report([]), report(["L1"])]
    graph, config = approval_graph(data, llm_replies)
    go(graph, config)
    second = go(graph, config, Command(resume={"approved": False, "feedback": "cite the OOM"}))
    assert second["evidence"] == ["L1"]  # a new report, paused at review again
    snap = graph.get_state(config)
    assert snap.values["rejections"] == 1
    sent = [m for m in snap.values["messages"] if m["role"] == "user"][-1]["content"]
    assert "cite the OOM" in sent
    assert go(graph, config, Command(resume={"approved": True})) is None
    assert graph.get_state(config).values["report"]["evidence"] == ["L1"]


def test_rejection_limit_ends_in_error_not_approval(data):
    graph, config = approval_graph(data, [report([]), report([])], max_rejections=1)
    go(graph, config)
    go(graph, config, Command(resume={"approved": False, "feedback": "no"}))
    assert go(graph, config, Command(resume={"approved": False, "feedback": "no"})) is None
    values = graph.get_state(config).values
    assert values["report"] is None and "rejected" in values["error"]


def test_flag_off_never_pauses(data):
    graph, config = scripted_graph(data, [report([])], InMemorySaver())
    assert go(graph, config) is None
    snap = graph.get_state(config)
    assert snap.next == () and snap.values["report"] is not None
    _, out = run(data, [report([])])  # run_window with no approve callback
    assert out.status == "ok"


def test_run_window_with_approval_reject_then_approve(data):
    seen = []

    def approve(rep):
        seen.append(rep)
        return {"approved": len(seen) > 1, "feedback": "again"}

    records, windows = data
    llm = ScriptedLLM([call(), report([]), report(["L9"])])
    out = run_window(llm, AgentConfig(require_approval=True), TAX, records, windows[0],
                     CostMeter(PRICES), approve=approve)
    assert out.status == "ok" and len(seen) == 2 and out.report.evidence == ["L9"]
    with pytest.raises(ValueError):
        run_window(ScriptedLLM([]), AgentConfig(require_approval=True), TAX, records,
                   windows[0], CostMeter(PRICES))


def test_cost_cap_covers_the_whole_run(data):
    records, windows = data
    reply_cost = (100 * 0.10 + 10 * 0.50) / 1e6
    meter = CostMeter(PRICES, max_cost=reply_cost * 1.5)  # one window fits, two do not
    llm = ScriptedLLM([report([]), report([])])
    out = run_agent(llm, AgentConfig(), TAX, records, windows[:3], meter)
    assert [r.status for r in out] == ["ok", "error", "error"]
    assert all("cost cap" in r.error for r in out[1:])


def test_anthropic_request_shape_without_network():
    from anthropic.types import Message

    client = AnthropicAgentClient("test-key", max_tokens=500, effort="low", max_retries=0,
                                  schema_model=report_model(TAX))
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return Message.model_validate({
            "id": "m", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"},
                        {"type": "tool_use", "id": "t1", "name": "get_timeline", "input": {}}],
            "stop_reason": "tool_use", "usage": {"input_tokens": 7, "output_tokens": 3},
        })

    client._client.messages.create = create
    reply = client.complete(model="claude-haiku-5-5", system="s", messages=[],
                            tools=tool_definitions())
    # thinking blocks must be replayed exactly as received
    assert reply.content[0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert (reply.input_tokens, reply.output_tokens) == (7, 3)
    schema = json.dumps(sent["output_config"]["format"]["schema"])
    assert "bad_config_rollout" in schema and "status_sync" in schema and "null" in schema
    assert sent["output_config"]["effort"] == "low" and "temperature" not in sent


def test_evidence_is_capped_and_tools_are_recorded(data):
    ids = [r.rec_id for r in data[1][0].records]
    many = [ids[0]] * 2 + [f"L90000{i}" for i in range(6)]
    llm, out = run(data, [call(), call("get_related_records", n=2, resource_id="x"), report(many)])
    assert out.report.evidence == many[:5] and out.evidence_dropped == 3
    assert out.unseen_evidence == many[2:5]  # judged on what was kept
    assert out.tools_used == ["get_timeline", "get_related_records"] and out.status == "ok"


def test_calls_record_arguments_and_returned_lines(data):
    namespace = data[1][0].keys["namespace"][0]
    replies = [
        call("get_related_records", n=1, resource_id=namespace, minutes_before=20),
        call("get_related_records", n=2, resource_id=""),
        call(n=3),  # over budget: refused, so not recorded
        report([]),
    ]
    _, out = run(data, replies, max_tool_calls=2)
    first, bad = out.calls
    assert first.args == {"resource_id": namespace, "minutes_before": 20} and first.ok
    assert first.line_ids and not bad.ok and bad.line_ids == []
    assert out.tools_used == [c.name for c in out.calls]
    assert out.prompt_version == "rca-v2"


def test_old_run_records_still_load():
    old = RunRecord.model_validate_json('{"window_id": "W-001", "status": "error"}')
    assert old.calls == [] and old.prompt_version == ""
