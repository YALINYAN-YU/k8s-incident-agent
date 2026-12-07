"""Constrain the extractor to the taxonomy.

`constrained_model` builds the output schema sent to the API: `event_type` and `failure_reason`
become enums of the taxonomy ids plus "other" (the fallback for anything outside it). The
permissive `ExtractedLine` stays the in-pipeline type: K8s events and other sources use
free-form labels, and the validated reply is parsed with it.

`namespace` is never asked of the model: it is filled from the line's parsed record
(`extract/namespace.py`), so it is absent from both API schemas.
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


LLM_EXCLUDED_FIELDS = frozenset({"namespace"})


def _llm_fields() -> dict:
    return {
        n: (f.annotation, f) for n, f in ExtractedLine.model_fields.items()
        if n not in LLM_EXCLUDED_FIELDS
    }


def _chunk(line: type[BaseModel]) -> type[BaseModel]:
    return create_model(
        "ChunkSchema", __config__=ConfigDict(extra="forbid"), lines=(list[line], ...)
    )


def freeform_model() -> type[BaseModel]:
    """API schema without a taxonomy: free-form labels, no namespace."""
    return _chunk(create_model("LineSchema", __config__=ConfigDict(extra="forbid"),
                               **_llm_fields()))


def constrained_model(tax: Taxonomy) -> type[BaseModel]:
    et = Literal[tuple([i for i, _ in llm_event_types(tax)] + [OTHER])]  # type: ignore[valid-type]
    fr = Literal[tuple([i for i, _ in llm_reasons(tax)] + [OTHER])]  # type: ignore[valid-type]
    fields = {**_llm_fields(), "event_type": (et, ...), "failure_reason": (fr | None, ...)}
    line = create_model("ConstrainedLine", __config__=ConfigDict(extra="forbid"), **fields)
    return _chunk(line)
