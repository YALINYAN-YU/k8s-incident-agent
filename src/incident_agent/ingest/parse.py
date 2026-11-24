"""Cheap, deterministic field extraction used for windowing (no LLM).

Only pulls what is explicitly present: level, and resource ids by pattern. Namespaces are
matched from explicit forms (`ns=x`, JSON "namespace") or, for known namespaces, phrases
like "in <ns>". The LLM extraction stage later handles everything semantic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from incident_agent.schemas import Level, ResourceIds

_LEVEL_TEXT = re.compile(r"(?<![A-Za-z])(DEBUG|INFO|WARN|ERROR)(?![A-Za-z])")
_LEVEL_JSON = re.compile(r'"level":"([A-Za-z]+)"')
_LEVELS: dict[str, Level] = {
    "debug": "DEBUG", "info": "INFO", "warn": "WARN", "warning": "WARN", "error": "ERROR",
}

_ASID = re.compile(r"\bas-[0-9a-f]{6}\b")
_WF = re.compile(r"\bwf-[0-9a-f]{8}\b")
_POD = re.compile(r"\bjt-[a-z]+-[0-9a-f]{8}-[0-9a-f]{5}\b")
_NS_EXPLICIT = (
    re.compile(r"\bns=([\w-]+)"),
    re.compile(r'"namespace":"([\w-]+)"'),
)


def parse_level(raw: str) -> Level | None:
    m = _LEVEL_JSON.search(raw)
    if m:
        return _LEVELS.get(m.group(1).lower())
    m = _LEVEL_TEXT.search(raw)
    return _LEVELS.get(m.group(1).lower()) if m else None


def explicit_namespace(raw: str) -> str | None:
    for rx in _NS_EXPLICIT:
        if m := rx.search(raw):
            return m.group(1)
    return None


def namespace_phrase_regex(known: Iterable[str]) -> re.Pattern | None:
    names = sorted({re.escape(n) for n in known}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(r"\b(?:in|namespace) (" + "|".join(names) + r")\b")


def parse_resources(raw: str, ns_phrase: re.Pattern | None = None) -> ResourceIds:
    ns = explicit_namespace(raw)
    if ns is None and ns_phrase is not None and (m := ns_phrase.search(raw)):
        ns = m.group(1)
    asid, wf, pod = _ASID.search(raw), _WF.search(raw), _POD.search(raw)
    return ResourceIds(
        namespace=ns,
        pod=pod.group(0) if pod else None,
        autoscaler_id=asid.group(0) if asid else None,
        workflow_id=wf.group(0) if wf else None,
    )
