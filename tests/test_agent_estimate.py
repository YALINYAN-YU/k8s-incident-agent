import pytest

from incident_agent.agent.estimate import estimate_run
from incident_agent.config import AgentConfig, GenConfig, WindowConfig, load_pricing
from incident_agent.datagen.synthetic import SyntheticDataSource
from incident_agent.ingest.load import load_records
from incident_agent.ingest.windowing import build_windows
from incident_agent.mapping.taxonomy import load_taxonomy


def test_estimate_is_a_total_over_windows():
    records, _ = load_records(SyntheticDataSource(GenConfig()))
    windows = build_windows(records, WindowConfig())
    args = (AgentConfig(), load_taxonomy("config/taxonomy.yaml"),
            load_pricing("config/pricing.yaml"))
    one = estimate_run(records, windows[:1], *args)
    all_ = estimate_run(records, windows, *args)
    assert 0 < one.expected_usd < all_.expected_usd < all_.worst_usd
    assert "whole run (20 windows)" in all_.summary(0.5)
    with pytest.raises(ValueError, match="no price"):
        estimate_run(records, windows, AgentConfig(model="x"), args[1], args[2])
