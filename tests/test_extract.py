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
