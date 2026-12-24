"""Settings loading. Later milestones add sections (models, workers, ...) here."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

DEFAULT_SETTINGS_PATH = Path("config/settings.yaml")


class GenConfig(BaseModel):
    num_incidents: int = Field(20, ge=1)
    num_fault_types: int = Field(5, ge=1)
    noise_incident_fraction: float = Field(0.2, ge=0, le=1)
    seed: int = 42
    difficulty: Literal["easy", "hard"] = "easy"
    start: datetime = datetime(2025, 3, 1, 8, 0, tzinfo=UTC)
    min_gap_minutes: float = Field(30, gt=0)
    max_gap_minutes: float = Field(75, gt=0)
    background_logs_per_min: float = Field(0.4, ge=0)
    background_events_per_min: float = Field(0.2, ge=0)
    red_herring_fraction: float = Field(0.2, ge=0, le=1)
    missing_field_rate: float = Field(0.15, ge=0, le=1)
    alt_timestamp_rate: float = Field(0.25, ge=0, le=1)


class WindowConfig(BaseModel):
    gap_close_seconds: float = Field(60, gt=0)  # max gap between seeds that share only a namespace
    # max gap between seeds sharing a pod / autoscaler / workflow id
    gap_strong_seconds: float = Field(150, gt=0)
    # pull compatible non-seed records this far outside a window's seeds
    context_pad_seconds: float = Field(60, ge=0)
    min_seeds: int = Field(2, ge=1)  # WARN/ERROR anchors needed when corroborated by id/event
    min_seeds_weak: int = Field(3, ge=1)  # anchors needed when linked by namespace alone


class ExtractConfig(BaseModel):
    model: str = "claude-haiku-5-5"
    effort: str = "low"
    max_tokens: int = Field(8000, ge=256)
    chunk_lines: int = Field(40, ge=1)
    workers: int = Field(4, ge=1)
    validation_retries: int = Field(2, ge=0)
    api_max_retries: int = Field(4, ge=0)
    cache_dir: Path = Path(".cache/extract")


class AgentConfig(BaseModel):
    model: str = "claude-haiku-5-5"
    effort: str = "low"
    max_tokens: int = Field(4000, ge=256)
    max_tool_calls: int = Field(6, ge=0)  # per window
    # LangGraph super-steps per window. Worst normal path: 7 tool replies (the 7th hits the budget)
    # = 7 agent + 7 tools, then an invalid and a valid report = 2 agent + 2 validate: 18 steps,
    # which needs a limit of 19 (measured: 18 fails). Before the validate node it was 16 steps.
    # 20 keeps one step of slack.
    recursion_limit: int = Field(20, ge=2)
    max_rows: int = Field(40, ge=1)  # rows per tool result
    require_approval: bool = False  # pause on a valid report until a human approves it
    # Rejections a human may send back per window. Each costs a full agent turn, the tool budget is
    # shared (a rewrite mostly re-reads), and a cap stops an endless loop. One more reject = error.
    max_rejections: int = Field(2, ge=0)
    api_max_retries: int = Field(4, ge=0)
    # Cap on the TOTAL spend of one `agent-run` (all windows together), not per window.
    max_total_cost_usd: float = Field(0.50, gt=0)


class Settings(BaseModel):
    datagen: GenConfig = Field(default_factory=GenConfig)
    windowing: WindowConfig = Field(default_factory=WindowConfig)
    extract: ExtractConfig = Field(default_factory=ExtractConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)


def load_pricing(path: Path | str = "config/pricing.yaml") -> dict[str, dict[str, float]]:
    p = Path(path)
    return yaml.safe_load(p.read_text()) if p.exists() else {}


def load_settings(path: Path | str | None = None) -> Settings:
    """Load settings from YAML; fall back to defaults if no file is found."""
    p = Path(path) if path else DEFAULT_SETTINGS_PATH
    if not p.exists():
        if path:
            raise FileNotFoundError(p)
        return Settings()
    return Settings.model_validate(yaml.safe_load(p.read_text()) or {})
