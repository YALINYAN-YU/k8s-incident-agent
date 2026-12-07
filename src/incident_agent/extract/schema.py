"""Constrain the extractor to the taxonomy.

`constrained_model` builds the output schema sent to the API: `event_type` and `failure_reason`
become enums of the taxonomy ids plus "other" (the fallback for anything outside it). The
permissive `ExtractedLine` stays the in-pipeline type: K8s events and other sources use
free-form labels, and the validated reply is parsed with it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, create_model

from incident_agent.mapping.taxonomy import OTHER, Taxonomy
from incident_agent.schemas import ExtractedLine


def llm_event_types(tax: Taxonomy) -> list[tuple[str, str]]:
    """(id, definition) offered for log lines: not the K8s-adapter-only ids."""
    out = [(r.id, r.description) for r in tax.event_types if not r.k8s_only]
    return out + [(tax.default_event_type, tax.noise_description)]


def llm_reasons(tax: Taxonomy) -> list[tuple[str, str]]:
    return [(r.id, r.description) for r in tax.failure_reasons]


def constrained_model(tax: Taxonomy) -> type[BaseModel]:
    et = Literal[tuple([i for i, _ in llm_event_types(tax)] + [OTHER])]  # type: ignore[valid-type]
    fr = Literal[tuple([i for i, _ in llm_reasons(tax)] + [OTHER])]  # type: ignore[valid-type]
    line = create_model(
        "ConstrainedLine",
        __base__=ExtractedLine,
        __config__=ConfigDict(extra="forbid"),
        event_type=(et, ...),
        failure_reason=(fr | None, ...),
    )
    return create_model(
        "ConstrainedChunk", __config__=ConfigDict(extra="forbid"), lines=(list[line], ...)
    )
