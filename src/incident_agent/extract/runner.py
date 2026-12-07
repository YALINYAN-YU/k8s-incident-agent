"""Run extraction over windows with a worker pool (LLM calls are I/O bound)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from incident_agent.extract.chunker import event_to_extracted, log_chunks
from incident_agent.extract.llm_client import ExtractionError, ExtractionService
from incident_agent.extract.namespace import with_parsed_namespace
from incident_agent.schemas import ExtractedLine, Window, WindowExtraction


@dataclass
class WindowResult:
    extraction: WindowExtraction
    cost: float


def _extract_window(svc: ExtractionService, w: Window, chunk_lines: int) -> WindowResult:
    lines: list[ExtractedLine] = [event_to_extracted(r) for r in w.records if r.kind == "event"]
    cost, n_chunks, error = 0.0, 0, None
    for chunk in log_chunks(w, chunk_lines):
        n_chunks += 1
        try:
            got, c = svc.extract_chunk(chunk)
        except ExtractionError as e:  # one bad chunk != failed run; API/auth errors still abort
            error = f"{type(e).__name__}: {e}"[:300]
            continue
        lines += with_parsed_namespace(got, chunk)
        cost += c
    return WindowResult(
        WindowExtraction(window_id=w.window_id, lines=lines, n_chunks=n_chunks, error=error), cost
    )


def run_extraction(
    svc: ExtractionService, windows: list[Window], *, workers: int, chunk_lines: int
) -> list[WindowResult]:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda w: _extract_window(svc, w, chunk_lines), windows))
