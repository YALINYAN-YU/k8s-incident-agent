"""Offline stand-in for the LLM: regex extraction behind the same LLMClient interface.

Used by tests and `extract --fake` to exercise the whole pipeline without an API key or cost.
`scripted` lets tests inject malformed replies before the real ones.
"""

from __future__ import annotations

import re
import threading

from incident_agent.extract.llm_client import LLMReply
from incident_agent.ingest.parse import parse_level, parse_resources
from incident_agent.ingest.timestamps import parse_timestamp
from incident_agent.schemas import ChunkExtraction, ExtractedLine

_LINE = re.compile(r"^\[([^\]]+)\] (.*)$")
_RULES = (
    (r"oom|out of memory", "pod_oom_killed", "oom"),
    (r"unschedulable|insufficient|failedscheduling", "scheduling_failed", "insufficient_resources"),
    (r"scale[- ]?up.*fail|failed to scale", "scale_up_failed", "scale_failure"),
    (r"timed? ?out|timeout", "activity_timeout", "timeout"),
    (r"stale", "status_sync_stale", None),
)


class FakeLLMClient:
    def __init__(self, scripted: list[str] | None = None):
        self.scripted = list(scripted or [])
        self.calls = 0
        self.seen: list[list[dict]] = []
        self._lock = threading.Lock()

    def complete(self, *, model: str, system: str, messages: list[dict]) -> LLMReply:
        with self._lock:
            self.calls += 1
            self.seen.append(messages)
            scripted = self.scripted.pop(0) if self.scripted else None
        text = scripted if scripted is not None else self._answer(messages[0]["content"])
        return LLMReply(text, input_tokens=len(messages[0]["content"]) // 4,
                        output_tokens=len(text) // 4)

    @staticmethod
    def _answer(user: str) -> str:
        out = []
        for line in user.splitlines():
            m = _LINE.match(line)
            if not m:
                continue
            lid, raw = m.groups()
            ts = parse_timestamp(raw)
            res = parse_resources(raw)
            etype, reason = "log_line", None
            for rx, e, r in _RULES:
                if re.search(rx, raw, re.I):
                    etype, reason = e, r
                    break
            out.append(ExtractedLine(
                line_id=lid, timestamp=ts.isoformat().replace("+00:00", "Z") if ts else None,
                level=parse_level(raw), event_type=etype, failure_reason=reason,
                namespace=res.namespace, pod=res.pod, autoscaler_id=res.autoscaler_id,
                workflow_id=res.workflow_id,
            ))
        return ChunkExtraction(lines=out).model_dump_json()
