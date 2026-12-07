"""Namespace comes from the deterministic parser, not the LLM.

`load_records` already parses a namespace per line (`ns=x`, JSON "namespace", or "in <known ns>")
into `Record.resources`. Those values are copied onto the extracted lines; a line with no parsed
namespace gets null.
"""

from __future__ import annotations

from incident_agent.schemas import ExtractedLine, Record


def with_parsed_namespace(lines: list[ExtractedLine], records: list[Record]) -> list[ExtractedLine]:
    ns = {r.rec_id: r.resources.namespace for r in records}
    return [x.model_copy(update={"namespace": ns[x.line_id]}) if x.line_id in ns else x
            for x in lines]
