"""The worker's own test-entry message carries the facts the advisor is given.

dev4 (refute-digest, lens advisor): the facts recorded at test entry (the
survey's documented test command, and that the harness still requires a test
attempt and which action it will run) reached only the test-entry advisor.
The worker read neither, launched a command that could not leave a receipt,
and the harness ran its own test action after the refused close. The worker
now reads them at test entry, as plain sentences. The advisor section also
says that what the harness requires is the least it accepts, not the extent
of the project's tests, and carries the catalog's totals.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from test_advisor_test_entry_facts import DOCUMENTED, _engine, _facts, _requirement

ACTION = "build(action='test', working_directory='/workspace/proj')"
REQUIRED = (
    "At test entry the harness still requires one terminal test execution receipt from this "
    f"test phase before the phase can close. If none is recorded, it runs {ACTION} itself; "
    "you may issue that action yourself now."
)
SURVEY = "Survey: documented test commands: mvn without arguments to invoke the default Maven goal"
CATALOG = {"total_tests": 120, "by_module": {"core": 100, "web": 20, "docs": 0}}


def test_the_worker_reads_the_documented_command_and_the_required_attempt():
    engine, _ = _engine("brief", "test")

    assert engine._test_entry_worker_lines() == [SURVEY, REQUIRED]


def test_the_worker_reads_no_requirement_when_none_is_owed():
    engine, _ = _engine("brief", "test", requirement=False)

    assert engine._test_entry_worker_lines() == [SURVEY]


def test_without_a_documented_command_only_the_requirement_is_read():
    engine, _ = _engine("brief", "test")
    engine.context_manager = SimpleNamespace(
        load_trunk_context=lambda: SimpleNamespace(environment_summary={}), orchestrator=None
    )

    assert engine._test_entry_worker_lines() == [REQUIRED]


def test_another_phase_gets_nothing_and_the_lines_hold_for_the_attempt():
    engine, _ = _engine("brief", "build")
    assert engine._test_entry_worker_lines() == []

    engine, _ = _engine("brief", "test")
    engine.phase_machine.current_attempt_id = "test-1"
    first = engine._test_entry_worker_lines()
    engine._test_attempt_floor = lambda *a, **k: (None, "recorded_test_execution")
    assert engine._test_entry_worker_lines() == first


def test_the_advisor_section_says_what_the_requirement_is_and_carries_the_catalog():
    engine, _ = _engine("brief", "test")
    engine.context_manager = SimpleNamespace(
        load_trunk_context=lambda: SimpleNamespace(
            environment_summary={**DOCUMENTED, "test_catalog_summary": CATALOG}
        ),
        orchestrator=None,
    )

    facts = _facts(engine)

    assert facts["forced_test_attempt"]["still_requires_is"] == (
        "the least the harness accepts before the test phase can close, not the extent of "
        "the project's tests"
    )
    assert facts["test_catalog"] == {"modules_declaring_tests": 2, "declared_tests": 120}


def test_the_advisor_section_without_a_requirement_or_catalog_is_unchanged():
    engine, _ = _engine("brief", "test", requirement=False)

    facts = _facts(engine)

    assert "still_requires_is" not in facts["forced_test_attempt"]
    assert "test_catalog" not in facts
    assert json.dumps(facts, sort_keys=True)


def test_the_requirement_line_names_the_action_it_holds():
    engine, _ = _engine("brief", "test")
    requirement = _requirement()
    engine._test_attempt_floor = lambda *a, **k: (requirement, "")

    (line,) = [item for item in engine._test_entry_worker_lines() if item.startswith("At test")]
    assert requirement.action_text() in line


def test_the_test_phase_entry_message_carries_them_under_the_objective():
    from sag.agent.phase_machine import PhaseMachine

    engine, _ = _engine("brief", "test")
    engine.phase_machine = PhaseMachine(start_phase="test")
    engine._ensure_project_facts = lambda: "present"

    lines = engine._phase_intro_step().content.splitlines()

    objective = next(index for index, line in enumerate(lines) if line.startswith("Objective:"))
    assert lines[objective + 1 : objective + 3] == [SURVEY, REQUIRED]


def test_a_single_module_projects_catalog_counts_its_root_module():
    from sag.agent.react_engine import ReActEngine

    assert ReActEngine._catalog_totals({"total_tests": 473, "by_module": {}}) == {
        "modules_declaring_tests": 1, "declared_tests": 473,
    }
    assert ReActEngine._catalog_totals({"total_tests": 130, "by_module": {"core": 100}}) == {
        "modules_declaring_tests": 2, "declared_tests": 130,
    }
    assert ReActEngine._catalog_totals(CATALOG) == {
        "modules_declaring_tests": 2, "declared_tests": 120,
    }


def test_an_over_long_test_intro_keeps_both_entry_lines():
    from sag.agent.react_engine import ReActEngine

    engine = ReActEngine.__new__(ReActEngine)
    engine.phase_machine = SimpleNamespace(current_phase="test")
    engine.output_storage = SimpleNamespace(store_output=lambda **_kwargs: "output_abcdef123456")
    filler = [f"Detail line {index}: {'x' * 60}" for index in range(80)]
    contract = "\n".join(
        ["=== PHASE: TEST ===", "Objective: run the tests", *filler[:40], SURVEY, REQUIRED,
         *filler[40:]]
    )

    text, ref = engine._bounded_phase_contract(contract, 1200)

    assert ref == "output_abcdef123456"
    assert SURVEY in text.splitlines() and REQUIRED in text.splitlines()


def test_only_the_required_attempt_refusal_hands_the_next_step_to_the_harness():
    from sag.agent.react_engine import ReActEngine

    def result(code):
        return SimpleNamespace(error_code=code)

    assert ReActEngine._result_forces_test_attempt(result("TEST_ATTEMPT_REQUIRED")) is True
    assert ReActEngine._result_forces_test_attempt(result("TEST_SCOPE_SWITCHED_OFF")) is False
