"""A test command that switched off a module's tests: the gate, the model, the seal.

The decision itself is `sag.agent.skipped_test_goals.switched_off_modules`
(test_test_goal_skips.py). Here it travels: the test gate's accepted reason
says how many test-bearing modules had their tests switched off, the model is
refused once at its test close when an option of its own command did it, and
the sealed verdict carries a conflict of its own, a check that is not
confirmed and no "fully" beside it. A skip whose cause is not known, and a
record that could not be read, become data notes and change nothing else.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_test_attempt_policy import _ready_state

from sag.agent.evidence_state import StateScope
from sag.agent.phase_gates import (
    ClaimDisposition,
    GateControlDisposition,
    GateResult,
    ValidatorState,
    check_phase_claim,
)
from sag.agent.phase_machine import PhaseClaim, PhaseOutcome
from sag.tools.phase_tool import PhaseTool

ROOT = "/workspace/shop"
BY_OPTION = {
    "state": "known",
    "by_option": [{"module": "apps/server", "declared": 4518}],
    "cause_unknown": [{"module": "it", "declared": 4816}],
    "unmatched": [],
    "unknown": [],
    "options": ["-Dshop.test.skip=true"],
    "test_action": "test",
    "working_directory": ROOT,
}
CAUSE_UNKNOWN = {**BY_OPTION, "by_option": [], "options": []}
NOT_KNOWN = {
    **BY_OPTION,
    "state": "unknown",
    "by_option": [],
    "options": [],
    "cause_unknown": [],
    "unknown": [{"receipt_id": "inv-maven-1-abcdef123456-0003", "reason": "log_cut"}],
}
NOTHING = {**BY_OPTION, "by_option": [], "options": [], "cause_unknown": []}

GUIDANCE = (
    "Test phase not closed yet: the test command's option `-Dshop.test.skip=true` switched "
    "off the tests of 1 module that declares tests: `apps/server` (4,518 declared). Maven "
    "printed 'Tests are skipped.' for its test goal, and no test result of this run comes "
    "from it. Either run that module's tests (the harness's own action "
    "build(action='test', working_directory='/workspace/shop') adds no such option), or "
    "claim done again and say in key_results why they cannot run here. This is said once; "
    "the next claim is graded as usual."
)
CHECK_LINE = (
    "the test command's option `-Dshop.test.skip=true` switched off the tests of 1 module "
    "that declares tests: `apps/server` (4,518 declared)"
)


class _StatusValidator:
    def __init__(self, switched_off):
        self.switched_off = switched_off

    def validate_test_status(self, project_name=None):
        status = {
            "has_test_reports": True,
            "evidence_status": "success",
            "status": "SUCCESS",
            "reason": "tests ran",
            "report_files": [f"{ROOT}/core/target/surefire-reports/TEST-a.xml"],
            "total_tests": 1481,
            "failed_tests": 0,
            "test_stats": {"discovered": 10961, "executed": 1481, "passed": 1477,
                           "failed": 0, "errors": 0, "skipped": 4},
            "unique_tests": 1481,
            "unique_passed_tests": 1477,
            "unique_failed_tests": 0,
            "unique_error_tests": 0,
            "unique_skipped_tests": 4,
            "receipt_scoped": True,
            "test_execution_state": "completed",
            "test_execution_reason": "bound test tasks completed",
            "test_execution_receipt_ids": ["inv-maven-1-abcdef123456-0003"],
        }
        if self.switched_off is not None:
            status["test_switched_off"] = self.switched_off
        return status


def _gate(switched_off):
    from test_phase_gates import _orch

    return check_phase_claim(
        "test",
        PhaseClaim(phase="test", claimed_outcome=PhaseOutcome.SUCCESS),
        validator=_StatusValidator(switched_off),
        orchestrator=_orch(),
        project_name="shop",
    )


# --- the gate's accepted reason ----------------------------------------------


def test_the_accepted_reason_keeps_its_counts_and_adds_the_switched_off_modules():
    gate = _gate(BY_OPTION)

    assert gate.accepted and gate.validator_state is ValidatorState.GREEN
    assert gate.code == "test_execution_observed"
    assert gate.reason == (
        "executed 1,481 of 10,961 discovered · 1,477 passed, 0 failed, 4 skipped · "
        "the tests of 2 modules that declare tests were switched off"
    )
    assert gate.validated_facts["test.stats"]["switched_off"] == BY_OPTION


def test_the_accepted_reason_says_when_this_is_not_known():
    assert _gate(NOT_KNOWN).reason.endswith(
        "· whether the command switched off any module's tests is not known"
    )


def test_the_accepted_reason_is_unchanged_when_nothing_was_switched_off():
    expected = "executed 1,481 of 10,961 discovered · 1,477 passed, 0 failed, 4 skipped"
    assert _gate(NOTHING).reason == expected
    assert _gate(None).reason == expected
    assert "switched_off" not in _gate(None).validated_facts["test.stats"]


# --- the model is told once ----------------------------------------------------


def _accepting(switched_off):
    def gate_fn(phase, claim, validator, orchestrator, project_name, **_kwargs):
        facts = {"test.stats": {"execution_state": "completed"}}
        if switched_off is not None:
            facts["test.stats"]["switched_off"] = switched_off
        return GateResult(
            accepted=True,
            validated_outcome=PhaseOutcome.SUCCESS,
            claim_disposition=ClaimDisposition.CONFIRMED,
            validator_state=ValidatorState.GREEN,
            reason="executed 1,481 of 10,961 discovered",
            claim=claim,
            code="test_execution_observed",
            validated_facts=facts,
        )

    return gate_fn


@pytest.fixture
def phase_tool(monkeypatch):
    import sag.tools.phase_tool as module

    monkeypatch.setattr(module, "read_obligations", lambda _orchestrator: [])
    monkeypatch.setattr(module, "test_closure_survey", lambda *a, **k: None)
    monkeypatch.setattr(module, "required_test_attempt", lambda *a, **k: None)

    def make(switched_off=BY_OPTION, *, phase="test"):
        machine = SimpleNamespace(current_phase=phase, current_attempt_id=f"{phase}-1",
                                  is_complete=False)
        return PhaseTool(
            machine=machine,
            validator=None,
            orchestrator=SimpleNamespace(),
            project_name="shop",
            gate_fn=_accepting(switched_off),
        )

    return make


def _done(tool):
    return tool.execute(action="done", outcome="success", key_results="tests ran")


def test_the_first_close_is_refused_once_with_the_option_the_modules_and_the_ways_on(
    phase_tool,
):
    tool = phase_tool()

    first = _done(tool)

    assert first.error_code == "TEST_SCOPE_SWITCHED_OFF"
    assert first.error == GUIDANCE
    metadata = first.metadata
    assert metadata["control_disposition"] == GateControlDisposition.TERMINAL_CLAIMABLE.value
    gate = metadata["gate_result"]
    assert gate["accepted"] is False
    assert gate["code"] == "TEST_SCOPE_SWITCHED_OFF"

    second = _done(tool)
    assert second.error_code is None
    assert second.metadata.get("phase_signal") == "done"


def test_one_refusal_per_run_whatever_happens_next(phase_tool):
    tool = phase_tool()
    assert _done(tool).error_code == "TEST_SCOPE_SWITCHED_OFF"
    tool.machine.current_attempt_id = "test-2"

    assert _done(tool).error_code is None
    assert _done(tool).error_code is None


def test_a_cause_that_is_not_known_or_a_record_not_read_is_never_refused(phase_tool):
    for decision in (CAUSE_UNKNOWN, NOT_KNOWN, NOTHING, None):
        assert _done(phase_tool(decision)).error_code is None


def test_a_close_under_budget_or_deadline_pressure_is_never_refused(phase_tool):
    tool = phase_tool()
    tool.bind_scope_refusal_allowed(lambda: False)

    assert _done(tool).error_code is None


def test_another_phase_and_a_blocked_claim_are_not_refused(phase_tool):
    assert _done(phase_tool(phase="build")).error_code is None
    blocked = phase_tool().execute(
        action="blocked", outcome="partial", reason="the database is not reachable"
    )
    assert blocked.error_code != "TEST_SCOPE_SWITCHED_OFF"


def test_the_refusal_opens_no_repair_mode_forces_no_action_and_keeps_the_schemas(
    phase_tool, monkeypatch
):
    from test_terminal_claim_convergence import _BuildAffordance, _engine

    from sag.agent.phase_machine import PhaseMachine
    from sag.agent.react_llm import ReactLLMClient
    from sag.agent.tool_orchestration import ToolCall, ToolExecution

    engine = _engine()
    engine.phase_machine = PhaseMachine(start_phase="test")
    forced = []
    engine._force_required_test_attempt = lambda *a, **k: forced.append(a) or True
    result = _done(phase_tool())
    call = ToolCall(name="phase", raw_params={"action": "done", "outcome": "success"})
    execution = ToolExecution(
        call=call, result=result, status="failure", raw_params=call.raw_params,
        attempted_execution=True, observation_text=result.output,
    )

    prepared = engine._prepare_rejected_completion(execution)

    assert prepared is not None and prepared.context is None
    assert engine._apply_rejected_completion_control(prepared) is False
    assert engine._pending_repair_context is None
    assert getattr(engine, "_fatal_harness_control_failure", None) is None
    assert forced == []
    # The step executor forces the harness's test run only for
    # TEST_ATTEMPT_REQUIRED; this refusal leaves the next step to the model.
    assert engine._result_forces_test_attempt(result) is False
    client = ReactLLMClient.__new__(ReactLLMClient)
    client.repair_context_provider = lambda: engine._pending_repair_context
    schema = client._repair_aware_schema("build", _BuildAffordance.get_parameter_schema())
    assert schema == _BuildAffordance.get_parameter_schema()


# --- the sealed verdict and the report ----------------------------------------


def _sealed(decision, *, executed=1481):
    from sag.agent.verdict_finalizer import _fold_test_stats

    rollup = {
        "unique": {"executed": executed, "passed": executed, "failed": 0, "errors": 0,
                   "skipped": 0},
        "raw": {"executed": executed, "passed": executed, "failed": 0, "errors": 0,
                "skipped": 0},
        "discovered": 10961,
        "receipt_scoped": True,
        "execution_state": "completed",
    }
    if decision is not None:
        rollup["switched_off"] = decision
    state = _ready_state()
    state.register_fact(StateScope.TEST_RUNTIME, "test.stats", rollup, "gate-1")
    return _fold_test_stats(state)


def _word(tests, conflicts):
    from sag.agent.verdict_finalizer import BuildEvidenceSnapshot, _snapshot_verdict

    build = BuildEvidenceSnapshot(observed=True, green=True, judgment="success",
                                  source="physical")
    return _snapshot_verdict(build, tests, conflicts)


def test_a_switch_off_by_an_option_is_a_conflict_a_check_and_a_partial_word():
    from sag.agent.verdict_dimensions import sag_checks
    from sag.agent.verdict_finalizer import test_grain_rates
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    tests, conflicts = _sealed(BY_OPTION)

    assert tests.switched_off == BY_OPTION
    assert TEST_SWITCHED_OFF_CONFLICT in conflicts
    assert _word(tests, conflicts) == "partial"
    checks = sag_checks(
        conflicts=conflicts, test_judgment=tests.judgment, test_reason=None,
        java_unresolved=(), switched_off=tests.switched_off,
    )
    assert [check.confirmed for check in checks] == [True, True, True, True, False]
    assert checks[-1].reason == CHECK_LINE
    grains, _ = test_grain_rates(tests, set(), set())
    cases = grains["cases"].payload()
    assert (cases["numerator"], cases["denominator"], cases["rate"]) == (1481, 1481, 100.0)
    assert cases["band"] != "fully"
    assert "switched off the tests of 1 module" in cases["reason"]


@pytest.mark.parametrize("decision", [CAUSE_UNKNOWN, NOT_KNOWN, NOTHING, None])
def test_a_cause_or_record_that_is_not_known_changes_neither_the_word_nor_the_checks(decision):
    from sag.agent.verdict_dimensions import sag_checks
    from sag.agent.verdict_finalizer import test_grain_rates
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    tests, conflicts = _sealed(decision)

    assert TEST_SWITCHED_OFF_CONFLICT not in conflicts
    assert _word(tests, conflicts) == "success"
    checks = sag_checks(
        conflicts=conflicts, test_judgment=tests.judgment, test_reason=None,
        java_unresolved=(), switched_off=tests.switched_off,
    )
    assert len(checks) == 4 and all(check.confirmed for check in checks)
    grains, _ = test_grain_rates(tests, set(), set())
    assert grains["cases"].payload()["band"] == "fully"


def _card(decision):
    from result_card_fakes import snapshot_dict

    from sag.agent.verdict_finalizer import RunVerdictSnapshot
    from sag.result_card.build import build_result_card

    tests, conflicts = _sealed(decision)
    payload = snapshot_dict(test_stats=tests.model_dump(), conflicts=list(conflicts))
    return build_result_card(RunVerdictSnapshot.model_validate(payload))


def test_the_report_names_the_option_in_the_unconfirmed_line_and_the_unknown_cause_as_a_note():
    card = _card(BY_OPTION)

    unconfirmed = next(row for row in card.rows if row.key == "unconfirmed")
    assert any(CHECK_LINE in item for item in unconfirmed.items)
    assert (
        "the test goal reported 'Tests are skipped.' in 1 module that declares tests: `it` "
        "(4,816 declared); SAG could not tie this to an option of the command"
    ) in card.notes


def test_a_record_that_could_not_be_read_is_one_data_note():
    card = _card(NOT_KNOWN)

    assert (
        "SAG could not read whether the test command switched off any module's tests: "
        "the job log ends before Maven's BUILD line"
    ) in card.notes
    unconfirmed = next(row for row in card.rows if row.key == "unconfirmed")
    assert not any("switched off" in item for item in unconfirmed.items)


def test_the_engine_allows_the_refusal_only_away_from_the_budget_floor_and_the_deadline():
    import time

    from sag.agent.phase_machine import PhaseMachine
    from sag.agent.react_engine import ReActEngine

    engine = ReActEngine.__new__(ReActEngine)
    engine.phase_machine = PhaseMachine(start_phase="test")
    engine.config = SimpleNamespace(
        max_iterations=100, phase_min_floors={}, max_wall_clock_seconds=7200
    )
    engine._run_started_at = time.time()
    engine.current_iteration = 10
    assert engine._scope_refusal_allowed() is True

    _, reserved, _ = engine._phase_budget_numbers("test")
    engine.current_iteration = 100 - reserved - 2
    assert engine._scope_refusal_allowed() is False

    engine.current_iteration = 10
    engine._run_started_at = time.time() - 7200
    assert engine._scope_refusal_allowed() is False


# --- after review: the record replays, the model reads the sentence once ------


def test_the_control_record_keeps_the_whole_decision():
    from sag.agent.control_events import compact_control_value
    from sag.agent.verdict_dimensions import sag_checks

    gate = _gate(BY_OPTION)

    flat = compact_control_value(dict(gate.validated_facts))
    assert flat["test.stats"]["switched_off"] == BY_OPTION
    # Replay rebuilds the rollup from this copy and seals the same check line.
    tests, conflicts = _sealed(flat["test.stats"]["switched_off"])
    checks = sag_checks(conflicts=conflicts, test_judgment=tests.judgment, test_reason=None,
                        java_unresolved=(), switched_off=tests.switched_off)
    assert checks[-1].reason == CHECK_LINE


@pytest.mark.parametrize("outcome", ["success", "partial", "failed"])
def test_a_regrade_of_the_refusals_record_refuses_it_again(phase_tool, outcome):
    """Replay regrades every gate record with `validate_phase_claim` and requires
    the same acceptance, whatever outcome the model claimed."""
    from sag.agent.control_events import compact_control_value
    from sag.agent.phase_gates import validate_phase_claim

    refused = phase_tool().execute(action="done", outcome=outcome, key_results="tests ran")
    assert refused.error_code == "TEST_SCOPE_SWITCHED_OFF"
    body = refused.metadata["gate_result"]

    regraded = validate_phase_claim(
        PhaseClaim(phase="test", claimed_outcome=PhaseOutcome(outcome)),
        ValidatorState(body["validator_state"]),
        reason=body["reason"],
        evidence_refs=tuple(body["evidence_refs"]),
        validated_facts=compact_control_value(dict(body["validated_facts"])),
        code=body["code"],
        control_disposition=body["control_disposition"],
        blocker_owner=body["blocker_owner"],
    )

    assert regraded.accepted is body["accepted"] is False
    assert regraded.validated_outcome.value == body["validated_outcome"]
    assert regraded.control_disposition.value == body["control_disposition"]
    assert regraded.blocker_owner.value == body["blocker_owner"]
    assert body["validated_facts"]["test.switched_off"] == BY_OPTION


def test_the_model_reads_the_sentence_once_and_none_of_the_decisions_fields(phase_tool):
    from sag.agent.tool_orchestration import format_tool_result

    text = format_tool_result("phase", _done(phase_tool()))

    lines = text.splitlines()
    assert lines[0] == f"❌ phase failed: {GUIDANCE}"
    assert text.count(GUIDANCE) == 1
    assert lines[1:3] == ["Evidence status: blocked", "Error code: TEST_SCOPE_SWITCHED_OFF"]
    assert lines[4] == "Error tail: TEST_SCOPE_SWITCHED_OFF"
    for field in ("Facts:", "Observed judge facts", "cause_unknown", "by_option", "4,816"):
        assert field not in text


def test_the_engine_binds_its_budget_and_deadline_answer_to_the_phase_tool(
    phase_tool, monkeypatch
):
    from test_react_engine_prompts import DummyContextManager

    from sag.agent.react_engine import ReActEngine
    from sag.agent.react_llm import ReactLLMClient

    monkeypatch.setattr(ReactLLMClient, "setup", lambda self: None)
    tool = phase_tool()

    engine = ReActEngine(DummyContextManager(), [tool])

    assert tool._scope_refusal_allowed == engine._scope_refusal_allowed


# --- after review: the seal itself ---------------------------------------------


class _GreenBuild:
    def validate_build_status(self, project_name=None):
        return {
            "success": True,
            "build_complete": True,
            "reason": "built",
            "evidence": {"class_count": 10, "authority": "terminal_reactor_receipt",
                         "reactor_modules_succeeded": 2, "reactor_modules_total": 2},
            "conflicts": [],
            "evidence_refs": [f"{ROOT}/target"],
        }


def _sealed_snapshot(decision):
    from sag.agent.verdict_finalizer import VerdictFinalizer

    rollup = {
        "unique": {"executed": 1481, "passed": 1481, "failed": 0, "errors": 0, "skipped": 0},
        "raw": {"executed": 1481, "passed": 1481, "failed": 0, "errors": 0, "skipped": 0},
        "discovered": 10961,
        "receipt_scoped": True,
        "execution_state": "completed",
        **({"switched_off": decision} if decision is not None else {}),
    }
    state = _ready_state()
    state.register_fact(StateScope.TEST_RUNTIME, "test.stats", rollup, "gate-1")
    state.seal(finalized_at="2026-11-20T00:00:00Z", close_reason="test_terminated")
    finalizer = VerdictFinalizer(orchestrator=None, validator=_GreenBuild(), project_name="shop")
    return finalizer._snapshot_for_state(state)


def test_the_sealed_verdict_by_option_round_trips():
    from sag.agent.verdict_finalizer import validate_verdict_snapshot_v3
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    snapshot = _sealed_snapshot(BY_OPTION)
    payload = snapshot.model_dump(mode="json")

    assert snapshot.verdict == "partial"
    assert TEST_SWITCHED_OFF_CONFLICT in snapshot.conflicts
    assert payload["rates"]["test"]["cases"]["band"] == "partly"
    assert [check["confirmed"] for check in payload["sag_checks"]] == [True] * 4 + [False]
    assert payload["sag_checks"][-1]["reason"] == CHECK_LINE
    assert validate_verdict_snapshot_v3(payload) == snapshot


@pytest.mark.parametrize("decision", [CAUSE_UNKNOWN, NOT_KNOWN, None])
def test_the_sealed_verdict_without_an_option_round_trips_unchanged(decision):
    from sag.agent.verdict_finalizer import validate_verdict_snapshot_v3

    snapshot = _sealed_snapshot(decision)
    payload = snapshot.model_dump(mode="json")

    assert snapshot.verdict == "success"
    assert payload["rates"]["test"]["cases"]["band"] == "fully"
    assert len(payload["sag_checks"]) == 4
    assert validate_verdict_snapshot_v3(payload) == snapshot


def test_the_read_back_refuses_what_the_seal_cannot_produce():
    import copy

    from sag.agent.verdict_finalizer import validate_verdict_snapshot_v3
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    sealed = _sealed_snapshot(BY_OPTION).model_dump(mode="json")
    partly_alone = copy.deepcopy(sealed)
    partly_alone["conflicts"] = [c for c in sealed["conflicts"] if c != TEST_SWITCHED_OFF_CONFLICT]
    confirmed = copy.deepcopy(sealed)
    confirmed["sag_checks"][-1]["confirmed"] = True
    renamed = copy.deepcopy(sealed)
    renamed["sag_checks"][-1]["check"] = "tests all ran"

    for bad in (partly_alone, confirmed, renamed):
        with pytest.raises(ValueError):
            validate_verdict_snapshot_v3(bad)


def test_the_card_built_from_the_sealed_verdict_names_the_option_and_the_note():
    from sag.result_card.build import build_result_card

    card = build_result_card(_sealed_snapshot(BY_OPTION))

    unconfirmed = next(row for row in card.rows if row.key == "unconfirmed")
    assert any(CHECK_LINE in item for item in unconfirmed.items)
    assert any("SAG could not tie this to an option of the command" in note
               for note in card.notes)


def test_a_pinned_tasks_word_stays_the_ci_commands_beside_the_conflict():
    """The v6 rule: a run bound to a pinned task takes its word from the pinned
    CI command alone. The conflict, the check and the band are sealed beside it."""
    from test_verdict_finalizer_dimensions import completion_for, step

    from sag.agent.verdict_finalizer import (
        BuildEvidenceSnapshot,
        _sealed_word,
        test_grain_rates,
    )
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    tests, conflicts = _sealed(BY_OPTION)
    assert TEST_SWITCHED_OFF_CONFLICT in conflicts
    build = BuildEvidenceSnapshot(observed=True, green=True, judgment="success",
                                  source="physical")
    grains, _ = test_grain_rates(tests, set(), set())

    def word(completion):
        return _sealed_word(schema_version=6, phase_records=(), build=build, tests=tests,
                            test_cases=grains["cases"], conflicts=conflicts,
                            completion=completion)

    assert word(completion_for("run-pinned", step())) == "success"
    assert word(None) == "partial"


# --- after review: the validator step that makes the decision ------------------


def _receipt(record, *, sequence, rows=(), reports=(), argv="mvn clean test", action="test"):
    from test_test_goal_skips import _receipt as goal_receipt

    receipt = goal_receipt(record, sequence=sequence, rows=rows, reports=reports, argv=argv,
                           requested_action=action, effective_action=action)
    receipt["working_directory"] = receipt["domain_id"] = ROOT
    return receipt


def _skip(coordinate, cause, *, plugin="surefire"):
    from test_test_goal_skips import _skipped_record

    record = _skipped_record((coordinate, cause), modules=("core", "apps/server", "it", "."))
    goal = record["goals"][0]
    if plugin == "failsafe":
        goal.update(plugin="failsafe", goal="integration-test", execution="default")
    return record


SHOP_OPTION = {"cause": "option", "option": "-Dshop.test.skip=true", "property": "shop.test.skip"}


def _validator(monkeypatch, receipts, *, trunk=None):
    import json as _json

    from sag.agent.physical_validator import PhysicalValidator

    validator = PhysicalValidator(project_path="/workspace")
    monkeypatch.setattr(validator, "_current_scoped_receipts", lambda _root: list(receipts))

    def execute(command, _operation, **_kwargs):
        if command.startswith("ls ") and trunk is not None:
            return {"success": True, "output": "/workspace/.setup_agent/contexts/trunk_1.json\n"}
        if command.startswith("cat ") and trunk is not None:
            return {"success": True, "output": _json.dumps(
                {"environment_summary": {"test_catalog_summary": trunk}})}
        return {"success": False, "output": ""}

    monkeypatch.setattr(validator, "_execute_command_with_logging", execute)
    return validator


TRUNK = {"total_tests": 9500, "by_module": {"core": 40, "server": 4518, "it": 4816}}


def test_the_validator_reads_the_survey_catalog_and_names_the_module(monkeypatch):
    receipts = [_receipt(_skip("apps/server", SHOP_OPTION), sequence=3, rows=("core",),
                         argv="mvn clean test -Dshop.test.skip=true")]
    validator = _validator(monkeypatch, receipts, trunk=TRUNK)

    decision = validator._test_switched_off_decision(ROOT, {})

    assert decision["by_option"] == [{"module": "apps/server", "declared": 4518}]
    assert decision["options"] == ["-Dshop.test.skip=true"]


def test_the_validators_own_catalog_stands_in_when_the_surveys_cannot_be_read(monkeypatch):
    receipts = [_receipt(_skip("apps/server", SHOP_OPTION), sequence=3, rows=("core",))]
    validator = _validator(monkeypatch, receipts, trunk=None)

    decision = validator._test_switched_off_decision(
        ROOT, {"catalog_by_module": {"server": 12}, "catalog_test_count": 12}
    )
    unread = validator._test_switched_off_decision(ROOT, {})

    assert decision["by_option"] == [{"module": "apps/server", "declared": 12}]
    assert unread["unmatched"] == [{"module": "apps/server", "reason": "catalog_unavailable"}]


def test_a_single_module_projects_root_is_judged_against_the_catalogs_total(monkeypatch):
    receipts = [_receipt(_skip(".", SHOP_OPTION), sequence=3,
                         argv="mvn test -Dshop.test.skip=true")]
    validator = _validator(monkeypatch, receipts, trunk={"total_tests": 473, "by_module": {}})

    decision = validator._test_switched_off_decision(ROOT, {})

    assert decision["by_option"] == [{"module": ".", "declared": 473}]


def test_a_build_phase_verify_that_skipped_every_test_is_not_blamed(monkeypatch):
    build = _receipt(
        _skip("it", {"cause": "option", "option": "-DskipTests=true", "property": "skipTests"},
              plugin="failsafe"),
        sequence=2, argv="mvn clean verify -DskipTests", action="verify",
    )
    test = _receipt(_skip("it", {"cause": "unknown", "cause_reason": "project_setting"},
                          plugin="failsafe"),
                    sequence=3, rows=("core", "apps/server"))
    validator = _validator(monkeypatch, [build, test], trunk=TRUNK)

    decision = validator._test_switched_off_decision(ROOT, {})

    assert decision["by_option"] == []
    assert decision["cause_unknown"] == [{"module": "it", "declared": 4816}]


def test_validate_test_status_carries_the_decision(monkeypatch):
    receipts = [_receipt(_skip("apps/server", SHOP_OPTION), sequence=3, rows=("core",))]
    validator = _validator(monkeypatch, receipts, trunk=TRUNK)
    monkeypatch.setattr(validator, "parse_test_reports_with_catalog", lambda _root: {
        "valid": True, "total_tests": 10, "passed_tests": 10, "failed_tests": 0,
        "error_tests": 0, "skipped_tests": 0,
    })
    monkeypatch.setattr(validator, "_test_execution_receipt_summary",
                        lambda _root: {"state": "completed", "reason": "ran"})

    status = validator.validate_test_status("shop")

    assert status["test_switched_off"]["by_option"] == [
        {"module": "apps/server", "declared": 4518}
    ]


# --- a pinned task's own option ------------------------------------------------
#
# A run bound to a pinned task runs what the task says. When the task's own
# Maven command carries the option that switches a module's tests off, those
# tests are outside the task: the run did not leave them unrun. They are a data
# note, not the conflict, the check or the refusal. An option the pinned task
# does not carry is judged as in any other run.

SKIP_ITS = {"cause": "option", "option": "-DskipITs=true", "property": "skipITs"}
PINNED = {
    **BY_OPTION,
    "by_option": [],
    "options": [],
    "cause_unknown": [],
    "by_pinned_task": [{"module": "it", "declared": 4816}],
    "pinned_options": ["-DskipITs=true"],
    "test_action": "test",
}
PINNED_NOTE = (
    "the pinned task's own option `-DskipITs=true` switched off the tests of 1 module that "
    "declares tests: `it` (4,816 declared); the task does not run them, so SAG does not "
    "count them as left unrun"
)


def _pinned_task(*commands):
    import shlex

    from sag.agent.acceptance_task import AcceptanceTask

    return AcceptanceTask.model_validate({
        "repo": "example/shop",
        "sha": "a" * 40,
        "steps": [{"id": f"step-{index}", "runner": "maven", "argv": shlex.split(command)}
                  for index, command in enumerate(commands)],
    })


def test_the_pinned_tasks_options_are_read_in_the_form_a_cause_names_them():
    from sag.agent.skipped_test_goals import pinned_task_options

    task = _pinned_task("mvn -B verify -DskipITs", "mvn test -Dshop.mode=ci")

    assert pinned_task_options(task) == {"-DskipITs=true", "-Dshop.mode=ci"}
    assert pinned_task_options(None) == frozenset()


def test_a_module_switched_off_by_the_pinned_tasks_own_option_is_listed_apart(monkeypatch):
    receipts = [_receipt(_skip("it", SKIP_ITS, plugin="failsafe"), sequence=3,
                         rows=("core", "apps/server"), argv="mvn -B verify -DskipITs",
                         action="verify")]
    validator = _validator(monkeypatch, receipts, trunk=TRUNK)
    unpinned = validator._test_switched_off_decision(ROOT, {})
    validator.docker_orchestrator = SimpleNamespace(
        acceptance_task=_pinned_task("mvn -B verify -DskipITs"))

    decision = validator._test_switched_off_decision(ROOT, {})

    assert unpinned["by_option"] == [{"module": "it", "declared": 4816}]
    assert decision["by_option"] == [] and decision["options"] == []
    assert decision["by_pinned_task"] == [{"module": "it", "declared": 4816}]
    assert decision["pinned_options"] == ["-DskipITs=true"]
    assert decision["cause_unknown"] == []


def test_an_option_the_pinned_task_does_not_carry_is_judged_as_in_any_run(monkeypatch):
    receipts = [_receipt(_skip("apps/server", SHOP_OPTION), sequence=3, rows=("core",),
                         argv="mvn clean test -Dshop.test.skip=true")]
    validator = _validator(monkeypatch, receipts, trunk=TRUNK)
    validator.docker_orchestrator = SimpleNamespace(acceptance_task=_pinned_task("mvn test"))

    decision = validator._test_switched_off_decision(ROOT, {})

    assert decision["by_option"] == [{"module": "apps/server", "declared": 4518}]
    assert "by_pinned_task" not in decision


def test_the_pinned_tasks_own_modules_are_a_note_not_the_conflict_or_the_check():
    from sag.agent.verdict_finalizer import validate_verdict_snapshot_v3
    from sag.verdict import TEST_SWITCHED_OFF_CONFLICT

    tests, conflicts = _sealed(PINNED)
    snapshot = _sealed_snapshot(PINNED)
    payload = snapshot.model_dump(mode="json")
    card = _card(PINNED)

    assert TEST_SWITCHED_OFF_CONFLICT not in conflicts
    assert _word(tests, conflicts) == "success"
    assert snapshot.verdict == "success"
    assert payload["rates"]["test"]["cases"]["band"] == "fully"
    assert len(payload["sag_checks"]) == 4
    assert validate_verdict_snapshot_v3(payload) == snapshot
    assert PINNED_NOTE in card.notes
    unconfirmed = next((row for row in card.rows if row.key == "unconfirmed"), None)
    assert unconfirmed is None or not any("switched off" in i for i in unconfirmed.items)


def test_the_pinned_tasks_own_modules_count_in_the_gates_reason_and_are_never_refused(
    phase_tool,
):
    gate = _gate(PINNED)

    assert gate.accepted
    assert gate.reason.endswith("the tests of 1 module that declares tests were switched off")
    assert _done(phase_tool(PINNED)).error_code is None


def test_a_decision_that_names_the_pinned_tasks_modules_without_its_options_is_refused():
    from sag.agent.skipped_test_goals import validate_switched_off

    no_options = {key: value for key, value in PINNED.items() if key != "pinned_options"}
    empty = {**PINNED, "by_pinned_task": [], "pinned_options": []}
    bad_entry = {**PINNED, "by_pinned_task": [{"module": "it"}]}

    assert validate_switched_off(PINNED) == PINNED
    for bad in (no_options, empty, bad_entry):
        with pytest.raises(ValueError):
            validate_switched_off(bad)
