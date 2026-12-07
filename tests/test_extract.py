import json
from datetime import UTC, datetime

import pytest

from incident_agent.extract.chunker import event_to_extracted, log_chunks
from incident_agent.extract.fake import FakeLLMClient
from incident_agent.extract.llm_client import (
    CostMeter,
    ExtractionError,
    ExtractionService,
    load_api_key,
)
from incident_agent.extract.runner import run_extraction
from incident_agent.schemas import ChunkExtraction, Record, ResourceIds, Window

T0 = datetime(2025, 3, 1, 8, 0, tzinfo=UTC)


def rec(i, kind="log", text=None, level="ERROR"):
    return Record(
        rec_id=f"L{i:03d}", kind=kind, timestamp=T0, source="autoscaler", level=level,
        resources=ResourceIds(namespace="ml-jobs"),
        text=text or f"2025-03-01T08:00:0{i % 10}Z {level} autoscaler=as-abcdef pod OOMKilled",
    )


def window(n_logs=5, n_events=1, wid="W-001"):
    recs = [rec(i) for i in range(n_logs)]
    recs += [rec(100 + i, "event", "BackOff: restarting", "WARN") for i in range(n_events)]
    return Window(window_id=wid, start=T0, end=T0, n_seeds=2, keys={}, records=recs)


def svc(client, tmp_path=None, retries=2, model="m"):
    meter = CostMeter({"m": {"input": 1.0, "output": 2.0}})
    return ExtractionService(client, model=model, meter=meter, validation_retries=retries,
                             cache_dir=tmp_path), meter


def test_chunking_skips_events_and_respects_size():
    w = window(n_logs=5, n_events=2)
    chunks = log_chunks(w, 2)
    assert [len(c) for c in chunks] == [2, 2, 1]
    assert all(r.kind == "log" for c in chunks for r in c)


def test_event_adapter_is_structured():
    e = event_to_extracted(rec(1, "event", "FailedScheduling: 0/3 nodes", "WARN"))
    assert e.event_type == "k8s_failed_scheduling" and e.failure_reason == "failed_scheduling"
    assert e.level == "WARN" and e.timestamp.endswith("Z")


def test_fake_extraction_is_schema_valid_and_ordered():
    s, meter = svc(FakeLLMClient())
    lines, cost = s.extract_chunk([rec(3), rec(1), rec(2)])
    assert [x.line_id for x in lines] == ["L003", "L001", "L002"]
    assert lines[0].event_type == "pod_oom_killed" and lines[0].autoscaler_id == "as-abcdef"
    assert cost > 0 and meter.calls == 1


def test_malformed_json_is_retried_with_error_fed_back():
    fake = FakeLLMClient(scripted=["{not json"])
    s, meter = svc(fake)
    lines, _ = s.extract_chunk([rec(1)])
    assert len(lines) == 1 and fake.calls == 2 and meter.validation_retries == 1
    retry_msgs = fake.seen[1]
    assert retry_msgs[1]["role"] == "assistant" and "invalid" in retry_msgs[2]["content"]


def test_wrong_line_ids_trigger_retry_then_fail():
    bad = ChunkExtraction(lines=[]).model_dump_json()
    fake = FakeLLMClient(scripted=[bad, bad, bad])
    s, _ = svc(fake, retries=2)
    with pytest.raises(ExtractionError, match="line ids mismatch"):
        s.extract_chunk([rec(1)])
    assert fake.calls == 3


def test_bad_timestamp_rejected():
    bad = json.loads(FakeLLMClient._answer("[L001] x"))
    bad["lines"][0]["timestamp"] = "yesterday"
    fake = FakeLLMClient(scripted=[json.dumps(bad)])
    s, _ = svc(fake)
    s.extract_chunk([rec(1)])
    assert fake.calls == 2


def test_cache_hit_costs_nothing_and_skips_client(tmp_path):
    fake = FakeLLMClient()
    s, meter = svc(fake, tmp_path)
    first, c1 = s.extract_chunk([rec(1), rec(2)])
    second, c2 = s.extract_chunk([rec(1), rec(2)])
    assert first == second and c1 > 0 and c2 == 0
    assert fake.calls == 1 and meter.cache_hits == 1


def test_cache_key_depends_on_model_and_chunk(tmp_path):
    a, _ = svc(FakeLLMClient(), tmp_path, model="m")
    b, _ = svc(FakeLLMClient(), tmp_path, model="other")
    assert a.cache_key([rec(1)]) != b.cache_key([rec(1)])
    assert a.cache_key([rec(1)]) != a.cache_key([rec(2)])


def test_corrupt_cache_entry_falls_back_to_live_call(tmp_path):
    fake = FakeLLMClient()
    s, _ = svc(fake, tmp_path)
    (tmp_path / f"{s.cache_key([rec(1)])}.json").write_text("garbage")
    lines, _ = s.extract_chunk([rec(1)])
    assert len(lines) == 1 and fake.calls == 1


def test_runner_processes_windows_concurrently_and_isolates_failures():
    bad = ChunkExtraction(lines=[]).model_dump_json()
    fake = FakeLLMClient(scripted=[bad, bad, bad])  # first window's chunk burns the script
    s, _ = svc(fake, retries=2)
    wins = [window(wid="W-001"), window(wid="W-002")]
    res = run_extraction(s, wins, workers=1, chunk_lines=40)
    assert res[0].extraction.error and not res[1].extraction.error
    assert len(res[1].extraction.lines) == 6  # 5 logs + 1 event
    res = run_extraction(s, wins, workers=4, chunk_lines=2)
    assert [r.extraction.window_id for r in res] == ["W-001", "W-002"]
    assert all(r.extraction.n_chunks == 3 for r in res)


def test_cost_meter_pricing():
    m = CostMeter({"m": {"input": 1.0, "output": 2.0}})
    from incident_agent.extract.llm_client import LLMReply
    m.add("m", LLMReply("", 1_000_000, 500_000))
    assert m.total_cost == pytest.approx(2.0)


def test_api_key_from_env_then_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nANTHROPIC_API_KEY='from-file'\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert load_api_key(env) == "from-file"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    assert load_api_key(env) == "from-env"
    env.write_text("ANTHROPIC_API_KEY=\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert load_api_key(env) is None


# --- taxonomy-constrained extraction -------------------------------------------------------
def test_constrained_schema_is_a_closed_enum_with_other():
    from incident_agent.extract.schema import constrained_model, llm_event_types
    from incident_agent.mapping.taxonomy import load_taxonomy

    tax = load_taxonomy("config/taxonomy.yaml")
    line = constrained_model(tax).model_json_schema()["$defs"]["ConstrainedLine"]["properties"]
    et = line["event_type"]["enum"]
    assert "other" in et and "noise" in et and "sync_stuck" in et
    assert "pod_started" not in et  # k8s-adapter-only ids are not offered for log lines
    assert [i for i, _ in llm_event_types(tax)] == et[:-1]
    fr = next(x["enum"] for x in line["failure_reason"]["anyOf"] if "enum" in x)
    assert "job_not_started" in fr and "other" in fr
    assert {"type": "null"} in line["failure_reason"]["anyOf"]


def test_constrained_model_rejects_unknown_labels():
    from pydantic import ValidationError

    from incident_agent.extract.schema import constrained_model
    from incident_agent.mapping.taxonomy import load_taxonomy

    m = constrained_model(load_taxonomy("config/taxonomy.yaml"))
    base = dict(line_id="L1", timestamp=None, level=None, pod=None,
                autoscaler_id=None, workflow_id=None)
    ok = {"lines": [{**base, "event_type": "sync_stuck", "failure_reason": None}]}
    assert m.model_validate(ok)
    bad = {"lines": [{**base, "event_type": "status_drift", "failure_reason": None}]}
    with pytest.raises(ValidationError):
        m.model_validate(bad)


def test_system_prompt_lists_every_offered_id_and_no_namespace():
    from incident_agent.extract.prompts import SYSTEM, build_system
    from incident_agent.extract.schema import llm_event_types, llm_reasons
    from incident_agent.mapping.taxonomy import load_taxonomy

    tax = load_taxonomy("config/taxonomy.yaml")
    sp = build_system(tax)
    for i, d in llm_event_types(tax) + llm_reasons(tax):
        assert f"- {i}: {d}" in sp and d
    flat = " ".join(SYSTEM.split())
    assert "Do not output a namespace" in flat


def test_canonical_ids_map_to_themselves_and_other_is_flagged():
    from incident_agent.mapping.taxonomy import load_taxonomy

    tax = load_taxonomy("config/taxonomy.yaml")
    assert tax.event_type("sync_stuck", None) == ("sync_stuck", True)  # not re-derived by regex
    assert tax.event_type("other", "other") == ("noise", False)
    assert tax.failure_reason("job_not_started") == ("job_not_started", True)
    assert tax.failure_reason("other") == ("unmapped", False)


def test_cache_key_depends_on_system_prompt(tmp_path):
    a, _ = svc(FakeLLMClient(), tmp_path)
    b, _ = svc(FakeLLMClient(), tmp_path)
    b.system = "different vocabulary"
    assert a.cache_key([rec(1)]) != b.cache_key([rec(1)])


def test_cost_cap_aborts_the_run():
    from incident_agent.extract.llm_client import CostCapExceeded, LLMReply

    meter = CostMeter({"m": {"input": 1.0, "output": 2.0}}, max_cost=0.001)
    meter.add("m", LLMReply("x", 100, 100))  # $0.0003
    with pytest.raises(CostCapExceeded):
        meter.add("m", LLMReply("x", 5000, 5000))


def test_transform_schema_output_keeps_the_enums():
    """What the API actually receives (after anthropic.transform_schema), not just the model."""
    import anthropic

    from incident_agent.extract.schema import constrained_model
    from incident_agent.mapping.taxonomy import load_taxonomy

    tax = load_taxonomy("config/taxonomy.yaml")
    sent = anthropic.transform_schema(constrained_model(tax))
    props = sent["$defs"]["ConstrainedLine"]["properties"]
    et = props["event_type"]["enum"]
    assert et[-2:] == ["noise", "other"] and "sync_stuck" in et
    fr_any = props["failure_reason"]["anyOf"]
    fr = next(x["enum"] for x in fr_any if "enum" in x)
    assert fr[-1] == "other" and "job_not_started" in fr and {"type": "null"} in fr_any
    assert sent["additionalProperties"] is False
    # the permissive default has no such enum
    loose = anthropic.transform_schema(ChunkExtraction)
    assert "enum" not in str(loose["$defs"]["ExtractedLine"]["properties"]["event_type"])


def _run_cli_extract(monkeypatch, tmp_path, *extra):
    """Run `extract` with a spy in place of AnthropicClient; return what it was given."""
    from incident_agent import cli

    seen = {}

    class Spy(FakeLLMClient):
        def __init__(self, key, **kw):
            super().__init__()
            seen["schema_model"] = kw["schema_model"]

        def complete(self, *, model, system, messages):
            seen["system"] = system
            return super().complete(model=model, system=system, messages=messages)

    monkeypatch.setattr(cli, "AnthropicClient", Spy)
    monkeypatch.setattr(cli, "load_api_key", lambda *a, **k: "test-key")
    wp = tmp_path / "w.jsonl"
    wp.write_text(window(n_logs=2, n_events=0).model_dump_json() + "\n")
    rc = cli.main(["extract", "--windows", str(wp), "--out", str(tmp_path / "o.jsonl"),
                   "--no-cache", *extra])
    assert rc == 0
    return seen


def test_cli_extract_passes_constrained_schema_by_default(monkeypatch, tmp_path):
    seen = _run_cli_extract(monkeypatch, tmp_path)
    fields = seen["schema_model"].model_json_schema()["$defs"]["ConstrainedLine"]["properties"]
    assert "enum" in fields["event_type"] and "other" in fields["event_type"]["enum"]
    assert "namespace" not in fields
    assert "event_type ids:" in seen["system"] and "- other: none of the above" in seen["system"]


def test_cli_extract_free_form_uses_permissive_schema(monkeypatch, tmp_path):
    from incident_agent.extract.prompts import SYSTEM

    seen = _run_cli_extract(monkeypatch, tmp_path, "--free-form")
    props = seen["schema_model"].model_json_schema()["$defs"]["LineSchema"]["properties"]
    assert "enum" not in str(props["event_type"]) and seen["system"] == SYSTEM
    assert "namespace" not in props


def test_namespace_schema_excludes_namespace_in_both_modes():
    import anthropic

    from incident_agent.extract.schema import constrained_model, freeform_model
    from incident_agent.mapping.taxonomy import load_taxonomy

    for m in (constrained_model(load_taxonomy("config/taxonomy.yaml")), freeform_model()):
        sent = anthropic.transform_schema(m)
        (line,) = sent["$defs"].values()
        assert "namespace" not in line["properties"]
        assert "namespace" not in line["required"]


def test_namespace_comes_from_the_parsed_record_not_the_model():
    """A JSON temporal line carries "namespace"; the model's own value (even a wrong or missing
    one) is replaced by the parser's. A line with no namespace gets null."""
    from incident_agent.extract.namespace import with_parsed_namespace
    from incident_agent.ingest.parse import parse_resources

    raw = ('{"ts":"2025-03-01T23:32:40.155Z","level":"error","logger":"temporal.worker",'
           '"namespace":"batch","workflow_id":"wf-4dbcecc2","msg":"ActivityTimeout"}')
    plain = "2025/03/01 19:48:28 [WARN] jobtemplate-reconciler: waiting for pod to be scheduled"
    recs = [
        Record(rec_id="L1", kind="log", timestamp=T0, source="temporal", level="ERROR",
               resources=parse_resources(raw), text=raw),
        Record(rec_id="L2", kind="log", timestamp=T0, source="job_template", level="WARN",
               resources=parse_resources(plain), text=plain),
    ]
    assert recs[0].resources.namespace == "batch" and recs[1].resources.namespace is None
    llm = [
        ChunkExtraction.model_validate_json(FakeLLMClient._answer("[L1] x")).lines[0]
        .model_copy(update={"line_id": "L1", "namespace": None}),  # model missed it
        ChunkExtraction.model_validate_json(FakeLLMClient._answer("[L2] x")).lines[0]
        .model_copy(update={"line_id": "L2", "namespace": "team-alpha"}),  # model inferred one
    ]
    out = with_parsed_namespace(llm, recs)
    assert [x.namespace for x in out] == ["batch", None]


def test_run_extraction_applies_parsed_namespace():
    w = window(n_logs=3, n_events=0)  # rec() records carry namespace="ml-jobs"
    s, _ = svc(FakeLLMClient())
    (res,) = run_extraction(s, [w], workers=1, chunk_lines=10)
    assert {x.namespace for x in res.extraction.lines} == {"ml-jobs"}
