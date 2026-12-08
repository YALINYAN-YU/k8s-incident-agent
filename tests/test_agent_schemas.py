import pytest
from pydantic import ValidationError

from incident_agent.agent.prompts import PROMPT_VERSION, build_system
from incident_agent.agent.schemas import report_model
from incident_agent.config import load_settings
from incident_agent.datagen.faults import FAULTS
from incident_agent.mapping.taxonomy import load_taxonomy

TAX = load_taxonomy("config/taxonomy.yaml")
Report = report_model(TAX)


def _report(root_cause):
    return {"root_cause": root_cause, "evidence": ["L000001"], "confidence": "low",
            "rationale": "x"}


def test_taxonomy_labels_match_the_generator():
    assert [x.id for x in TAX.fault_types] == [f.name for f in FAULTS]
    components = {x.id for x in TAX.components}
    assert {f.root_component for f in FAULTS} <= components


def test_null_root_cause_is_valid_but_must_be_explicit():
    assert Report.model_validate(_report(None)).root_cause is None
    missing = _report(None)
    del missing["root_cause"]
    with pytest.raises(ValidationError):
        Report.model_validate(missing)


@pytest.mark.parametrize("cause", [
    {"fault_type": "cosmic_rays", "component": "autoscaler"},
    {"fault_type": "oom_kill", "component": "k8s"},
])
def test_labels_outside_the_taxonomy_are_rejected(cause):
    with pytest.raises(ValidationError):
        Report.model_validate(_report(cause))


def test_agent_defaults_from_config():
    cfg = load_settings("config/settings.yaml").agent
    assert cfg.model == "claude-haiku-5-5"
    assert cfg.max_total_cost_usd == 0.50
    assert cfg.recursion_limit >= 2 * cfg.max_tool_calls + 5


def test_prompt_states_the_evidence_cap():
    assert PROMPT_VERSION == "rca-v2" and "at most 5" in build_system(TAX)
