"""The test-entry advisor is told what the run has already established.

dev3 (check-dev3/advisor-tokens-refute.md): in 27 of 31 attempts the
test-entry answer, given right after a build that had run the project's tests
green, sent the worker back to the README, the workflows or the default goal
for the test command. The recorded requests (commons-imaging, commons-dbutils)
held the build's last receipt (command, exit, test counts), but not the
survey's facts about the test command and not whether the harness still
forces a test attempt in this phase. Those two now reach the test-entry
request as facts; the build-entry request is unchanged. The forced attempt is
the floor the test phase's gate starts from, not the whole gate: when none is
forced, the fact says why, and when the question is not asked it is left out.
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
    engine._test_attempt_floor = lambda *a, **k: (
        (_requirement(), "") if requirement else (None, "terminal_test_receipt")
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
    gate = facts["forced_test_attempt"]
    assert gate["still_requires"] == (
        "one terminal test execution receipt from this test phase"
    )
    assert gate["required_action"] == "build(action='test', working_directory='/workspace/proj')"


def test_a_forced_attempt_that_is_discharged_says_why():
    engine, client = _engine("brief", "test", requirement=False)

    text = _request(engine, client)[1]["content"]

    assert (
        '"forced_test_attempt":{"because":"a terminal test receipt of this test phase '
        'discharges it","still_requires":null}'
    ) in text


@pytest.mark.parametrize("mode", ["brief", "on-demand", "all"])
def test_the_build_entry_request_is_byte_identical(mode):
    # One engine asked twice: first holding neither fact, then holding both.
    engine, client = _engine(mode, "build", facts=False, requirement=False)
    engine.consult_advisor()
    before = client.calls[0]["messages"]
    second = len(client.calls)
    holder, _ = _engine(mode, "build")
    engine.context_manager = holder.context_manager
    engine._test_attempt_floor = holder._test_attempt_floor
    engine._active_advisor_trigger = {"reason": "phase_entry", "phase": "build"}
    engine.consult_advisor()

    assert client.calls[second]["messages"] == before
    assert SECTION not in json.dumps(before)


def test_a_later_test_phase_consult_is_not_a_test_entry_consult():
    engine, client = _engine("brief", "test")
    engine._active_advisor_trigger = {"reason": "unresolved_problem", "phase": "test"}

    assert SECTION not in _request(engine, client)[1]["content"]


def _facts(engine):
    (section,) = engine._advisor_test_entry_sections()
    return json.loads(section.text)


@pytest.mark.parametrize(
    "why, because",
    [
        ("recorded_test_execution", "a recorded test execution already discharges it"),
        (
            "tests_ran_without_coordinates",
            "the survey's test coordinates are not available, and this run already holds a "
            "test receipt",
        ),
        ("survey_refreshed", "the survey's test coordinates are not available after its refresh"),
        ("forced_action_refused", "the harness refused the forced test action in this test phase"),
    ],
)
def test_each_reason_no_attempt_is_forced_is_named(why, because):
    engine, _ = _engine("brief", "test")
    engine._test_attempt_floor = lambda *a, **k: (None, why)

    assert _facts(engine)["forced_test_attempt"] == {"still_requires": None, "because": because}


def test_a_question_that_is_not_asked_is_left_out():
    engine, _ = _engine("brief", "test")
    engine._test_attempt_floor = lambda *a, **k: (None, "not_asked")

    assert "forced_test_attempt" not in _facts(engine)


@pytest.mark.parametrize(
    "action, reason_code, still",
    [
        (
            {"tool": "search", "params": {"target": "poll-7"}},
            "pending_test_poll_required",
            "the result of the test run still pending",
        ),
        (
            {"tool": "project", "params": {"action": "analyze"}},
            "unsafe_coordinates",
            "a refreshed survey of where the tests run",
        ),
    ],
)
def test_the_other_forced_actions_are_named(action, reason_code, still):
    engine, _ = _engine("brief", "test")
    requirement = TestAttemptRequirement(
        root="/workspace/proj", system=None, required_action=action, reason_code=reason_code
    )
    engine._test_attempt_floor = lambda *a, **k: (requirement, "")

    fact = _facts(engine)["forced_test_attempt"]
    assert fact["still_requires"] == still
    assert fact["reason_code"] == reason_code


def test_the_real_floor_at_test_entry_asks_one_module_graph_question(monkeypatch):
    import test_build_graph_proof_reuse as reuse

    calls = reuse._counted_survey(monkeypatch)
    engine = reuse._engine("test")
    engine.context_manager = None
    engine._active_advisor_trigger = {"reason": "phase_entry", "phase": "test"}

    fact = _facts(engine)["forced_test_attempt"]

    # The ready run holds no test receipt: one terminal test execution from
    # this test phase is still forced, asked of the survey once.
    assert fact["still_requires"] == "one terminal test execution receipt from this test phase"
    assert fact["required_action"].startswith("build(action='test'")
    assert len(calls) == 1


def test_the_real_floor_before_the_test_entry_is_ready_is_left_out(monkeypatch):
    import test_build_graph_proof_reuse as reuse
    from sag.agent.evidence_state import RunEvidenceState

    calls = reuse._counted_survey(monkeypatch)
    engine = reuse._engine("test")
    engine.run_evidence_state = RunEvidenceState(run_id="test-attempt-policy")
    engine.context_manager = None
    engine._active_advisor_trigger = {"reason": "phase_entry", "phase": "test"}

    assert engine._advisor_test_entry_sections() == []
    assert calls == []
