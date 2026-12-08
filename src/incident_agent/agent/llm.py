"""Tool-use LLM access: the real Anthropic client and a scripted fake for tests."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel


@dataclass
class ToolReply:
    content: list[dict]  # content blocks as sent by the API; replayed unchanged
    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0


class AgentLLM(Protocol):
    def complete(
        self, *, model: str, system: str, messages: list[dict], tools: list[dict]
    ) -> ToolReply: ...


class AnthropicAgentClient:
    def __init__(
        self, api_key: str, *, max_tokens: int, effort: str, max_retries: int,
        schema_model: type[BaseModel],
    ):
        import anthropic

        self._client = anthropic.Anthropic(api_key=api_key, max_retries=max_retries)
        self._max_tokens = max_tokens
        self._effort = effort
        self._schema = anthropic.transform_schema(schema_model)

    def complete(
        self, *, model: str, system: str, messages: list[dict], tools: list[dict]
    ) -> ToolReply:
        resp = self._client.messages.create(
            model=model,
            max_tokens=self._max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            output_config={
                "effort": self._effort,
                "format": {"type": "json_schema", "schema": self._schema},
            },
        )
        return ToolReply(
            [b.to_dict() for b in resp.content], resp.stop_reason,
            resp.usage.input_tokens, resp.usage.output_tokens,
        )


class ScriptedLLM:
    """Returns the given replies in order. No network. Keeps each request for assertions."""

    def __init__(self, replies: list[ToolReply]):
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    def complete(
        self, *, model: str, system: str, messages: list[dict], tools: list[dict]
    ) -> ToolReply:
        self.requests.append(copy.deepcopy(messages))
        if not self.replies:
            raise AssertionError("scripted LLM ran out of replies")
        return self.replies.pop(0)
