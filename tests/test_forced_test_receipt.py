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
    """The test gate's input, built from the receipts by production code.

    The completion state is the real receipt reader's. The counts are the
    newest completed receipt's own totals, and the status words come from the
    validator's own ``decide_test_evidence``, so nothing here is a literal the
    test chose: a red test reaches the gate only because the receipt counted it.
    """

    def __init__(self, validator):
        self._validator = validator

    def validate_test_status(self, project_name=None):
        from sag.agent.physical_validator import decide_test_evidence
        from sag.agent.receipt_suite_totals import receipt_suite_totals

        summary = self._validator._test_execution_receipt_summary(ROOT)
        receipts = {
            receipt["receipt_id"]: receipt
            for receipt in self._validator._current_scoped_receipts(ROOT) or ()
        }
        counted = [
            receipts[receipt_id]
            for receipt_id in summary.get("terminal_attempt_receipt_ids") or ()
            if receipt_id in receipts
        ]
        totals = receipt_suite_totals(counted[-1]) if counted else None
        passed = totals.passed if totals else 0
        failed = totals.failed if totals else 0
        errors = totals.errors if totals else 0
        skipped = totals.skipped if totals else 0
        executed = passed + failed + errors
        status, evidence_status, reason = decide_test_evidence(
            valid=bool(totals),
            executed=executed,
            discovered=executed + skipped,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
        )
        return {
            "has_test_reports": bool(totals),
            "evidence_status": evidence_status,
            "status": status,
            "reason": reason,
            "report_files": [f"{ROOT}/target/surefire-reports/TEST-a.xml"],
            "total_tests": executed,
            "failed_tests": failed,
            "test_stats": {
                "discovered": executed + skipped,
                "executed": executed,
                "passed": passed,
                "failed": failed,
                "errors": errors,
                "skipped": skipped,
            },
            "unique_tests": executed,
            "unique_passed_tests": passed,
            "unique_failed_tests": failed,
            "unique_error_tests": errors,
            "unique_skipped_tests": skipped,
            "receipt_scoped": True,
            "test_execution_state": summary["state"],
            "test_execution_reason": summary.get("reason"),
            "test_execution_receipt_ids": list(summary.get("receipt_ids") or ()),
        }


def _test_gate(validator, claimed=PhaseOutcome.SUCCESS):
    from test_phase_gates import _orch

    return check_phase_claim(
        "test",
        PhaseClaim(phase="test", claimed_outcome=claimed),
        validator=_GateValidator(validator),
        orchestrator=_orch(),
        project_name="proj",
    )


def _sealed_test_stats(gate):
    state = _ready_state()
    state.register_fact(
        StateScope.TEST_RUNTIME,
        "test.stats",
        gate.validated_facts["test.stats"],
        gate.decision_id,
    )
    return _fold_test_stats(state)


def _sealed_test_judgment(gate):
    stats, _conflicts = _sealed_test_stats(gate)
    return stats


def model_test_run(sequence=2, *, statuses=("passed", "passed")):
    """The model's own `build(command="mvn test")`: commons-dbutils ic-c1176965373c."""
    command = "mvn test"
    params = {
        "command": command,
        "source_command": command,
        "system": "maven",
        "working_directory": ROOT,
    }
    contract = contract_for(
        "test",
        envelope_id=f"envelope-{sequence:06d}",
        params=params,
        intent_exact_params=params,
        intent_id=f"intent-model-test-{sequence}",
        intent_source="model",
        intent_domain_id=f"test:{ROOT}",
        action_fingerprint=action_fingerprint(
            domain_id=f"test:{ROOT}", tool="build", params=params
        ),
        expected_argv="test",
    )
    rows, outcomes = _rows_and_outcomes(sequence, statuses)
    receipt = receipt_for(
        action="test",
        receipt_id=f"inv-maven-1-{sequence:04d}",
        argv=f"{MVN} test",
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


def test_a_default_goal_run_with_only_the_reporting_flag_is_bound_the_same(monkeypatch):
    """`mvn -Dmaven.test.failure.ignore=true` is the same default goal as `mvn`."""
    build = default_goal_build(argv_args="-Dmaven.test.failure.ignore=true")
    validator = validator_with(monkeypatch, build)

    assert validator._test_execution_contract(build[0]) is not None
    assert validator._test_execution_receipt_summary(ROOT)["state"] == "completed"
    assert floor(validator) is None

    beside_forced = validator_with(monkeypatch, build, forced_test_run())
    summary = beside_forced._test_execution_receipt_summary(ROOT)
    assert summary["state"] == "completed"
    assert summary["unresolved_receipt_ids"] == []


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

    gate = _test_gate(validator)
    assert gate.accepted is True
    assert gate.code == "test_execution_observed"
    assert gate.validator_state is ValidatorState.GREEN
    assert gate.validated_outcome is PhaseOutcome.SUCCESS
    assert _sealed_test_judgment(gate).judgment == "success"


def test_forced_run_closes_the_test_phase_as_the_models_own_test_run_would(monkeypatch):
    """Same evidence, same answer, whoever issued the command.

    The forced record is commons-imaging's control-000136 (controller intent,
    `{action: test}`, argv `--fail-at-end test`, compliance equivalent); the
    model's is commons-dbutils' own `mvn test` (model intent, a command
    parameter, argv `test`, compliance exact).
    """
    forced_receipt, forced_contract = forced_test_run()
    model_receipt, model_contract = model_test_run()
    assert forced_contract["intent_source"] == "controller"
    assert model_contract["intent_source"] == "model"
    assert forced_receipt["compliance"] != model_receipt["compliance"]

    forced_gate = _test_gate(validator_with(monkeypatch, (forced_receipt, forced_contract)))
    model_gate = _test_gate(validator_with(monkeypatch, (model_receipt, model_contract)))

    for gate in (forced_gate, model_gate):
        assert gate.accepted is True
        assert gate.code == "test_execution_observed"
        assert gate.validator_state is ValidatorState.GREEN
        assert gate.validated_outcome is PhaseOutcome.SUCCESS
    assert (
        forced_gate.validated_facts["test.stats"]["unique"]
        == model_gate.validated_facts["test.stats"]["unique"]
    )


def test_a_red_test_in_the_forced_run_stays_in_the_counts_and_never_reads_as_passed(
    monkeypatch,
):
    """The forced run exits 0 under -Dmaven.test.failure.ignore=true.

    The failure comes only from the receipt's counted results. SAG's test
    phase grades execution, not pass rate (tests/test_phase_gates.py::
    test_red_tests_never_reject_a_test_phase_close), so the close is accepted
    as observed, exactly as for a model-issued run, and the red test is
    carried into the sealed counts and conflicts.

    The gate's input here is ``_GateValidator``: its counts are the receipt's
    own totals, derived by this test, not by the production report parser.
    That ``validate_test_status`` takes a receipt's red test from its report
    files is pinned by tests/test_jvm_teststats_identity.py::
    test_red_in_one_module_does_not_erase_pass_in_the_other and
    tests/test_physical_validator.py (``parse_test_reports``).
    """
    validator = validator_with(
        monkeypatch, default_goal_build(), forced_test_run(statuses=("passed", "failed"))
    )

    summary = validator._test_execution_receipt_summary(ROOT)
    assert summary["state"] == "completed"

    gate = _test_gate(validator, claimed=PhaseOutcome.SUCCESS)
    assert gate.accepted is True
    assert gate.code == "test_execution_observed"
    assert gate.validator_state is ValidatorState.GREEN
    assert gate.validated_outcome is PhaseOutcome.SUCCESS
    assert gate.validated_facts["test.stats"]["execution_state"] == "completed"
    assert gate.validated_facts["test.stats"]["unique"]["failed"] == 1
    sealed, conflicts = _sealed_test_stats(gate)
    assert sealed.judgment == "success"
    assert sealed.unique.failed == 1
    assert sealed.unique.passed == 1
    assert "test_failures_detected" in conflicts

    # The same forced run with every test green counts no failure.
    green = validator_with(monkeypatch, default_goal_build(), forced_test_run())
    assert _test_gate(green).validated_facts["test.stats"]["unique"]["failed"] == 0


def _unfinished(change, assessed_met):
    receipt, contract = forced_test_run()
    change(receipt)

    def assessments():
        published = assessments_for((receipt, contract))
        if assessed_met:
            published = [
                item
                for item in published
                if item["typed_code"] not in {"expectation_unmet", "execution_fault"}
            ]
            if not any(item["typed_code"] == "expectation_met" for item in published):
                published.append({"receipt_id": receipt["receipt_id"], "typed_code": "expectation_met"})
        return published

    return receipt, contract, assessments


@pytest.mark.parametrize(
    "change, assessed_met",
    [
        pytest.param(
            lambda r: r.update(exit_code=143, outcome="failed"), False, id="killed-exit-143"
        ),
        pytest.param(lambda r: r.update(lifecycle_state="vanished"), True, id="vanished"),
        pytest.param(
            lambda r: r.update(termination_reason="terminated"), True, id="termination-reason"
        ),
        pytest.param(
            lambda r: (
                r.update(exit_code=124, outcome="failed"),
                r.pop("testcase_execution_rows"),
                r.pop("testcase_outcomes"),
                r.pop("testcase_execution_totals"),
                r.update(report_delta={"new": [], "changed": []}),
            ),
            False,
            id="timeout-without-rows",
        ),
    ],
)
def test_forced_run_that_did_not_reach_its_end_does_not_close_the_phase(
    monkeypatch, change, assessed_met
):
    receipt, contract, assessments = _unfinished(change, assessed_met)
    validator = validator_with(monkeypatch, default_goal_build(), (receipt, contract))
    build = default_goal_build()
    monkeypatch.setattr(
        validator,
        "_read_live_evidence_assessments",
        lambda: [*assessments_for(build), *assessments()],
    )

    summary = validator._test_execution_receipt_summary(ROOT)
    assert summary["state"] != "completed"

    alone = validator_with(monkeypatch, (receipt, contract))
    monkeypatch.setattr(alone, "_read_live_evidence_assessments", assessments)
    assert alone._test_execution_receipt_summary(ROOT)["state"] != "completed"
    gate = _test_gate(alone)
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


def test_a_restarted_engine_reopens_the_context_it_recovered(tmp_path):
    """A new process recovers the pending context from the control stream but
    holds no memory of what it opened; the same refusal must still name it."""
    from test_gate_repair_evidence_links import repair_case

    engine, claim, gate = repair_case(tmp_path, ["output-current"])
    first, status = engine._install_repair_context(claim, gate)
    assert status == "persisted"

    engine._pending_repair_context = first  # what _restore_active_repair_context rebuilds
    del engine._repair_contexts_by_trigger
    engine.successful_states = {"working_directory": "/workspace"}
    second, status = engine._install_repair_context(claim, gate)

    assert status == "persisted"
    assert second == first


def test_a_restarted_engine_finds_the_published_context_without_a_pending_one(tmp_path):
    from test_gate_repair_evidence_links import repair_case

    engine, claim, gate = repair_case(tmp_path, ["output-current"])
    first, status = engine._install_repair_context(claim, gate)
    assert status == "persisted"

    del engine._repair_contexts_by_trigger
    engine._pending_repair_context = None
    engine.successful_states = {"working_directory": "/workspace"}
    second, status = engine._install_repair_context(claim, gate)

    assert status == "persisted"
    assert second == first


def test_the_second_refusal_opens_without_a_harness_failure_and_repair_can_go_on():
    """The whole control path for the commons-validator shape, twice.

    After the second refusal a repair action in the context's own directory
    passes the lineage check. The context keeps the directory of the first
    refusal; an action from another directory must name that one (see the
    report: the domain rule itself is unchanged).
    """
    from test_terminal_claim_convergence import _engine, _rejected, _repair_call

    engine = _engine()
    first = engine._prepare_rejected_completion(_rejected("done"))
    assert engine._apply_rejected_completion_control(first) is False
    assert first.context is not None

    engine.successful_states = {"working_directory": "/workspace"}
    second = engine._prepare_rejected_completion(_rejected("done"))
    assert second.context == first.context
    assert engine._apply_rejected_completion_control(second) is False
    assert getattr(engine, "_fatal_harness_control_failure", None) is None

    directory = first.context.domain_id.partition(":")[2]
    params = {"action": "deps", "working_directory": directory}
    call = _repair_call(second.context)
    call.raw_params = dict(params)
    intent = engine._mint_model_action_intent(call, params)
    engine._validate_action_intent_repair_lineage(call, params, intent)
    assert intent.repair_context_id == first.context.repair_context_id


# -- a build that cleaned up after itself (point 4) ---------------------------

# commons-dbutils' default goal: it cleans after verify, then writes javadoc.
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


def _large_pom(goal=DBUTILS_GOAL):
    """A root POM of commons-dbutils' size (405 lines), the default goal mid-file.

    Above 10,000 characters and 150 lines, which is where the orchestrator's
    presentation output replaces the middle of an XML file.
    """
    developers = "\n".join(
        f"    <developer>\n      <name>Developer {index}</name>\n"
        f"      <email>dev{index}@example.invalid</email>\n"
        f"      <roles><role>committer</role></roles>\n    </developer>"
        for index in range(40)
    )
    contributors = developers.replace("developer>", "contributor>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<project>\n'
        "  <modelVersion>4.0.0</modelVersion>\n"
        "  <groupId>org.example</groupId>\n  <artifactId>commons-dbutils</artifactId>\n"
        "  <version>1.9-SNAPSHOT</version>\n"
        f"  <developers>\n{developers}\n  </developers>\n"
        f"  <build>\n    <defaultGoal>{goal}</defaultGoal>\n  </build>\n"
        f"  <contributors>\n{contributors}\n  </contributors>\n"
        "</project>\n"
    )


class _TruncatingControl:
    """The host-control executor as DockerOrchestrator answers it.

    Presentation output (``truncate_output=True``, the default) goes through
    the orchestrator's own XML-aware truncation, with its thresholds.
    """

    def __init__(self, files):
        self.files = dict(files)

    def execute_control_command(self, command, truncate_output=True, **_kwargs):
        from sag.docker_orch.orch import DockerOrchestrator

        c = command.strip()
        if " diff --quiet HEAD -- " in f" {c}":
            return {"success": True, "exit_code": 0, "output": ""}
        for path, text in self.files.items():
            if c == f"cat -- {path}":
                output = text
                if (
                    truncate_output
                    and len(output) > 10000
                    and len(output.split("\n")) > 100
                    and DockerOrchestrator._is_xml_content(None, output, c)
                ):
                    output = DockerOrchestrator._smart_xml_truncate(None, output, max_lines=150)
                return {"success": True, "exit_code": 0, "output": output}
        return {"success": False, "exit_code": 1, "output": "No such file or directory"}


def test_the_default_goal_is_read_from_the_whole_pom_not_the_presentation_output():
    """commons-dbutils' run logged `Applied XML-aware truncation: 405 lines -> 239`
    for its own `cat pom.xml`; the goal list must come from the whole file."""
    from sag.docker_orch.orch import DockerOrchestrator

    pom = _large_pom()
    assert len(pom) > 10000 and len(pom.splitlines()) > 150
    shown = DockerOrchestrator._smart_xml_truncate(None, pom, max_lines=150)
    assert "<defaultGoal>" not in shown  # what the presentation path returns

    validator = PhysicalValidator(
        docker_orchestrator=_TruncatingControl({f"{ROOT}/pom.xml": pom}),
        project_path="/workspace",
    )
    receipt, _contract = default_goal_build()

    goals = validator._maven_goals_ending_in_clean(receipt, ROOT)
    assert goals == tuple(DBUTILS_GOAL.split())


class _CleanedTree:
    """commons-dbutils after its bare `mvn`: the POM and the sources, no classes."""

    def __init__(self, pom, *, pom_unchanged=True, maven_config=None, maven_config_read=True):
        from test_physical_validator import FakeBuildOrchestrator

        class Tree(FakeBuildOrchestrator):
            def read_file(inner, path):
                if path == f"{ROOT}/pom.xml":
                    return {"success": True, "exit_code": 0, "content": pom}
                if path == f"{ROOT}/.mvn/maven.config":
                    if not maven_config_read:
                        # The read itself did not succeed: absence is not shown.
                        return {"success": False, "exit_code": 1, "output": "read failed"}
                    if maven_config is None:
                        return None
                    return {"success": True, "exit_code": 0, "content": maven_config}
                return super().read_file(path)

            def execute_command(inner, command, **_kwargs):
                if " diff --quiet HEAD -- " in f" {command}":
                    code = 0 if pom_unchanged else 1
                    return {"success": code == 0, "exit_code": code, "output": ""}
                if command.strip() == f"cat -- {ROOT}/pom.xml":
                    return {"success": True, "exit_code": 0, "output": pom}
                return super().execute_command(command)

        self.orchestrator = Tree(files={f"{ROOT}/pom.xml", f"{ROOT}/target/app.jar"})


def _zero_class_build(
    monkeypatch,
    *,
    pom=DBUTILS_POM,
    argv_args="",
    exit_code=0,
    later=(),
    change=None,
    assessments=None,
    **tree,
):
    """commons-dbutils control-000065..000083: the bare `mvn` succeeded and the
    class files were gone when the gate looked (the Java sources were not).

    The binding check is the real one: the contract and the receipt agree on
    the working directory, as the build tool freezes them.
    """
    import sag.agent.receipt_structure as receipt_structure

    validator = PhysicalValidator(
        docker_orchestrator=_CleanedTree(pom, **tree).orchestrator, project_path="/workspace"
    )
    validator._get_expected_artifacts = lambda *a, **k: [
        {"type": "classes", "min_count": 1, "path": "x", "artifact": "x"}
    ]
    validator._verify_expected_artifacts = lambda *a, **k: {
        "all_present": False,
        "found": [],
        "missing": ["classes"],
        "classes_expected": 4,
    }
    receipt, contract = default_goal_build(argv_args=argv_args, statuses=())
    receipt.update(
        exit_code=exit_code,
        outcome="completed" if exit_code == 0 else "failed",
        report_delta={"new": [], "changed": []},
    )
    receipt.pop("testcase_execution_totals")
    if change is not None:
        change(receipt)
    records = [(receipt, contract), *later]
    contracts = {c["contract_id"]: c for _, c in records}
    published = assessments_for(*records) if assessments is None else assessments(records)

    monkeypatch.setattr(
        validator, "_current_scoped_receipts", lambda _root: [r for r, _ in records]
    )
    monkeypatch.setattr(validator, "_read_live_evidence_assessments", lambda: published)
    monkeypatch.setattr(
        "sag.agent.invocation_contracts.read_frozen_contract",
        lambda _execute, contract_id: contracts.get(contract_id),
    )
    # The single-module POM-graph proof needs a container; it is the one
    # input stated here rather than computed.
    monkeypatch.setattr(receipt_structure, "single_maven_module_proven", lambda *_a: True)
    return validator


def _refused(result):
    assert result["success"] is False
    assert "No compiled .class files found" in result["reason"]
    assert result["evidence"].get("authority") != "self_cleaned_build_receipt"


def test_a_successful_bare_mvn_whose_default_goal_cleans_after_building_is_not_build_red(
    monkeypatch,
):
    validator = _zero_class_build(monkeypatch)
    receipt = validator._current_scoped_receipts(ROOT)[0]
    assert validator._test_execution_contract(receipt) is not None  # the real binding

    result = validator.validate_build_status("proj")

    assert result["success"] is True
    assert result["build_complete"] is True
    assert result["evidence_status"] == "success"
    assert result["conflicts"] == []
    assert result["evidence"]["authority"] == "self_cleaned_build_receipt"
    assert result["evidence"]["reactor_modules_succeeded"] == 1
    assert result["evidence"]["reactor_modules_total"] == 1
    assert "No compiled .class files found" not in result["reason"]
    assert "ran clean after the build" in result["reason"]
    # The judgment the build gate and the finalizer share.
    from sag.agent.module_coverage import physical_build_judgment

    assert physical_build_judgment(result) == "success"


def test_the_finalizer_seals_the_self_cleaned_build_as_its_receipt_states_it(monkeypatch):
    """The sealed build carries the receipt's 1 of 1 modules, not the scan's 0 of 1."""
    from sag.agent.verdict_finalizer import _fold_build_evidence

    build, conflicts = _fold_build_evidence(
        _ready_state(), _zero_class_build(monkeypatch), "proj"
    )

    assert build.judgment == "success"
    assert build.reactor_modules_succeeded == build.reactor_modules_total == 1
    assert "build_modules_incomplete" not in conflicts


def test_the_chain_a_and_chain_b_shapes_end_in_a_success_verdict(monkeypatch):
    """Every phase green: the build (self-cleaned or with classes) and the
    forced test run's close give the verdict word success."""
    from sag.agent.verdict_finalizer import (
        BuildEvidenceSnapshot,
        _fold_build_evidence,
        _snapshot_verdict,
    )

    gate = _test_gate(validator_with(monkeypatch, default_goal_build(), forced_test_run()))
    tests, test_conflicts = _sealed_test_stats(gate)

    chain_b_build, build_conflicts = _fold_build_evidence(
        _ready_state(), _zero_class_build(monkeypatch), "proj"
    )
    assert _snapshot_verdict(chain_b_build, tests, (*build_conflicts, *test_conflicts)) == (
        "success"
    )

    chain_a_build = BuildEvidenceSnapshot(
        observed=True, green=True, judgment="success", source="physical"
    )
    assert _snapshot_verdict(chain_a_build, tests, test_conflicts) == "success"


def test_a_trailing_clean_on_the_command_line_is_refused_by_its_own_contract(monkeypatch):
    """`mvn -B verify clean` is frozen as `verify`, which expects a report delta.

    Its own clean empties that delta, so the real assessor answers the
    `empty_delta_despite_success` falsifier and the receipt has no
    `expectation_met`. Only a default goal (a `run` contract) can take the
    self-cleaned path; the command-line case stays as today.
    """
    from test_receipt_assessor import CURRENT

    from sag.agent.evidence_assessments import assess_receipt
    from sag.tools.build.backends import parse_runner_command

    command = "mvn -B verify clean"
    _system, verb, _argv = parse_runner_command(command)
    assert verb == "verify"
    params = {"command": command, "source_command": command, "system": "maven",
              "working_directory": ROOT}
    contract = contract_for(
        verb,
        envelope_id="envelope-000009",
        params=params,
        intent_exact_params=params,
        intent_id="intent-verify-clean",
        intent_domain_id=f"build:{ROOT}",
        action_fingerprint=action_fingerprint(
            domain_id=f"build:{ROOT}", tool="build", params=params
        ),
        expected_argv="-B verify clean",
    )
    receipt = receipt_for(
        action=verb,
        receipt_id="inv-maven-1-0009",
        argv=f"{MVN} -B verify clean",
        contract_id=contract["contract_id"],
        contract_hash=contract["contract_hash"],
        lifecycle_state="finished",
        report_delta={"new": [], "changed": []},
        output_content_hash=hashlib.sha256(b"output-9").hexdigest(),
    )
    assessed = assess_receipt(contract, receipt, current_fingerprints=CURRENT)
    assert assessed.typed_code == "falsifier_empty_delta_despite_success"

    def published(records):
        bundle = [
            item for item in assessments_for(*records)
            if item["typed_code"] == "assessment_bundle_complete"
        ]
        return [{"receipt_id": receipt["receipt_id"], "typed_code": assessed.typed_code}, *bundle]

    validator = _zero_class_build(monkeypatch, pom=PLAIN_POM, later=((receipt, contract),),
                                  assessments=published)
    assert validator._test_execution_contract(receipt) is not None
    _refused(validator.validate_build_status("proj"))


def test_the_same_run_without_a_trailing_clean_is_refused_as_today(monkeypatch):
    result = _zero_class_build(monkeypatch, pom=PLAIN_POM).validate_build_status("proj")

    assert result["success"] is False
    assert result["evidence_status"] == "blocked"
    assert "No compiled .class files found" in result["reason"]
    assert "authority" not in result["evidence"]


@pytest.mark.parametrize(
    "goal",
    [
        "verify clean compile",
        "verify clean surefire:test",
        "verify clean org.apache.maven.plugins:maven-compiler-plugin:3.11.0:compile",
        "verify clean site",
        "clean",
        "javadoc:javadoc clean",
    ],
)
def test_a_clean_that_a_later_goal_undoes_or_no_build_before_it_stays_red(monkeypatch, goal):
    _refused(
        _zero_class_build(monkeypatch, pom=POM_TEMPLATE.format(goal=goal)).validate_build_status(
            "proj"
        )
    )


@pytest.mark.parametrize(
    "argv_args",
    ["-pl core", "--projects core", "-f tools/pom.xml", "--file=tools/pom.xml", "-Pdocs",
     "-fn", "--fail-never"],
)
def test_a_run_that_narrowed_moved_or_forced_the_reactor_stays_red(monkeypatch, argv_args):
    """A clean of a part of the project, of another POM, or of a run that kept
    going past a failure does not stand for a whole root build."""
    _refused(_zero_class_build(monkeypatch, argv_args=argv_args).validate_build_status("proj"))


def test_a_pom_edited_since_the_commit_leaves_the_goals_unknown(monkeypatch):
    _refused(_zero_class_build(monkeypatch, pom_unchanged=False).validate_build_status("proj"))


def test_a_maven_config_with_options_leaves_the_goals_unknown(monkeypatch):
    validator = _zero_class_build(monkeypatch, maven_config="-pl core\n")
    _refused(validator.validate_build_status("proj"))


def test_a_maven_config_that_could_not_be_read_leaves_the_goals_unknown(monkeypatch):
    """`git diff` does not see an untracked `.mvn/maven.config`, so only a read
    that shows the file absent may stand for "no options added"."""
    validator = _zero_class_build(monkeypatch, maven_config_read=False)
    _refused(validator.validate_build_status("proj"))


@pytest.mark.parametrize(
    "argv_args", ["-v", "-version", "--version", "-h", "-help", "--help", "-B --version"]
)
def test_a_maven_call_that_only_prints_information_stays_red(monkeypatch, argv_args):
    """`mvn -v` and `mvn --help` exit 0 and build nothing, so the root POM's
    default goal is not the goal list that run used."""
    validator = _zero_class_build(monkeypatch, argv_args=argv_args)
    receipt = validator._current_scoped_receipts(ROOT)[0]
    assert validator._maven_goals_ending_in_clean(receipt, ROOT) is None
    _refused(validator.validate_build_status("proj"))


def _without(code):
    return lambda records: [
        item for item in assessments_for(*records) if item["typed_code"] != code
    ]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param({"change": lambda r: r.update(compliance="equivalent")}, id="not-exact"),
        pytest.param({"assessments": _without("expectation_met")}, id="not-assessed-met"),
        pytest.param(
            {"assessments": _without("assessment_bundle_complete")}, id="bundle-incomplete"
        ),
        pytest.param({"assessments": lambda _records: None}, id="assessments-unreadable"),
        pytest.param({"change": lambda r: r.update(lifecycle_state="vanished")}, id="vanished"),
        pytest.param(
            {
                "change": lambda r: r.update(
                    module_outcomes=[
                        {"module": "core", "status": "SUCCESS"},
                        {"module": "docs", "status": "FAILURE"},
                    ]
                )
            },
            id="a-module-failed",
        ),
        pytest.param({"change": lambda r: r.update(argv=f"{MVN} -q")}, id="unbound-argv"),
    ],
)
def test_each_condition_on_the_receipt_is_required(monkeypatch, case):
    _refused(_zero_class_build(monkeypatch, **case).validate_build_status("proj"))


def test_a_failed_run_that_ended_in_clean_is_still_red(monkeypatch):
    _refused(_zero_class_build(monkeypatch, exit_code=1).validate_build_status("proj"))


def test_a_later_maven_run_takes_the_question_back(monkeypatch):
    later_receipt, later_contract = default_goal_build(2, argv_args="clean", statuses=())
    later_receipt.update(report_delta={"new": [], "changed": []})
    later_receipt.pop("testcase_execution_totals")
    later = ((later_receipt, later_contract),)
    _refused(_zero_class_build(monkeypatch, later=later).validate_build_status("proj"))


def _compiled_again(monkeypatch, later):
    """A single-module project whose default goal cleans after verify: the
    self-cleaned bare `mvn` built the project and removed its output; the
    harness's forced `test` then compiled the classes again and packaged
    nothing, so the file check finds classes and no jar."""
    validator = _zero_class_build(monkeypatch, later=later)
    validator.docker_orchestrator.files.add(f"{ROOT}/target/classes/org/example/App.class")
    validator._verify_expected_artifacts = lambda *a, **k: {
        "all_present": False,
        "found": ["classes"],
        "missing": ["proj-1.0.jar"],
        "classes_expected": 1,
    }
    return validator


def test_a_later_test_run_that_stops_before_packaging_keeps_the_builds_authority(monkeypatch):
    from sag.agent.verdict_finalizer import _fold_build_evidence

    validator = _compiled_again(monkeypatch, (forced_test_run(2),))

    result = validator.validate_build_status("proj")

    assert result["success"] is True and result["build_complete"] is True
    assert result["conflicts"] == []
    assert result["evidence"]["authority"] == "self_cleaned_build_receipt"
    assert result["evidence"]["reactor_modules_succeeded"] == 1
    assert "inv-maven-1-0002" in result["reason"]
    assert "packages nothing" in result["reason"]
    build, conflicts = _fold_build_evidence(_ready_state(), validator, "proj")
    assert build.reactor_modules_succeeded == build.reactor_modules_total == 1
    assert "build_modules_incomplete" not in conflicts


def test_a_later_run_that_packages_is_the_builds_authority_itself(monkeypatch):
    later_receipt, later_contract = default_goal_build(2, argv_args="verify", statuses=())
    later_receipt.update(report_delta={"new": [], "changed": []})
    later_receipt.pop("testcase_execution_totals")

    result = _compiled_again(monkeypatch, ((later_receipt, later_contract),)).validate_build_status(
        "proj"
    )

    assert result["evidence"]["authority"] == "terminal_reactor_receipt"
    assert "inv-maven-1-0002" in result["reason"]
    assert "packages nothing" not in result["reason"]


def _bare_build(sequence, argv_args=""):
    receipt, contract = default_goal_build(sequence, argv_args=argv_args, statuses=())
    receipt.update(report_delta={"new": [], "changed": []})
    receipt.pop("testcase_execution_totals")
    return receipt, contract


def _failed(record, *, exit_code=1):
    receipt, contract = record
    receipt.update(exit_code=exit_code, outcome="failed")
    return receipt, contract


def _file_checks_stand(result):
    assert result["evidence"].get("authority") != "self_cleaned_build_receipt"
    assert "packages nothing" not in result["reason"]


@pytest.mark.parametrize(
    "later",
    [
        pytest.param(lambda: _failed(forced_test_run(2)), id="forced-test-exit-1"),
        pytest.param(lambda: forced_test_run(2, finished=False), id="forced-test-killed"),
        pytest.param(lambda: _failed(_bare_build(2, "compile")), id="compile-failed"),
    ],
)
def test_a_later_pre_package_run_that_did_not_finish_green_leaves_the_file_checks(
    monkeypatch, later
):
    with_classes = _compiled_again(monkeypatch, (later(),)).validate_build_status("proj")
    _file_checks_stand(with_classes)
    assert "build_modules_incomplete" in with_classes["conflicts"]

    _refused(_zero_class_build(monkeypatch, later=(later(),)).validate_build_status("proj"))


def test_a_later_clean_then_test_takes_the_question_back_with_classes_present(monkeypatch):
    later = (_bare_build(2, "clean"), forced_test_run(3))

    _file_checks_stand(_compiled_again(monkeypatch, later).validate_build_status("proj"))


def test_the_recorded_shape_two_self_cleaned_builds_then_the_forced_test(monkeypatch):
    later = (_bare_build(2), forced_test_run(3))

    result = _compiled_again(monkeypatch, later).validate_build_status("proj")

    assert result["evidence"]["authority"] == "self_cleaned_build_receipt"
    assert result["conflicts"] == []
    assert "Root Maven receipt inv-maven-1-0002" in result["reason"]
    assert "inv-maven-1-0003 (test) packages nothing" in result["reason"]


@pytest.mark.parametrize("order", ["between", "after"])
def test_a_run_that_builds_nothing_keeps_the_self_cleaned_authority(monkeypatch, order):
    deps = _bare_build(2 if order == "between" else 3, "dependency:resolve")
    test = forced_test_run(3 if order == "between" else 2)
    later = (deps, test) if order == "between" else (test, deps)

    result = _compiled_again(monkeypatch, later).validate_build_status("proj")

    assert result["evidence"]["authority"] == "self_cleaned_build_receipt"
    assert result["conflicts"] == []
    assert "dependency:resolve" in result["reason"]
