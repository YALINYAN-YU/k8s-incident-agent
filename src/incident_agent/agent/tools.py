"""The agent's two read-only tools.

Rows hold `line_id`, `timestamp` and `text` and nothing else. The inputs are parsed `Record`s
(logs and K8s events), so no ground truth (roles, incident ids) can reach the model. A method's
docstring is the tool description sent to the model. Errors are returned, never raised.
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from typing import get_args

from incident_agent.schemas import Level, LogSource, Record, Window

SOURCES = (*get_args(LogSource), "k8s")
LEVELS = get_args(Level)
MAX_MINUTES_BEFORE = 30
MINUTES_AFTER = 5
_ID_PREFIXES = ("jt-", "as-", "wf-")  # ids distinctive enough to search for in the text


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Toolbox:
    """Tools bound to one window; the model cannot ask for another window."""

    def __init__(self, records: list[Record], window: Window, *, max_rows: int = 40):
        self.records = sorted(records, key=lambda r: (r.timestamp, r.rec_id))
        self.window = window
        self.max_rows = max_rows
        self.seen: set[str] = set()  # line_ids returned so far

    def get_timeline(
        self, source: str | None = None, level: str | None = None,
        contains: str | None = None, offset: int = 0,
    ) -> dict:
        """List the log lines and Kubernetes events of the incident window, oldest first.

        Call this first, without filters, to see what happened and in what order. Each row has
        line_id, timestamp (UTC) and text. If `truncated` is true, call again with `offset` set
        to `next_offset`.

        Args:
          source: only one of autoscaler, job_template, temporal, status_sync, k8s.
          level: only one of DEBUG, INFO, WARN, ERROR.
          contains: only lines whose text contains this string (case-insensitive).
          offset: number of matching rows to skip.
        """
        if source is not None and source not in SOURCES:
            raise ToolError("invalid_argument", f"source must be one of {list(SOURCES)}")
        if level is not None and level not in LEVELS:
            raise ToolError("invalid_argument", f"level must be one of {list(LEVELS)}")
        needle = (contains or "").lower()
        rows = [
            r for r in sorted(self.window.records, key=lambda r: (r.timestamp, r.rec_id))
            if (source is None or r.source == source)
            and (level is None or r.level == level)
            and needle in r.text.lower()
        ]
        return self._page(rows, offset)

    def get_related_records(
        self, resource_id: str, minutes_before: int = 10, offset: int = 0,
    ) -> dict:
        """List all lines and events about one resource, including ones outside the window.

        Use this to trace a failure back to something that started before the window, or to
        check whether the resource recovered afterwards. Covers from `minutes_before` minutes
        before the window to 5 minutes after it, oldest first. Each row has line_id, timestamp
        (UTC) and text.

        Args:
          resource_id: a pod name, autoscaler id, workflow id or namespace.
          minutes_before: how far back to look, 0 to 30 (default 10).
          offset: number of matching rows to skip.
        """
        if not isinstance(resource_id, str) or not resource_id.strip():
            raise ToolError("invalid_argument", "resource_id must be a non-empty string")
        if not 0 <= minutes_before <= MAX_MINUTES_BEFORE:
            raise ToolError("invalid_argument", f"minutes_before must be 0..{MAX_MINUTES_BEFORE}")
        start = self.window.start - timedelta(minutes=minutes_before)
        end = self.window.end + timedelta(minutes=MINUTES_AFTER)
        in_text = resource_id.startswith(_ID_PREFIXES)
        rows = [
            r for r in self.records
            if start <= r.timestamp <= end
            and (resource_id in r.resources.model_dump().values()
                 or (in_text and resource_id in r.text))
        ]
        return self._page(rows, offset)

    def _page(self, rows: list[Record], offset: int) -> dict:
        if offset < 0:
            raise ToolError("invalid_argument", "offset must be >= 0")
        page = rows[offset : offset + self.max_rows]
        self.seen.update(r.rec_id for r in page)
        more = offset + len(page) < len(rows)
        out = {
            "ok": True,
            "total": len(rows),
            "truncated": more,
            "rows": [
                {"line_id": r.rec_id,
                 "timestamp": r.timestamp.isoformat().replace("+00:00", "Z"),
                 "text": r.text}
                for r in page
            ],
        }
        if more:
            out["next_offset"] = offset + len(page)
        return out

    def call(self, name: str, args: dict) -> dict:
        """Run a tool by name. Bad names and arguments come back as {"ok": False, ...}."""
        try:
            if name not in TOOL_PARAMS:
                raise ToolError("unknown_tool", f"no tool named {name!r}")
            return getattr(self, name)(**args)
        except ToolError as e:
            return error_result(e.code, str(e))
        except (TypeError, ValueError, AttributeError) as e:  # wrong argument names or types
            return error_result("invalid_argument", str(e))


def error_result(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


_OFFSET = {"type": "integer"}
TOOL_PARAMS: dict[str, dict] = {
    "get_timeline": {
        "properties": {
            "source": {"type": "string", "enum": list(SOURCES)},
            "level": {"type": "string", "enum": list(LEVELS)},
            "contains": {"type": "string"},
            "offset": _OFFSET,
        },
        "required": [],
    },
    "get_related_records": {
        "properties": {
            "resource_id": {"type": "string"},
            "minutes_before": {"type": "integer"},
            "offset": _OFFSET,
        },
        "required": ["resource_id"],
    },
}


def tool_definitions() -> list[dict]:
    """Anthropic tool definitions, described by the docstrings above."""
    return [
        {
            "name": name,
            "description": inspect.getdoc(getattr(Toolbox, name)),
            "input_schema": {"type": "object", "additionalProperties": False, **params},
        }
        for name, params in TOOL_PARAMS.items()
    ]
