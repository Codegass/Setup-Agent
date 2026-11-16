"""The harness records the checkout's commit itself, before the model's first turn.

The run pin's `target_repo_sha` used to be filled only by a `project clone`
answer. In the development run of 2026-11-13 four of 32 attempts in an adopted
container checked the framework's checkout with `git rev-parse` instead; their
pin never named a commit, every Maven call was refused and the build gate
aborted the run. These tests pin the fix and its two backstops:

- a checkout already at `/workspace/<project>` when the run starts is pinned
  by the harness's own read of HEAD (only when it is the commit `--ref` names);
- the pin keeps the first commit it recorded in every configuration, and a
  clone answer for another directory never pins;
- while the pin still names no commit, the provision gate says so and names
  the clone call that records it, and the Maven tool refuses only when a fixed
  task is declared, saying what is missing.
"""

import shlex
from types import SimpleNamespace

import pytest
from container_evidence_fakes import RUN_PIN_PATH, add_published_mutable_json, complete_run_pin
from test_evidence_replay_idempotence import WORKSPACE, EvidenceOrch, GreenValidator

from sag.agent.acceptance_task import (
    TASK_REASON_CODES,
    TASK_RUN_PIN_TARGET_SHA_MISSING,
    TASK_RUN_PIN_UNAVAILABLE,
    task_maven_requirement,
)
from sag.agent.agent import SetupAgent
from sag.agent.attempt_policy import resolve_current_build_receipt_scope
from sag.agent.evidence_publications import RUN_PIN_LOGICAL_ARTIFACT_ID
from sag.agent.phase_gates import ValidatorState, check_phase_claim
from sag.agent.phase_machine import PhaseClaim, PhaseOutcome
from sag.result_card.glosses import REASON_GLOSS

ROOT = "/workspace/commons-cli"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER = "f" * 40
REPO_URL = "https://github.com/apache/commons-cli.git"


class CheckoutContainer:
    """Answers the harness's start read over the control channel only."""

    def __init__(self, *, checkout=True, head=COMMIT, refs=None, adopted=True):
        self.checkout = checkout
        self.head = head
        self.refs = dict(refs or {})
        self.adopted = adopted
        self.commands = []

    def execute_control_command(self, command, **kwargs):
        self.commands.append(command)
        if command == f"test -e {ROOT}/.git":
            return {"exit_code": 0 if self.checkout else 1, "output": ""}
        if command == f"git -C {ROOT} rev-parse HEAD":
            if not self.checkout:
                return {"exit_code": 128, "output": "fatal: not a git repository"}
            return {"exit_code": 0, "output": self.head + "\n"}
        if command.startswith(f"git -C {ROOT} rev-parse --verify --quiet "):
            ref = shlex.split(command)[-1].removesuffix("^{commit}")
            commit = self.refs.get(ref)
            return {"exit_code": 0 if commit else 1, "output": (commit or "") + "\n"}
        return {"exit_code": 0, "output": ""}

    def execute_command(self, command, **kwargs):
        raise AssertionError(f"the start read runs on the control channel: {command}")


def _agent(orchestrator, project_name="commons-cli"):
    agent = object.__new__(SetupAgent)
    agent.orchestrator = orchestrator
    agent.project_name = project_name
    agent._observed_target_repo_sha = None
    agent.logs = []
    agent.agent_logger = SimpleNamespace(
        info=agent.logs.append,
        warning=agent.logs.append,
        debug=lambda *a, **k: None,
    )
    agent.pins = []
    agent._write_run_pin = lambda target_repo_sha=None: agent.pins.append(target_repo_sha) or True
    return agent


@pytest.fixture
def boundaries(monkeypatch):
    import sag.agent.worktree_evidence as worktree_evidence

    seen = []
    monkeypatch.setattr(
        worktree_evidence, "record_worktree_boundary", lambda o, name: seen.append(name)
    )
    return seen


# --- the start read ----------------------------------------------------------


@pytest.mark.parametrize("adopted", [True, False])
def test_a_checkout_already_there_is_pinned_at_start_in_every_configuration(
    boundaries, adopted
):
    agent = _agent(CheckoutContainer(adopted=adopted))

    agent._record_checkout_commit_at_start("commons-cli", None)

    assert agent.pins == [COMMIT]
    assert agent._observed_target_repo_sha == COMMIT
    assert boundaries == ["task_start"]
    assert any(COMMIT in line and "recorded" in line for line in agent.logs), agent.logs


@pytest.mark.parametrize(
    "ref, refs",
    [
        (COMMIT, {}),  # a full commit id compares directly
        (COMMIT.upper(), {}),
        ("rel/commons-cli-1.9.0", {"rel/commons-cli-1.9.0": COMMIT}),
    ],
)
def test_a_ref_that_names_head_is_pinned_at_start(boundaries, ref, refs):
    container = CheckoutContainer(refs=refs)
    agent = _agent(container)

    agent._record_checkout_commit_at_start("commons-cli", ref)

    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]
    verifies = [c for c in container.commands if "--verify" in c]
    assert bool(verifies) == bool(refs), container.commands
    # The host log says which of the two happened.
    assert any(
        COMMIT in line and ref in line and "recorded" in line and "not" not in line
        for line in agent.logs
    ), agent.logs


@pytest.mark.parametrize(
    "ref, refs",
    [
        (OTHER, {}),
        ("rel/commons-cli-1.9.0", {"rel/commons-cli-1.9.0": OTHER}),
        ("no-such-tag", {}),
    ],
)
def test_a_ref_that_names_another_commit_pins_nothing_at_start(boundaries, ref, refs):
    agent = _agent(CheckoutContainer(refs=refs))

    agent._record_checkout_commit_at_start("commons-cli", ref)

    assert agent.pins == []
    assert agent._observed_target_repo_sha is None
    assert boundaries == []
    # The host log says which of the two happened.
    assert any(COMMIT in line and ref in line and "not" in line for line in agent.logs), agent.logs


def test_no_checkout_at_start_pins_nothing_and_says_nothing(boundaries):
    container = CheckoutContainer(checkout=False)
    agent = _agent(container)

    agent._record_checkout_commit_at_start("commons-cli", COMMIT)

    assert agent.pins == []
    assert boundaries == []
    assert agent.logs == []
    assert container.commands == [f"test -e {ROOT}/.git"]


def test_an_unreadable_head_at_start_pins_nothing(boundaries):
    agent = _agent(CheckoutContainer(head="BUILD SUCCESS"))

    agent._record_checkout_commit_at_start("commons-cli", None)

    assert agent.pins == []
    assert boundaries == []


def test_a_start_read_that_cannot_run_is_not_an_error(boundaries):
    class Broken(CheckoutContainer):
        def execute_control_command(self, command, **kwargs):
            raise RuntimeError("exec failed")

    agent = _agent(Broken())

    agent._record_checkout_commit_at_start("commons-cli", None)

    assert agent.pins == []


# --- first write wins, and only for the project's own checkout ---------------


@pytest.mark.parametrize("adopted", [True, False])
def test_the_pin_keeps_its_first_commit_in_every_configuration(boundaries, adopted):
    agent = _agent(CheckoutContainer(adopted=adopted))

    agent._record_checkout_commit_at_start("commons-cli", None)
    agent._record_target_repo_sha(OTHER, checkout_path=ROOT)

    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]
    assert any(OTHER in line for line in agent.logs), agent.logs


@pytest.mark.parametrize(
    "run_ref, refs",
    [
        (COMMIT, {}),
        ("rel/commons-cli-1.9.0", {"rel/commons-cli-1.9.0": COMMIT}),
    ],
)
def test_with_a_run_ref_a_later_clone_at_another_commit_is_logged_as_a_disagreement(
    boundaries, run_ref, refs
):
    """Every benchmark run passes `--ref`: a later clone answer at another
    commit still says which commit the pin keeps, as it does with no ref."""
    container = CheckoutContainer(refs=refs)
    container.checkout_ref = run_ref
    agent = _agent(container)

    agent._record_checkout_commit_at_start("commons-cli", run_ref)
    agent._record_target_repo_sha(OTHER, checkout_path=ROOT)

    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]
    assert any(
        f"Run pin keeps target commit {COMMIT}" in line and OTHER in line for line in agent.logs
    ), agent.logs


@pytest.mark.parametrize("adopted", [True, False])
def test_a_clone_answer_for_another_directory_does_not_pin(boundaries, adopted):
    agent = _agent(SimpleNamespace(adopted=adopted))

    agent._record_target_repo_sha(OTHER, checkout_path="/workspace/elsewhere")
    agent._record_target_repo_sha(OTHER, checkout_path="")
    assert agent.pins == []
    assert boundaries == []

    agent._record_target_repo_sha(COMMIT, checkout_path="/workspace/commons-cli/")
    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]


def test_the_engine_passes_the_clone_answers_checkout_path(tmp_path):
    from sag.agent.control_events import ControlEventSink
    from sag.agent.invocation_contracts import clear_action_context
    from sag.agent.react_engine import ReActEngine
    from sag.tools.base import ToolResult

    clear_action_context()
    engine = object.__new__(ReActEngine)
    engine.control_event_sink = ControlEventSink(
        tmp_path / "control_events.jsonl",
        clock=lambda: "2026-11-16T12:00:00Z",
        id_factory=lambda sequence: f"live-{sequence}",
    )
    engine.phase_machine = None
    engine.steps = []
    engine._active_native_tool_call_id = "call_clone_1"
    calls = []
    engine._target_repo_sha_callback = lambda sha, **kwargs: calls.append((sha, kwargs))
    params = {"action": "clone", "repo_url": REPO_URL, "target_directory": "elsewhere"}
    envelope_id = engine._emit_control_action_envelope("project", params)

    engine._emit_control_tool_result(
        envelope_id=envelope_id,
        execution_id="execution-clone-1",
        tool="project",
        params=params,
        result=ToolResult.completed_success(
            output="cloned",
            metadata={"clone_path": "/workspace/elsewhere", "resolved_commit": OTHER},
        ),
    )

    assert calls == [(OTHER, {"checkout_path": "/workspace/elsewhere"})]
    clear_action_context()


# --- a setup run in which the model never calls clone ------------------------


class AdoptedEvidenceOrch(EvidenceOrch):
    """An adopted container whose checkout is at the commit the run was given."""

    adopted = True
    head = "a" * 40

    def execute_command(self, command, workdir=None, timeout=None, truncate_output=None):
        if command == f"test -e {WORKSPACE}/.git":
            self.commands.append(command)
            return {"success": True, "exit_code": 0, "output": ""}
        if command == f"test -d {WORKSPACE} && echo exists || echo missing":
            self.commands.append(command)
            return {"success": True, "exit_code": 0, "output": "exists"}
        if command == f"git -C {WORKSPACE} rev-parse HEAD":
            self.commands.append(command)
            return {"success": True, "exit_code": 0, "output": self.head + "\n"}
        return super().execute_command(
            command, workdir=workdir, timeout=timeout, truncate_output=truncate_output
        )

    def execute_control_command(self, command, **kwargs):
        return self.execute_command(command)


def _publish_pin(orch, target_sha, **overrides):
    add_published_mutable_json(
        orch,
        orch.evidence,
        path=RUN_PIN_PATH,
        record_kind="run_pin",
        record_id=RUN_PIN_LOGICAL_ARTIFACT_ID,
        logical_artifact_id=RUN_PIN_LOGICAL_ARTIFACT_ID,
        payload=complete_run_pin("run-current", target_sha, **overrides),
    )


def _null_pin_orch(tmp_path, **overrides):
    orch = AdoptedEvidenceOrch(tmp_path, run_pin=False)
    _publish_pin(orch, None, **overrides)
    orch.acceptance_task_root = WORKSPACE
    orch.acceptance_task_repository = "https://github.com/apache/bigtop.git"
    orch.checkout_ref = "a" * 40
    return orch


def _validator():
    validator = GreenValidator()
    validator.receipt_run_id = "run-current"
    validator.project_path = "/workspace"
    return validator


def _gate(phase, orch, claimed=PhaseOutcome.SUCCESS):
    return check_phase_claim(
        phase,
        PhaseClaim(phase=phase, claimed_outcome=claimed),
        validator=_validator(),
        orchestrator=orch,
        project_name="bigtop",
    )


def _build_conflicts(gate):
    return tuple(gate.validated_facts.get("build.evidence_conflicts") or ())


CONTRACT = {"run_id": "run-current", "expected_cwd": WORKSPACE, "expected_argv": "verify"}


def test_an_adopted_setup_run_that_never_clones_is_pinned_and_neither_refused_nor_aborted(
    tmp_path, boundaries
):
    orch = _null_pin_orch(tmp_path, sanitized_config={"adopt_existing_container": True})
    scope = lambda: resolve_current_build_receipt_scope(
        orch, run_id="run-current", workspace_root="/workspace", project_root=WORKSPACE
    )
    assert scope().status == "target_sha_missing"
    # What run2's four attempts hit at the build gate.
    before = _gate("build", orch, PhaseOutcome.PARTIAL)
    assert "receipt_binding_target_sha_missing" in _build_conflicts(before)

    agent = _agent(orch, project_name="bigtop")
    agent._write_run_pin = lambda target_repo_sha=None: _publish_pin(
        orch, target_repo_sha, sanitized_config={"adopt_existing_container": True}
    )
    agent._record_checkout_commit_at_start("bigtop", "a" * 40)

    assert scope().status == "available" and scope().target_sha == "a" * 40
    assert boundaries == ["task_start"]
    # A Maven dispatch is not refused, and the build gate does not abort.
    assert task_maven_requirement(orch, CONTRACT) is None
    after = _gate("build", orch, PhaseOutcome.PARTIAL)
    assert "receipt_binding_target_sha_missing" not in _build_conflicts(after)
    assert after.code != "build_evidence_ledger_unavailable"
    assert _gate("provision", orch).accepted is True


# --- backstop 1: the provision gate -------------------------------------------


def test_the_provision_gate_does_not_close_while_the_pin_names_no_commit(tmp_path):
    orch = _null_pin_orch(tmp_path)

    gate = _gate("provision", orch)

    assert gate.accepted is False
    assert gate.validator_state is ValidatorState.RED
    assert gate.code == "target_sha_missing"
    assert gate.control_disposition.value == "repair_required"
    text = " ".join((gate.reason, *gate.suggestions))
    assert "names no commit" in text
    assert (
        "project(action='clone', repo_url='https://github.com/apache/bigtop.git', "
        f"ref='{'a' * 40}')"
    ) in text


def test_the_provision_gate_closes_once_the_pin_names_a_commit(tmp_path):
    orch = _null_pin_orch(tmp_path)
    _publish_pin(orch, "a" * 40)

    gate = _gate("provision", orch)

    assert gate.accepted is True
    assert gate.code == "workspace_present"


def test_other_unavailable_pins_keep_todays_provision_handling(tmp_path):
    orch = AdoptedEvidenceOrch(tmp_path, run_pin=False)  # no pin at all: unreadable

    gate = _gate("provision", orch)

    assert resolve_current_build_receipt_scope(
        orch, run_id="run-current", workspace_root="/workspace", project_root=WORKSPACE
    ).status == "run_pin_unreadable"
    assert gate.accepted is True
    assert gate.code == "workspace_present"


# --- backstop 2: the Maven tool ------------------------------------------------


def test_maven_is_not_refused_without_a_task_whatever_the_commit_state(tmp_path):
    orch = _null_pin_orch(tmp_path)

    assert task_maven_requirement(orch, CONTRACT) is None


def _task_definition():
    from sag.agent.acceptance_task import AcceptanceTask

    task = AcceptanceTask.model_validate(
        {
            "repo": "apache/bigtop",
            "sha": "a" * 40,
            "steps": [{"id": "step-0", "runner": "maven", "argv": ["mvn", "verify"]}],
        }
    )
    return {"acceptance_task": {"sha256": task.sha256, "definition": task.model_dump(mode="json")}}


def test_maven_is_refused_with_a_task_and_no_commit_and_says_what_is_missing(tmp_path):
    from sag.tools.internal.maven_tool import acceptance_task_refusal

    orch = _null_pin_orch(tmp_path, sanitized_config=_task_definition())
    scope = resolve_current_build_receipt_scope(
        orch, run_id="run-current", workspace_root="/workspace", project_root=WORKSPACE
    )
    assert scope.status == "target_sha_missing" and scope.acceptance_task_declared

    with pytest.raises(ValueError) as refused:
        task_maven_requirement(orch, CONTRACT)
    assert str(refused.value) == TASK_RUN_PIN_TARGET_SHA_MISSING

    result = acceptance_task_refusal(orch, str(refused.value))
    assert result.error_code == "ACCEPTANCE_TASK_UNAVAILABLE"
    assert result.metadata["runner_dispatched"] is False
    assert "names no commit" in result.error
    assert TASK_RUN_PIN_TARGET_SHA_MISSING in result.error
    assert result.suggestions == [
        "project(action='clone', repo_url='https://github.com/apache/bigtop.git', "
        f"ref='{'a' * 40}') records the checkout's commit in this run's record"
    ]


def test_an_unreadable_pin_still_refuses_maven_as_before(tmp_path):
    from sag.tools.internal.maven_tool import acceptance_task_refusal

    orch = AdoptedEvidenceOrch(tmp_path, run_pin=False)
    orch.acceptance_task_root = WORKSPACE

    with pytest.raises(ValueError, match=TASK_RUN_PIN_UNAVAILABLE):
        task_maven_requirement(orch, CONTRACT)
    result = acceptance_task_refusal(orch, TASK_RUN_PIN_UNAVAILABLE)
    assert result.error == TASK_RUN_PIN_UNAVAILABLE
    assert not result.suggestions


def test_a_pin_without_a_commit_has_its_own_true_gloss():
    assert TASK_RUN_PIN_TARGET_SHA_MISSING in TASK_REASON_CODES
    assert REASON_GLOSS[TASK_RUN_PIN_TARGET_SHA_MISSING] == (
        "the record that fixes this run's inputs names no commit for the checkout"
    )
    assert "could not be read" not in REASON_GLOSS[TASK_RUN_PIN_TARGET_SHA_MISSING]


# --- after review: what the model reads, and what the named call does ---------

CLONE_CALL = (
    "project(action='clone', repo_url='https://github.com/apache/bigtop.git', "
    f"ref='{'a' * 40}')"
)


@pytest.fixture
def output_storage(tmp_path):
    from sag.agent.output_storage import OutputStorageManager
    from sag.tools.base import bind_tool_result_output_storage

    with bind_tool_result_output_storage(
        OutputStorageManager(tmp_path / "output"), task_id="pin", tool_name="test"
    ):
        yield


def test_the_model_reads_what_records_the_commit_in_the_provision_refusal(
    tmp_path, output_storage
):
    """The judge's suggestions are dropped for a model-owned repair, so the
    fact of what records the commit must be in the reason the model reads."""
    from sag.agent.phase_machine import PhaseMachine
    from sag.agent.tool_orchestration import format_tool_result
    from sag.tools.phase_tool import PhaseTool

    orch = _null_pin_orch(tmp_path)
    tool = PhaseTool(
        machine=PhaseMachine(),
        validator=_validator(),
        orchestrator=orch,
        project_name="bigtop",
        gate_fn=check_phase_claim,
    )

    result = tool.execute(
        action="done", outcome="success", key_results="checkout verified", evidence=[WORKSPACE]
    )
    seen = format_tool_result("phase", result)

    assert result.error_code == "target_sha_missing"
    assert "names no commit" in seen
    assert CLONE_CALL in seen


def test_the_model_reads_what_records_the_commit_in_the_maven_refusal(tmp_path, monkeypatch):
    import sag.tools.internal.maven_tool as maven_module
    from sag.agent.tool_orchestration import format_tool_result

    orch = _null_pin_orch(tmp_path, sanitized_config=_task_definition())
    monkeypatch.setattr(maven_module, "current_contract", lambda: CONTRACT)
    tool = maven_module.MavenTool(orch)
    monkeypatch.setattr(tool, "_choose_maven_runner", lambda *a, **k: (False, {}, "", None))

    result = tool.execute(command="verify", working_directory=WORKSPACE, _env_preflight=False)
    seen = format_tool_result("build", result)

    assert result.error_code == "ACCEPTANCE_TASK_UNAVAILABLE"
    assert result.metadata["runner_dispatched"] is False
    assert "names no commit" in seen
    assert TASK_RUN_PIN_TARGET_SHA_MISSING in seen
    assert CLONE_CALL in seen


def test_the_maven_tool_goes_on_past_the_task_check_without_a_task(tmp_path, monkeypatch):
    import sag.tools.internal.maven_tool as maven_module

    orch = _null_pin_orch(tmp_path)
    monkeypatch.setattr(maven_module, "current_contract", lambda: CONTRACT)
    tool = maven_module.MavenTool(orch)
    monkeypatch.setattr(tool, "_choose_maven_runner", lambda *a, **k: (False, {}, "", None))

    class Dispatching(Exception):
        pass

    def resolve(**kwargs):
        raise Dispatching

    monkeypatch.setattr(tool, "_resolve_maven_executable", resolve)
    with pytest.raises(Dispatching):
        tool.execute(command="verify", working_directory=WORKSPACE, _env_preflight=False)


@pytest.mark.parametrize("signal", ["done", "blocked"])
def test_a_provision_closed_without_a_commit_does_not_go_on_to_analyze(tmp_path, signal):
    """A failed or blocked close is the honest answer the model has; the run
    then closes on its evidence instead of building an unpinned checkout."""
    from sag.agent.evidence_state import RunEvidenceState
    from sag.agent.phase_machine import PhaseMachine
    from sag.agent.phase_transitions import PhaseTransitionPolicy, RepairBudgets

    orch = _null_pin_orch(tmp_path)
    claim = PhaseClaim(
        phase="provision",
        signal=signal,
        claimed_outcome=PhaseOutcome.FAILED,
        key_results="the checkout has no recorded commit",
        evidence_refs=(WORKSPACE,),
    )
    gate = check_phase_claim(
        "provision", claim, validator=_validator(), orchestrator=orch, project_name="bigtop"
    )
    assert gate.accepted is True
    assert gate.code == "target_sha_missing"
    machine = PhaseMachine()
    state = RunEvidenceState(run_id="run-current")
    for key, value in gate.validated_facts.items():
        state.set_fact(
            key,
            value,
            evidence_ref=gate.evidence_refs[0],
            source_phase="provision",
            source_attempt_id=machine.current_attempt_id,
        )
    record = machine.close_attempt(gate)

    decision = PhaseTransitionPolicy().decide(
        record, state=state, budgets=RepairBudgets.available()
    )

    assert decision.route.kind == "evidence_close"
    assert decision.route.target != "analyze"


class DefaultCheckoutOrch(AdoptedEvidenceOrch):
    """A fresh container where the model cloned with bash: the directory is
    there, nothing pinned it, and `project clone` finds it already present."""

    adopted = False

    def execute_command(self, command, workdir=None, timeout=None, truncate_output=None):
        if command.startswith("git clone "):
            self.commands.append(command)
            return {
                "success": False,
                "exit_code": 128,
                "output": "fatal: destination path 'bigtop' already exists and is not an empty directory.",
            }
        if command == f"test -d '{WORKSPACE}/.git' && echo 'HAS_GIT' || echo 'NO_GIT'":
            return {"success": True, "exit_code": 0, "output": "HAS_GIT"}
        if "git status" in command:
            return {"success": True, "exit_code": 0, "output": "HEAD detached\nVALID_REPO"}
        return super().execute_command(
            command, workdir=workdir, timeout=timeout, truncate_output=truncate_output
        )


def _engine(tmp_path, callback):
    from sag.agent.control_events import ControlEventSink
    from sag.agent.react_engine import ReActEngine

    engine = object.__new__(ReActEngine)
    engine.control_event_sink = ControlEventSink(
        tmp_path / "control_events.jsonl",
        clock=lambda: "2026-11-16T12:00:00Z",
        id_factory=lambda sequence: f"live-{sequence}",
    )
    engine.phase_machine = None
    engine.steps = []
    engine._active_native_tool_call_id = "call_clone_1"
    engine._target_repo_sha_callback = callback
    return engine


def _answer_through_the_engine(engine, params, result):
    from sag.agent.invocation_contracts import clear_action_context

    clear_action_context()
    envelope_id = engine._emit_control_action_envelope("project", params)
    engine._emit_control_tool_result(
        envelope_id=envelope_id,
        execution_id="execution-clone-1",
        tool="project",
        params=params,
        result=result,
    )
    clear_action_context()


def _publishing_agent(orch, project_name="bigtop"):
    agent = _agent(orch, project_name=project_name)

    def write(target_repo_sha=None):
        _publish_pin(orch, target_repo_sha)
        agent.pins.append(target_repo_sha)
        return True

    agent._write_run_pin = write
    return agent


def test_in_a_default_container_the_named_clone_call_records_the_commit(
    tmp_path, boundaries, output_storage
):
    from sag.tools.internal.project_setup_tool import ProjectSetupTool

    orch = DefaultCheckoutOrch(tmp_path, run_pin=False)
    _publish_pin(orch, None)
    orch.acceptance_task_root = WORKSPACE
    orch.acceptance_task_repository = "https://github.com/apache/bigtop.git"
    orch.checkout_ref = "a" * 40
    assert _gate("provision", orch).code == "target_sha_missing"
    agent = _publishing_agent(orch)
    engine = _engine(tmp_path, agent._record_target_repo_sha)
    params = {
        "action": "clone",
        "repository_url": "https://github.com/apache/bigtop.git",
        "ref": "a" * 40,
    }

    result = ProjectSetupTool(orch).execute(**params)
    _answer_through_the_engine(engine, params, result)

    assert result.succeeded, result.error
    assert result.metadata["resolved_commit"] == "a" * 40
    assert agent.pins == ["a" * 40]
    assert boundaries == ["task_start"]
    gate = _gate("provision", orch)
    assert gate.accepted is True and gate.code == "workspace_present"


class FreshCloneContainer:
    """A container with no checkout: `git clone` succeeds and HEAD is read after."""

    adopted = False

    def __init__(self, head=COMMIT, refs=None, checkout_ref=None):
        self.head = head
        self.refs = dict(refs or {})
        self.checkout_ref = checkout_ref
        self.commands = []

    def execute_command(self, command, workdir=None, **kwargs):
        self.commands.append(command)
        if command == "which git":
            return {"success": True, "exit_code": 0, "output": "/usr/bin/git\n"}
        if command == f"git -C {ROOT} rev-parse HEAD":
            return {"success": True, "exit_code": 0, "output": self.head + "\n"}
        if command.startswith(f"git -C {ROOT} rev-parse --verify --quiet "):
            ref = shlex.split(command)[-1].removesuffix("^{commit}")
            commit = self.refs.get(ref)
            return {"success": bool(commit), "exit_code": 0 if commit else 1, "output": (commit or "") + "\n"}
        return {"success": True, "exit_code": 0, "output": ""}

    def execute_control_command(self, command, workdir=None, **kwargs):
        return self.execute_command(command, workdir=workdir, **kwargs)


@pytest.mark.parametrize("ref", [None, COMMIT])
def test_a_real_fresh_clone_answer_pins_through_the_engine(
    tmp_path, boundaries, output_storage, ref
):
    from sag.tools.internal.project_setup_tool import ProjectSetupTool

    container = FreshCloneContainer(checkout_ref=ref)
    agent = _agent(container)
    engine = _engine(tmp_path, agent._record_target_repo_sha)
    params = {"action": "clone", "repository_url": REPO_URL, **({"ref": ref} if ref else {})}

    result = ProjectSetupTool(container).execute(**params)
    _answer_through_the_engine(engine, params, result)

    assert result.succeeded, result.error
    assert result.metadata["clone_path"] == ROOT
    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]


def test_a_clone_answer_that_is_not_at_the_runs_ref_pins_nothing(boundaries):
    container = CheckoutContainer()
    container.checkout_ref = OTHER
    agent = _agent(container)

    agent._record_target_repo_sha(COMMIT, checkout_path=ROOT)

    assert agent.pins == []
    assert agent._observed_target_repo_sha is None
    assert boundaries == []
    assert any(COMMIT in line and OTHER in line for line in agent.logs), agent.logs


def test_a_wrong_first_clone_does_not_hold_the_pin_against_the_runs_ref(boundaries):
    """Default configuration, `--ref v1`: the model's first clone left the
    default branch's tip; it clones again at the ref and that commit pins."""
    container = CheckoutContainer(adopted=False, refs={"v1": COMMIT})
    container.checkout_ref = "v1"
    agent = _agent(container)

    agent._record_target_repo_sha(OTHER, checkout_path=ROOT)
    assert agent.pins == []
    agent._record_target_repo_sha(COMMIT, checkout_path=ROOT)

    assert agent.pins == [COMMIT]
    assert boundaries == ["task_start"]


def test_a_failed_first_pin_write_is_tried_again_by_the_same_commit(boundaries):
    agent = _agent(CheckoutContainer())
    outcomes = iter([False, True])
    agent._write_run_pin = lambda target_repo_sha=None: (
        agent.pins.append(target_repo_sha) or next(outcomes)
    )

    agent._record_checkout_commit_at_start("commons-cli", None)
    agent._record_target_repo_sha(COMMIT, checkout_path=ROOT)
    agent._record_target_repo_sha(COMMIT, checkout_path=ROOT)

    assert agent.pins == [COMMIT, COMMIT]  # one failed write, one retry, then none
    assert boundaries == ["task_start"]


def test_a_sha256_head_at_start_pins_nothing(boundaries):
    agent = _agent(CheckoutContainer(head="b" * 64))

    agent._record_checkout_commit_at_start("commons-cli", None)

    assert agent.pins == []
    assert agent._observed_target_repo_sha is None
    assert boundaries == []


def test_a_ref_lookup_that_cannot_run_at_start_is_not_an_error(boundaries):
    class VerifyBreaks(CheckoutContainer):
        def execute_control_command(self, command, **kwargs):
            if "--verify" in command:
                raise RuntimeError("container is not running")
            return super().execute_control_command(command, **kwargs)

    agent = _agent(VerifyBreaks())

    agent._record_checkout_commit_at_start("commons-cli", "rel/commons-cli-1.9.0")

    assert agent.pins == []
    assert boundaries == []
