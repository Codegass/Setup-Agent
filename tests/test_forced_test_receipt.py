"""The test gate accepts the test evidence SAG itself produced.

The records are cut down from the dev3 run's commons-imaging and commons-bcel
attempts: the model's build was a bare ``mvn`` (the project's default goal,
which ran every test), the test gate answered ``TEST_ATTEMPT_REQUIRED``, the
controller forced ``--fail-at-end -Dmaven.test.failure.ignore=true test``, and
every later close was refused ``test_execution_unavailable``. The bare build
receipt was the cause: its contract's expected argv is the empty string, which
the completion reader took for "no binding", so that receipt stayed unresolved
beside every later receipt, whoever had issued it.
"""

import hashlib

import pytest
from test_receipt_assessor import ABSENT, contract_for, receipt_for, wrote_reports
from test_test_attempt_policy import _ready_state

from sag.agent.action_intents import action_fingerprint
from sag.agent.attempt_policy import (
    TestAttemptRequirement as Requirement,
    TestCandidateResolution as Resolution,
    required_test_attempt,
)
from sag.agent.evidence_state import StateScope
from sag.agent.phase_gates import ValidatorState, check_phase_claim
from sag.agent.phase_machine import PhaseClaim, PhaseOutcome
from sag.agent.physical_validator import PhysicalValidator
from sag.agent.verdict_finalizer import _fold_test_stats

ROOT = "/workspace/proj"
MVN = "/opt/apache-maven-3.9.9/bin/mvn"
FORCED_ARGV = f"{MVN} --fail-at-end -Dmaven.test.failure.ignore=true test"


def _totals(passed, failed=0, skipped=0):
    reported = passed + failed + skipped
    return {
        "errors": 0,
        "failed": failed,
        "passed": passed,
        "report_count": 1,
        "reported": reported,
        "skipped": skipped,
    }


def _rows_and_outcomes(sequence, statuses):
    rows = {
        "status": "complete",
        "rows": [
            {"execution_id": f"{sequence}-{index}", "outcome": status}
            for index, status in enumerate(statuses)
        ],
    }
    outcomes = {
        "nodes": [
            {
                "node_id": f"case-{index}",
                "status": status,
                **({"reason": "expected result differed"} if status == "failed" else {}),
            }
            for index, status in enumerate(statuses)
        ]
    }
    return rows, outcomes


def default_goal_build(sequence=1, *, argv_args="", statuses=("passed", "passed")):
    """The model's `build(command="mvn ...")`, dispatched as Maven `run`.

    With no arguments this is commons-imaging's control-000077: a bare `mvn`
    whose contract freezes `expected_argv: ""`. With arguments it is
    commons-io's `mvn --errors ...`, the shape that was always accepted.
    """
    command = "mvn" + (f" {argv_args}" if argv_args else "")
    params = {
        "command": command,
        "source_command": command,
        "system": "maven",
        "working_directory": ROOT,
    }
    contract = contract_for(
        "run",
        envelope_id=f"envelope-{sequence:06d}",
        params=params,
        intent_exact_params=params,
        intent_id=f"intent-build-{sequence}",
        intent_domain_id=f"build:{ROOT}",
        action_fingerprint=action_fingerprint(
            domain_id=f"build:{ROOT}", tool="build", params=params
        ),
        expected_argv=argv_args,
        # Derived from the command, as the build tool derives them.
        expected_observations=ABSENT,
        direct_falsifiers=ABSENT,
    )
    rows, outcomes = _rows_and_outcomes(sequence, statuses)
    receipt = receipt_for(
        requested_action="run",
        effective_action="run",
        receipt_id=f"inv-maven-1-{sequence:04d}",
        argv=MVN + (f" {argv_args}" if argv_args else ""),
        compliance="exact",
        contract_id=contract["contract_id"],
        contract_hash=contract["contract_hash"],
        lifecycle_state="finished",
        report_delta=wrote_reports(),
        output_content_hash=hashlib.sha256(f"output-{sequence}".encode()).hexdigest(),
        testcase_execution_rows=rows,
        testcase_outcomes=outcomes,
        testcase_execution_totals=_totals(
            statuses.count("passed"), statuses.count("failed"), statuses.count("skipped")
        ),
    )
    return receipt, contract


def forced_test_run(sequence=2, *, statuses=("passed", "passed"), finished=True):
    """The controller's phase-floor action, commons-imaging's control-000136."""
    params = {"action": "test", "working_directory": ROOT}
    contract = contract_for(
        "test",
        envelope_id=f"forced-{sequence:06d}",
        params=params,
        intent_exact_params=params,
        intent_id=f"intent-forced-{sequence}",
        intent_source="controller",
        action_fingerprint=action_fingerprint(
            domain_id=f"test:{ROOT}", tool="build", params=params
        ),
        expected_argv="--fail-at-end test",
    )
    rows, outcomes = _rows_and_outcomes(sequence, statuses)
    receipt = receipt_for(
        action="test",
        receipt_id=f"inv-maven-1-{sequence:04d}",
        argv=FORCED_ARGV,
        compliance="equivalent",
        contract_id=contract["contract_id"],
        contract_hash=contract["contract_hash"],
        # The failure-ignore flag makes the exit 0 even when tests are red;
        # only the counted failures can say so.
        exit_code=0 if finished else 143,
        outcome="completed" if finished else "failed",
        lifecycle_state="finished" if finished else "vanished",
        report_delta=wrote_reports(),
        output_content_hash=hashlib.sha256(f"output-{sequence}".encode()).hexdigest(),
        testcase_execution_rows=rows,
        testcase_outcomes=outcomes,
        testcase_execution_totals=_totals(
            statuses.count("passed"), statuses.count("failed"), statuses.count("skipped")
        ),
    )
    if not finished:
        receipt["termination_reason"] = "terminated"
    return receipt, contract


def assessments_for(*records):
    published = []
    for receipt, _contract in records:
        code = "expectation_met" if receipt["exit_code"] == 0 else "expectation_unmet"
        published.append({"receipt_id": receipt["receipt_id"], "typed_code": code})
        if receipt["exit_code"] != 0:
            published.append({"receipt_id": receipt["receipt_id"], "typed_code": "execution_fault"})
        published.append(
            {
                "receipt_id": receipt["receipt_id"],
                "typed_code": "assessment_bundle_complete",
                "scope": receipt["output_content_hash"],
                "fingerprints": {
                    key: str(receipt[key])
                    for key in (
                        "target_sha",
                        "survey_fingerprint",
                        "config_fingerprint",
                        "document_map_fingerprint",
                        "domain_id",
                        "fact_epoch",
                    )
                    if key in receipt
                },
            }
        )
    return published


def validator_with(monkeypatch, *records):
    """The real completion reader and the real contract binding check.

    Only the container reads are replaced: the receipts, the assessments and
    the frozen contracts come back exactly as the run published them.
    """
    validator = PhysicalValidator(
        docker_orchestrator=type("Orch", (), {"execute_command": lambda self, _c: {}})(),
        project_path="/workspace",
    )
    receipts = [receipt for receipt, _ in records]
    contracts = {contract["contract_id"]: contract for _, contract in records}
    monkeypatch.setattr(validator, "_current_scoped_receipts", lambda _root: receipts)
    monkeypatch.setattr(
        validator, "_read_live_evidence_assessments", lambda: assessments_for(*records)
    )
    monkeypatch.setattr(
        "sag.agent.invocation_contracts.read_frozen_contract",
        lambda _execute, contract_id: contracts.get(contract_id),
    )
    return validator


def floor(validator):
    primary = Requirement(
        root=ROOT,
        system="maven",
        required_action={"tool": "build", "params": {"action": "test", "working_directory": ROOT}},
    )
    return required_test_attempt(
        _ready_state(),
        None,
        phase="test",
        attempt_id="test-1",
        validator=validator,
        resolution=Resolution(
            status="available",
            project_root=ROOT,
            workspace_root="/workspace",
            primary=primary,
            candidates=(primary,),
        ),
    )


class _GateValidator:
    """The test gate's input, with completion from the real receipt reader."""

    def __init__(self, validator, counted):
        self._validator, self._counted = validator, counted

    def validate_test_status(self, project_name=None):
        summary = self._validator._test_execution_receipt_summary(ROOT)
        passed, failed = self._counted
        return {
            "has_test_reports": True,
            "evidence_status": "success" if not failed else "failed",
            "status": "SUCCESS" if not failed else "FAILED",
            "reason": f"{passed} passed, {failed} failed",
            "report_files": [f"{ROOT}/target/surefire-reports/TEST-a.xml"],
            "total_tests": passed + failed,
            "failed_tests": failed,
            "test_stats": {
                "discovered": passed + failed,
                "executed": passed + failed,
                "passed": passed,
                "failed": failed,
                "errors": 0,
                "skipped": 0,
            },
            "unique_tests": passed + failed,
            "unique_passed_tests": passed,
            "unique_failed_tests": failed,
            "unique_error_tests": 0,
            "unique_skipped_tests": 0,
            "receipt_scoped": True,
            "test_execution_state": summary["state"],
            "test_execution_reason": summary.get("reason"),
            "test_execution_receipt_ids": list(summary.get("receipt_ids") or ()),
        }


def _test_gate(validator, counted, claimed=PhaseOutcome.SUCCESS):
    from test_phase_gates import _orch

    return check_phase_claim(
        "test",
        PhaseClaim(phase="test", claimed_outcome=claimed),
        validator=_GateValidator(validator, counted),
        orchestrator=_orch(),
        project_name="proj",
    )


def _sealed_test_judgment(gate):
    state = _ready_state()
    state.register_fact(
        StateScope.TEST_RUNTIME,
        "test.stats",
        gate.validated_facts["test.stats"],
        gate.decision_id,
    )
    stats, _conflicts = _fold_test_stats(state)
    return stats


# -- the build-phase default-goal receipt (root cause 1) ---------------------


def test_bare_default_goal_receipt_is_bound_to_its_contract(monkeypatch):
    build = default_goal_build()
    validator = validator_with(monkeypatch, build)

    assert build[1]["expected_argv"] == ""
    assert validator._test_execution_contract(build[0]) is not None


def test_default_goal_run_that_ran_the_tests_discharges_the_test_floor(monkeypatch):
    validator = validator_with(monkeypatch, default_goal_build())

    summary = validator._test_execution_receipt_summary(ROOT)
    assert summary["state"] == "completed"
    assert summary["terminal_attempt_receipt_ids"] == ["inv-maven-1-0001"]
    # No TEST_ATTEMPT_REQUIRED, so no forced rerun of tests that already ran.
    assert floor(validator) is None


def test_commons_io_shaped_default_goal_run_is_unchanged(monkeypatch):
    build = default_goal_build(argv_args="--errors --batch-mode -DtrimStackTrace=false")
    validator = validator_with(monkeypatch, build)

    assert validator._test_execution_receipt_summary(ROOT)["state"] == "completed"
    assert floor(validator) is None


def test_an_argv_that_differs_from_the_empty_contract_stays_unbound(monkeypatch):
    receipt, contract = default_goal_build()
    receipt["argv"] = f"{MVN} -DskipTests"
    validator = validator_with(monkeypatch, (receipt, contract))

    assert validator._test_execution_contract(receipt) is None
    assert floor(validator) is not None


def test_a_default_goal_run_without_test_results_does_not_discharge_the_floor(monkeypatch):
    receipt, contract = default_goal_build(statuses=())
    receipt.pop("testcase_execution_totals")
    receipt["report_delta"] = {"new": [], "changed": []}
    validator = validator_with(monkeypatch, (receipt, contract))

    assert floor(validator) is not None


# -- the forced run's receipt (point 1) --------------------------------------


def test_forced_run_after_a_default_goal_build_closes_the_test_phase_passed(monkeypatch):
    validator = validator_with(monkeypatch, default_goal_build(), forced_test_run())

    summary = validator._test_execution_receipt_summary(ROOT)
    assert summary["state"] == "completed"
    assert summary["unresolved_receipt_ids"] == []

    gate = _test_gate(validator, (2, 0))
    assert gate.accepted is True
    assert gate.code == "test_execution_observed"
    assert gate.validator_state is ValidatorState.GREEN
    assert gate.validated_outcome is PhaseOutcome.SUCCESS
    assert _sealed_test_judgment(gate).judgment == "success"


def test_forced_run_alone_closes_the_test_phase_as_a_model_test_run_would(monkeypatch):
    forced = validator_with(monkeypatch, forced_test_run())
    forced_gate = _test_gate(forced, (2, 0))

    model_receipt, model_contract = forced_test_run()
    model_contract = dict(model_contract)
    validator = validator_with(monkeypatch, (model_receipt, model_contract))
    model_gate = _test_gate(validator, (2, 0))

    assert forced_gate.accepted is model_gate.accepted is True
    assert forced_gate.code == model_gate.code == "test_execution_observed"


def test_forced_run_with_a_failed_test_keeps_the_failure_from_the_counts(monkeypatch):
    validator = validator_with(
        monkeypatch, default_goal_build(), forced_test_run(statuses=("passed", "failed"))
    )

    summary = validator._test_execution_receipt_summary(ROOT)
    # Exit 0 under -Dmaven.test.failure.ignore=true; the run still finished.
    assert summary["state"] == "completed"

    gate = _test_gate(validator, (1, 1), claimed=PhaseOutcome.FAILED)
    assert gate.accepted is True
    assert gate.validated_facts["test.stats"]["execution_state"] == "completed"
    assert gate.validated_facts["test.stats"]["unique"]["failed"] == 1
    sealed = _sealed_test_judgment(gate)
    assert sealed.unique.failed == 1
    assert sealed.unique.passed == 1


def test_forced_run_that_did_not_reach_its_end_does_not_close_the_phase(monkeypatch):
    validator = validator_with(monkeypatch, default_goal_build(), forced_test_run(finished=False))

    summary = validator._test_execution_receipt_summary(ROOT)
    assert summary["state"] != "completed"
    assert summary["interrupted_receipt_ids"] == ["inv-maven-1-0002"]

    gate = _test_gate(validator, (2, 0))
    assert gate.code != "test_execution_observed"
    assert gate.validated_outcome is not PhaseOutcome.SUCCESS


# -- commons-validator's publication_conflict (point 3) ----------------------


def test_the_same_refusal_reopens_the_same_repair_context_after_a_cwd_change(tmp_path):
    """commons-validator control-000125 and -000147: one refusal, graded twice.

    The repair context's identity comes from the gate's assessment, so the same
    refusal names the same context. Between the two, the model's bash call ran
    in /workspace, the context's domain followed the last working directory,
    and the second publication of that one identity carried different bytes:
    publication_conflict, and the run aborted.
    """
    from test_gate_repair_evidence_links import repair_case

    engine, claim, gate = repair_case(tmp_path, ["output-current"])
    first, status = engine._install_repair_context(claim, gate)
    assert status == "persisted"
    assert first.domain_id.endswith(":/workspace/proj")

    engine.successful_states = {"working_directory": "/workspace"}
    second, status = engine._install_repair_context(claim, gate)

    assert status == "persisted"
    assert second == first


# -- a build that cleaned up after itself (point 4) ---------------------------

# commons-dbutils' root POM, cut down: its default goal cleans after verify.
DBUTILS_GOAL = (
    "clean verify apache-rat:check japicmp:cmp checkstyle:check spotbugs:check "
    "pmd:check pmd:cpd-check clean javadoc:javadoc"
)
POM_TEMPLATE = """<project>
  <modelVersion>4.0.0</modelVersion>
  <artifactId>commons-dbutils</artifactId>
  <build>
    <defaultGoal>{goal}</defaultGoal>
  </build>
</project>
"""
DBUTILS_POM = POM_TEMPLATE.format(goal=DBUTILS_GOAL)
PLAIN_POM = POM_TEMPLATE.format(goal="clean verify")


def _zero_class_build(monkeypatch, *, pom=DBUTILS_POM, argv_args="", exit_code=0, later=()):
    """commons-dbutils control-000065..000083: the bare `mvn` succeeded and the
    class files were gone when the gate looked (the Java sources were not)."""
    from test_physical_validator import _coverage_validator

    import sag.agent.receipt_structure as receipt_structure

    validator = _coverage_validator(0.0, found=[], missing=["classes"], threshold=0.1)
    root = "/workspace/m"
    receipt, contract = default_goal_build(argv_args=argv_args, statuses=())
    receipt.update(
        working_directory=root,
        actual_cwd=root,
        exit_code=exit_code,
        outcome="completed" if exit_code == 0 else "failed",
        report_delta={"new": [], "changed": []},
    )
    receipt.pop("testcase_execution_totals")
    contract = dict(contract, expected_cwd=root)
    records = [(receipt, contract), *later]
    contracts = {c["contract_id"]: c for _, c in records}

    def execute(command, **_kwargs):
        if command == f"cat -- {root}/pom.xml":
            return {"exit_code": 0, "output": pom}
        return {"exit_code": 1, "output": ""}

    monkeypatch.setattr(
        validator, "_current_scoped_receipts", lambda _root: [r for r, _ in records]
    )
    monkeypatch.setattr(
        validator, "_read_live_evidence_assessments", lambda: assessments_for(*records)
    )
    monkeypatch.setattr(
        "sag.agent.invocation_contracts.read_frozen_contract",
        lambda _execute, contract_id: contracts.get(contract_id),
    )
    monkeypatch.setattr("sag.runtime.container_io.resolve_control_execute", lambda _o: execute)
    monkeypatch.setattr(receipt_structure, "single_maven_module_proven", lambda *_a: True)
    # The binding check compares the receipt with its contract: same cwd.
    monkeypatch.setattr(
        "sag.agent.physical_validator.PhysicalValidator._test_execution_contract",
        lambda self, r: contracts.get(r.get("contract_id"))
        if r.get("argv", "").split()[1:] == contracts[r["contract_id"]]["expected_argv"].split()
        else None,
    )
    return validator


def test_a_successful_bare_mvn_whose_default_goal_cleans_after_building_is_not_build_red(
    monkeypatch,
):
    result = _zero_class_build(monkeypatch).validate_build_status("m")

    assert result["success"] is True
    assert result["build_complete"] is True
    assert result["evidence_status"] == "success"
    assert result["evidence"]["authority"] == "self_cleaned_build_receipt"
    assert "No compiled .class files found" not in result["reason"]
    assert "ran clean after the build" in result["reason"]
    # The judgment the build gate and the finalizer share.
    from sag.agent.module_coverage import physical_build_judgment

    assert physical_build_judgment(result) == "success"


def test_a_trailing_clean_on_the_command_line_counts_the_same(monkeypatch):
    validator = _zero_class_build(monkeypatch, pom=PLAIN_POM, argv_args="-B verify clean")
    result = validator.validate_build_status("m")

    assert result["success"] is True
    assert result["evidence"]["self_cleaned_goals"] == ["verify", "clean"]


def test_the_same_run_without_a_trailing_clean_is_refused_as_today(monkeypatch):
    result = _zero_class_build(monkeypatch, pom=PLAIN_POM).validate_build_status("m")

    assert result["success"] is False
    assert result["evidence_status"] == "blocked"
    assert "No compiled .class files found" in result["reason"]
    assert "authority" not in result["evidence"]


@pytest.mark.parametrize(
    "argv_args", ["verify clean compile", "verify clean surefire:test", "clean"]
)
def test_a_clean_that_a_later_goal_undoes_or_no_build_before_it_stays_red(monkeypatch, argv_args):
    validator = _zero_class_build(monkeypatch, pom=PLAIN_POM, argv_args=argv_args)
    result = validator.validate_build_status("m")

    assert result["success"] is False
    assert "No compiled .class files found" in result["reason"]


def test_a_failed_run_that_ended_in_clean_is_still_red(monkeypatch):
    result = _zero_class_build(monkeypatch, exit_code=1).validate_build_status("m")

    assert result["success"] is False
    assert "No compiled .class files found" in result["reason"]


def test_a_later_maven_run_takes_the_question_back(monkeypatch):
    later_receipt, later_contract = default_goal_build(2, argv_args="clean", statuses=())
    later_receipt.update(
        working_directory="/workspace/m",
        actual_cwd="/workspace/m",
        report_delta={"new": [], "changed": []},
    )
    later_receipt.pop("testcase_execution_totals")
    later = ((later_receipt, dict(later_contract, expected_cwd="/workspace/m")),)
    result = _zero_class_build(monkeypatch, later=later).validate_build_status("m")

    assert result["success"] is False
    assert "No compiled .class files found" in result["reason"]
