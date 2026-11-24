"""Settings loading. Later milestones add sections (models, workers, ...) here."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

DEFAULT_SETTINGS_PATH = Path("config/settings.yaml")


class GenConfig(BaseModel):
    num_incidents: int = Field(20, ge=1)
    num_fault_types: int = Field(5, ge=1)
    noise_incident_fraction: float = Field(0.2, ge=0, le=1)
    seed: int = 42
    start: datetime = datetime(2025, 3, 1, 8, 0, tzinfo=UTC)
    min_gap_minutes: float = Field(30, gt=0)
    max_gap_minutes: float = Field(75, gt=0)
    background_logs_per_min: float = Field(0.4, ge=0)
    background_events_per_min: float = Field(0.2, ge=0)
    red_herring_fraction: float = Field(0.2, ge=0, le=1)
    missing_field_rate: float = Field(0.15, ge=0, le=1)
    alt_timestamp_rate: float = Field(0.25, ge=0, le=1)


class Settings(BaseModel):
    datagen: GenConfig = Field(default_factory=GenConfig)


def load_settings(path: Path | str | None = None) -> Settings:
    """Load settings from YAML; fall back to defaults if no file is found."""
    p = Path(path) if path else DEFAULT_SETTINGS_PATH
    if not p.exists():
        if path:
            raise FileNotFoundError(p)
        return Settings()
    return Settings.model_validate(yaml.safe_load(p.read_text()) or {})
