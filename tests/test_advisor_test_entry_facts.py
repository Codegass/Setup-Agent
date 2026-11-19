"""The test-entry advisor is told what the run has already established.

dev3 (check-dev3/advisor-tokens-refute.md): in 27 of 31 attempts the
test-entry answer, given right after a build that had run the project's tests
green, sent the worker back to the README, the workflows or the default goal
for the test command. The recorded requests (commons-imaging, commons-dbutils)
held the build's last receipt (command, exit, test counts), but not the
survey's facts about the test command and not what the test phase's gate
requires to close. Those two now reach the test-entry request as facts; the
build-entry request is unchanged.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_advisor_review import review_engine

from sag.agent.attempt_policy import TestAttemptRequirement

DOCUMENTED = {
    "survey_facts": {
        "build_system": "maven",
        "documentation": {
            "test_commands": ["mvn without arguments to invoke the default Maven goal"],
        },
    }
}
SECTION = "RECORDED FACTS AT TEST ENTRY"


def _requirement():
    return TestAttemptRequirement(
        root="/workspace/proj",
        system="maven",
        required_action={
            "tool": "build",
            "params": {"action": "test", "working_directory": "/workspace/proj"},
        },
    )


def _engine(mode, phase, *, facts=True, requirement=True):
    engine, client = review_engine(mode)
    engine.phase_machine.current_phase = phase
    engine._executor_task_prompt = "Prepare a working build and test environment."
    if mode == "all":
        engine.config.advisor_context_compression = "extractive"
    engine.context_manager = (
        SimpleNamespace(
            load_trunk_context=lambda: SimpleNamespace(environment_summary=DOCUMENTED),
            orchestrator=None,
        )
        if facts
        else None
    )
    engine._missing_required_test_attempt = lambda *a, **k: (
        _requirement() if requirement else None
    )
    engine._active_advisor_trigger = {"reason": "phase_entry", "phase": phase}
    return engine, client


def _request(engine, client):
    engine.consult_advisor()
    return client.calls[0]["messages"]


@pytest.mark.parametrize("mode", ["brief", "on-demand", "all"])
def test_the_test_entry_request_carries_the_survey_and_gate_facts(mode):
    engine, client = _engine(mode, "test")

    text = _request(engine, client)[1]["content"]

    assert f"=== {SECTION}" in text
    block = text.split(f"=== {SECTION}", 1)[1].split("===", 2)[1].strip()
    facts = json.loads(block.splitlines()[0] if block.startswith("{") else block)
    assert facts["survey_test_command"] == (
        "Survey: documented test commands: mvn without arguments to invoke the default Maven goal"
    )
    gate = facts["test_phase_gate"]
    assert gate["still_requires"] == (
        "one terminal test execution receipt from this test phase"
    )
    assert gate["required_action"] == "build(action='test', working_directory='/workspace/proj')"


def test_a_gate_that_requires_nothing_more_says_so():
    engine, client = _engine("brief", "test", requirement=False)

    text = _request(engine, client)[1]["content"]

    assert '"test_phase_gate":{"still_requires":null}' in text


@pytest.mark.parametrize("mode", ["brief", "on-demand", "all"])
def test_the_build_entry_request_is_byte_identical(mode):
    # One engine asked twice: first holding neither fact, then holding both.
    engine, client = _engine(mode, "build", facts=False, requirement=False)
    engine.consult_advisor()
    before = client.calls[0]["messages"]
    second = len(client.calls)
    holder, _ = _engine(mode, "build")
    engine.context_manager = holder.context_manager
    engine._missing_required_test_attempt = holder._missing_required_test_attempt
    engine._active_advisor_trigger = {"reason": "phase_entry", "phase": "build"}
    engine.consult_advisor()

    assert client.calls[second]["messages"] == before
    assert SECTION not in json.dumps(before)


def test_a_later_test_phase_consult_is_not_a_test_entry_consult():
    engine, client = _engine("brief", "test")
    engine._active_advisor_trigger = {"reason": "unresolved_problem", "phase": "test"}

    assert SECTION not in _request(engine, client)[1]["content"]
