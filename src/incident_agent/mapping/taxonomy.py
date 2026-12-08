"""Normalise free-form extracted event types / failure reasons into the taxonomy
(config/taxonomy.yaml). Pure rules, no LLM."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from incident_agent.schemas import ExtractedLine

DEFAULT_TAXONOMY_PATH = Path("config/taxonomy.yaml")
OTHER = "other"  # the constrained extractor's out-of-vocabulary fallback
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
    event_only: bool = False  # match the event type alone, ignoring the failure reason
    k8s_only: bool = False  # emitted by the K8s Event adapter; not offered to the LLM
    description: str = ""  # definition shown to the LLM
    reason_match: list[str] = Field(default_factory=list)  # reason must also match, if set


class ReasonRule(BaseModel):
    id: str
    category: str
    match: list[str]
    description: str = ""


class Label(BaseModel):
    id: str
    description: str = ""


class Taxonomy(BaseModel):
    default_event_type: str = "noise"
    noise_description: str = ""
    event_types: list[EventTypeRule]
    k8s_reasons: dict[str, str] = Field(default_factory=dict)
    failure_reasons: list[ReasonRule]
    unmapped_reason: str = "unmapped"
    unmapped_category: str = "other"
    fault_types: list[Label] = Field(default_factory=list)  # RCA agent answers
    components: list[Label] = Field(default_factory=list)

    @property
    def categories(self) -> dict[str, str]:
        return {r.id: r.category for r in self.failure_reasons}

    @property
    def event_type_ids(self) -> list[str]:
        return [r.id for r in self.event_types]

    @property
    def reason_ids(self) -> list[str]:
        return [r.id for r in self.failure_reasons]

    def event_type(self, event_type: str, failure_reason: str | None) -> tuple[str, bool]:
        """Return (canonical event type, matched). Unmatched labels get the default.

        A label that already is a canonical id (the constrained extractor's output) maps to
        itself; the extractor's "other" fallback is reported as unmatched.
        """
        if event_type == OTHER:
            return self.default_event_type, False
        if event_type in self.event_type_ids or event_type == self.default_event_type:
            return event_type, True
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
            if _any(rule.match, et if rule.event_only else text):
                return rule.id, True
        return self.default_event_type, False

    def failure_reason(self, reason: str | None) -> tuple[str | None, bool]:
        if not reason:
            return None, True
        if reason == OTHER:
            return self.unmapped_reason, False
        if reason in self.reason_ids:
            return reason, True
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
