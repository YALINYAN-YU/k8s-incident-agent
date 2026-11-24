"""Normalise free-form extracted event types / failure reasons into the taxonomy
(config/taxonomy.yaml). Pure rules, no LLM."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from incident_agent.schemas import ExtractedLine

DEFAULT_TAXONOMY_PATH = Path("config/taxonomy.yaml")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def normalize_text(s: str) -> str:
    """'OOMKilled' / 'pod_oom_killed' -> 'oom killed' / 'pod oom killed'."""
    return re.sub(r"[^a-z0-9]+", " ", _CAMEL.sub(" ", s).lower()).strip()


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


class EventTypeRule(BaseModel):
    id: str
    match: list[str]
    requires_reason: bool = False
    reason_match: list[str] = Field(default_factory=list)  # reason must also match, if set


class ReasonRule(BaseModel):
    id: str
    category: str
    match: list[str]


class Taxonomy(BaseModel):
    default_event_type: str = "noise"
    event_types: list[EventTypeRule]
    k8s_reasons: dict[str, str] = Field(default_factory=dict)
    failure_reasons: list[ReasonRule]
    unmapped_reason: str = "unmapped"
    unmapped_category: str = "other"

    @property
    def categories(self) -> dict[str, str]:
        return {r.id: r.category for r in self.failure_reasons}

    def event_type(self, event_type: str, failure_reason: str | None) -> tuple[str, bool]:
        """Return (canonical event type, matched). Unmatched labels get the default."""
        if event_type.startswith("k8s_") and (key := event_type[4:]) in self.k8s_reasons:
            return self.k8s_reasons[key], True
        et = normalize_text(event_type)
        rs = normalize_text(failure_reason) if failure_reason else ""
        text = f"{et} {rs}".strip()
        for rule in self.event_types:
            if rule.requires_reason and not rs:
                continue
            if rule.reason_match and not _any(rule.reason_match, rs):
                continue
            if _any(rule.match, text):
                return rule.id, True
        return self.default_event_type, False

    def failure_reason(self, reason: str | None) -> tuple[str | None, bool]:
        if not reason:
            return None, True
        text = normalize_text(reason)
        for rule in self.failure_reasons:
            if _any(rule.match, text):
                return rule.id, True
        return self.unmapped_reason, False

    def category(self, canonical_reason: str | None) -> str | None:
        if canonical_reason is None:
            return None
        return self.categories.get(canonical_reason, self.unmapped_category)

    def map_line(self, x: ExtractedLine) -> MappedLine:
        et, et_ok = self.event_type(x.event_type, x.failure_reason)
        fr, fr_ok = self.failure_reason(x.failure_reason)
        return MappedLine(
            line_id=x.line_id, event_type=et, failure_reason=fr, failure_category=self.category(fr),
            event_type_matched=et_ok, failure_reason_matched=fr_ok,
        )


class MappedLine(BaseModel):
    line_id: str
    event_type: str
    failure_reason: str | None
    failure_category: str | None
    event_type_matched: bool
    failure_reason_matched: bool


def load_taxonomy(path: Path | str | None = None) -> Taxonomy:
    p = Path(path) if path else DEFAULT_TAXONOMY_PATH
    return Taxonomy.model_validate(yaml.safe_load(p.read_text()))
