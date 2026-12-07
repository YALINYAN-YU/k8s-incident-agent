"""LLM access for extraction.

Layers (inner to outer):
  LLMClient            minimal protocol; `AnthropicClient` (official SDK) or `FakeLLMClient`
  CostMeter            thread-safe token/cost accounting from `usage`
  ExtractionService    disk cache + validation-retry loop (malformed JSON, wrong line ids)

Rate limits (429/529/5xx) and connection errors are retried by the SDK itself
(`max_retries`: exponential backoff with jitter, honoring `retry-after`).

The API key is read from the environment or `.env` and passed only to the SDK client. It is
never logged, cached or written anywhere; cache keys are hashes of model + prompt + chunk.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from incident_agent.extract.prompts import PROMPT_VERSION, SYSTEM, user_message
from incident_agent.extract.schema import freeform_model
from incident_agent.schemas import ChunkExtraction, ExtractedLine, Record


@dataclass
class LLMReply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class ExtractionError(Exception):
    pass


class CostCapExceeded(Exception):
    """Spend crossed the configured cap; deliberately not an ExtractionError (aborts the run)."""


class LLMClient(Protocol):
    def complete(self, *, model: str, system: str, messages: list[dict]) -> LLMReply: ...


def load_api_key(env_file: Path | str = ".env") -> str | None:
    """ANTHROPIC_API_KEY from the environment, else from `.env`. Never printed or stored."""
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        return key
    p = Path(env_file)
    if p.exists():
        for line in p.read_text().splitlines():
            name, sep, val = line.strip().partition("=")
            if sep and name.strip() == "ANTHROPIC_API_KEY":
                return val.strip().strip("'\"") or None
    return None


class AnthropicClient:
    def __init__(
        self, api_key: str, *, max_tokens: int, effort: str, max_retries: int,
        schema_model: type[BaseModel] | None = None,
    ):
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=max_retries)
        self._max_tokens = max_tokens
        self._effort = effort
        self._schema = anthropic.transform_schema(schema_model or freeform_model())

    def complete(self, *, model: str, system: str, messages: list[dict]) -> LLMReply:
        resp = self._client.messages.create(
            model=model,
            max_tokens=self._max_tokens,
            system=system,
            messages=messages,
            output_config={
                "effort": self._effort,
                "format": {"type": "json_schema", "schema": self._schema},
            },
        )
        if resp.stop_reason in ("refusal", "max_tokens"):
            raise ExtractionError(f"model stopped with stop_reason={resp.stop_reason}")
        text = "".join(b.text for b in resp.content if b.type == "text")
        return LLMReply(text, resp.usage.input_tokens, resp.usage.output_tokens)


@dataclass
class CostMeter:
    pricing: dict[str, dict[str, float]]
    max_cost: float | None = None  # raise CostCapExceeded once total spend exceeds this (USD)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    input_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    output_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    calls: int = 0
    cache_hits: int = 0
    validation_retries: int = 0

    def add(self, model: str, reply: LLMReply) -> float:
        with self._lock:
            self.calls += 1
            self.input_tokens[model] += reply.input_tokens
            self.output_tokens[model] += reply.output_tokens
            if self.max_cost is not None and self.total_cost > self.max_cost:
                raise CostCapExceeded(f"spend ${self.total_cost:.4f} exceeded cap ${self.max_cost}")
        return self.cost(model, reply.input_tokens, reply.output_tokens)

    def cost(self, model: str, inp: int, out: int) -> float:
        p = self.pricing.get(model)
        return 0.0 if p is None else (inp * p["input"] + out * p["output"]) / 1e6

    @property
    def total_cost(self) -> float:
        return sum(
            self.cost(m, self.input_tokens[m], self.output_tokens[m]) for m in self.input_tokens
        )

    def summary(self) -> str:
        unpriced = [m for m in self.input_tokens if m not in self.pricing]
        s = (
            f"api calls={self.calls} cache hits={self.cache_hits} "
            f"validation retries={self.validation_retries} "
            f"input tokens={sum(self.input_tokens.values())} "
            f"output tokens={sum(self.output_tokens.values())} "
            f"cost=${self.total_cost:.4f}"
        )
        return s + (f" (no price for {unpriced})" if unpriced else "")


class ExtractionService:
    def __init__(
        self, client: LLMClient, *, model: str, meter: CostMeter,
        cache_dir: Path | None, validation_retries: int = 2, system: str = SYSTEM,
    ):
        self.client, self.model, self.meter, self.system = client, model, meter, system
        self.cache_dir, self.validation_retries = cache_dir, validation_retries

    def cache_key(self, chunk: list[Record]) -> str:
        h = hashlib.sha256()
        for part in (self.model, PROMPT_VERSION, self.system, user_message(chunk)):
            h.update(part.encode())
            h.update(b"\x00")
        return h.hexdigest()

    def extract_chunk(self, chunk: list[Record]) -> tuple[list[ExtractedLine], float]:
        """Return (lines in input order, USD spent on this chunk; 0 on a cache hit)."""
        key = self.cache_key(chunk)
        path = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if path and path.exists():
            try:
                lines = self._validate(path.read_text(), chunk)
            except (ValidationError, ValueError):
                path.unlink(missing_ok=True)  # corrupt entry: fall through to a live call
            else:
                with self.meter._lock:
                    self.meter.cache_hits += 1
                return lines, 0.0

        messages: list[dict] = [{"role": "user", "content": user_message(chunk)}]
        spent, last_err = 0.0, ""
        for _ in range(self.validation_retries + 1):
            reply = self.client.complete(model=self.model, system=self.system, messages=messages)
            spent += self.meter.add(self.model, reply)
            try:
                lines = self._validate(reply.text, chunk)
            except (ValidationError, ValueError) as e:
                last_err = str(e)[:500]
                with self.meter._lock:
                    self.meter.validation_retries += 1
                messages = messages[:1] + [
                    {"role": "assistant", "content": reply.text or "(empty)"},
                    {"role": "user", "content": (
                        f"That output was invalid: {last_err}\n"
                        "Return the corrected JSON for the same lines."
                    )},
                ]
                continue
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(ChunkExtraction(lines=lines).model_dump_json())
            return lines, spent
        n = self.validation_retries + 1
        raise ExtractionError(f"invalid output after {n} tries: {last_err}")

    @staticmethod
    def _validate(text: str, chunk: list[Record]) -> list[ExtractedLine]:
        try:
            parsed = ChunkExtraction.model_validate_json(text)
        except json.JSONDecodeError as e:  # pragma: no cover - pydantic wraps this
            raise ValueError(f"not JSON: {e}") from e
        want = [r.rec_id for r in chunk]
        got = [x.line_id for x in parsed.lines]
        if sorted(got) != sorted(want):
            missing, extra = sorted(set(want) - set(got)), sorted(set(got) - set(want))
            dup = sorted({i for i in got if got.count(i) > 1})
            raise ValueError(f"line ids mismatch: missing={missing} unexpected={extra} dup={dup}")
        order = {i: n for n, i in enumerate(want)}
        return sorted(parsed.lines, key=lambda x: order[x.line_id])
