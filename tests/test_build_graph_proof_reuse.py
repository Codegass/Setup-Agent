"""The module-graph proof is made once per checkout state.

A walk of a Maven reactor is one container command per probe and per file
read: about 500 on iotdb, and it ran before every model turn (33 walks, 996 s
of a 6,365 s run). A later question may reuse the last full proof only when ONE
container command shows that everything the walk read or probed is still as it
was. The controller's forced action never reuses.
"""

import base64
import json
import os
import shlex
import stat
import subprocess
import sys
import zlib
from types import SimpleNamespace

import pytest
from build_requirements_fakes import complete_build_requirements_v1
from test_forced_build_graph import _DEFAULT_PARENT, GraphOrchestrator, _pom
from test_test_attempt_policy import ManifestOrchestrator, _ready_state

from sag.agent import attempt_policy
from sag.agent.attempt_policy import TestAttemptRequirement as AttemptRequirement
from sag.agent.attempt_policy import TestCandidateResolution as CandidateResolution
from sag.agent import forced_build_graph
from sag.agent.phase_machine import PhaseMachine
from sag.agent.react_engine import ReActEngine
from sag.agent.react_types import ReActStep, StepType
from sag.agent.tool_orchestration import ToolExecution
from sag.tools.base import ToolResult

ROOT = "/workspace/reactor"


def _decode_reuse_check(command):
    tokens = shlex.split(command)
    assert tokens[:2] == ["python3", "-c"]
    spec = json.loads(zlib.decompress(base64.b64decode(tokens[3])))
    assert spec["version"] == 1
    return [tuple(item) for item in spec["observations"]]


class CountingGraphOrchestrator(GraphOrchestrator):
    """The graph fake, plus the one reuse-check command answered from its model."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.commands = []
        self.fail_reuse_check = False

    def reuse_checks(self):
        return [c for c in self.commands if c.startswith("python3 -c ")]

    def walk_commands(self):
        return [c for c in self.commands if not c.startswith("python3 -c ")]

    def _answer(self, kind, path):
        if kind == "realpath":
            resolved = self.realpaths.get(path, path)
            return resolved
        if kind == "file":
            return "file" if path in self.files else "absent"
        if kind == "directory":
            return "directory" if path in self.directories else "absent"
        if kind == "read":
            return forced_build_graph._text_digest(self.files[path]) if path in self.files else None
        raise AssertionError(kind)

    def execute_command(self, command, workdir=None, timeout=None, truncate_output=True):
        self.commands.append(command)
        if command.startswith("python3 -c "):
            if self.fail_reuse_check:
                return {"success": False, "exit_code": -1, "output": "", "dispatch_status": "dispatch_failed"}
            unchanged = all(
                self._answer(kind, path) == answer
                for kind, path, answer in _decode_reuse_check(command)
            )
            return {
                "success": True,
                "exit_code": 0,
                "output": "__SAG_GRAPH_UNCHANGED__" if unchanged else "__SAG_GRAPH_CHANGED__",
            }
        return super().execute_command(command, workdir=workdir, timeout=timeout)


def _reactor():
    # The children inherit the root the way a real reactor does (the default
    # `../pom.xml`), so one walk probes and reads the root pom more than once.
    return CountingGraphOrchestrator(
        {
            f"{ROOT}/pom.xml": _pom("core", "app"),
            f"{ROOT}/core/pom.xml": _pom(parent_relative=_DEFAULT_PARENT),
            f"{ROOT}/app/pom.xml": _pom(parent_relative=_DEFAULT_PARENT),
        }
    )


def _ask(proofs, orch, *, project=ROOT, candidate=ROOT, system="maven", fresh=False):
    return proofs.prove(
        orch,
        project_root=project,
        candidate_root=candidate,
        system=system,
        fresh=fresh,
    )


def test_two_questions_on_an_unchanged_tree_cost_one_walk_and_one_check():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()

    first = _ask(proofs, orch)
    walk_cost = len(orch.commands)
    second = _ask(proofs, orch)

    assert first.verified and second == first
    assert walk_cost > 1
    # One walk read the inherited root pom more than once; the record holds it
    # once, so the repeat does not cost the reuse.
    assert orch.commands.count(f"cat -- {ROOT}/pom.xml") > 1
    # The second question is ONE container command, not a second walk.
    assert len(orch.commands) == walk_cost + 1
    assert len(orch.reuse_checks()) == 1
    assert (proofs.walks, proofs.reuses) == (1, 1)


def test_a_changed_pom_that_was_read_makes_the_walk_run_again():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    orch.files[f"{ROOT}/core/pom.xml"] = _pom("../../outside", parent_relative=None)
    result = _ask(proofs, orch)

    assert proofs.walks == 2
    assert result.status == "unavailable"
    assert result.reason_code == "maven_module_outside_project"


def test_a_file_that_appears_where_absence_was_recorded_makes_the_walk_run_again():
    candidate = f"{ROOT}/app"
    orch = CountingGraphOrchestrator({f"{candidate}/pom.xml": _pom(parent_relative="../pom.xml")})
    proofs = forced_build_graph.BuildGraphProofs()
    assert _ask(proofs, orch, candidate=candidate).verified

    orch.files[f"{ROOT}/pom.xml"] = _pom()
    orch.directories.add(ROOT)
    _ask(proofs, orch, candidate=candidate)

    assert proofs.walks == 2
    assert proofs.reuses == 0


def test_a_new_maven_config_directory_makes_the_walk_run_again():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    orch.directories.add(f"{ROOT}/.mvn")
    _ask(proofs, orch)

    assert proofs.walks == 2


def test_a_changed_realpath_answer_makes_the_walk_run_again():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    orch.realpaths[f"{ROOT}/core"] = "/elsewhere/core"
    result = _ask(proofs, orch)

    assert proofs.walks == 2
    assert result.reason_code == "maven_module_outside_project"


@pytest.mark.parametrize(
    "question",
    [
        {"candidate": f"{ROOT}/core"},
        {"project": "/workspace"},
        {"system": "gradle"},
    ],
    ids=["other-coordinate", "other-working-directory", "other-backend"],
)
def test_a_different_question_is_never_answered_from_the_record(question):
    orch = _reactor()
    orch.files[f"{ROOT}/settings.gradle"] = ""
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)
    checks_before = len(orch.reuse_checks())

    _ask(proofs, orch, **question)

    assert proofs.walks == 2
    assert len(orch.reuse_checks()) == checks_before


def test_a_failing_reuse_check_command_makes_the_walk_run_again():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    orch.fail_reuse_check = True
    result = _ask(proofs, orch)

    assert result.verified
    assert proofs.walks == 2
    assert proofs.reuses == 0


def test_an_unavailable_result_is_never_reused():
    orch = _reactor()
    orch.files[f"{ROOT}/pom.xml"] = _pom("../outside")
    proofs = forced_build_graph.BuildGraphProofs()

    first = _ask(proofs, orch)
    second = _ask(proofs, orch)

    assert first.status == second.status == "unavailable"
    assert proofs.walks == 2
    assert orch.reuse_checks() == []


def test_the_forced_question_always_walks_in_full_even_with_a_record():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)
    walk_cost = len(orch.walk_commands())

    forced = _ask(proofs, orch, fresh=True)

    assert forced.verified
    assert proofs.walks == 2
    assert orch.reuse_checks() == []
    assert len(orch.walk_commands()) == 2 * walk_cost


def test_a_fresh_walk_replaces_the_record_the_next_question_reuses():
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)
    orch.files[f"{ROOT}/app/pom.xml"] = _pom("lib", parent_relative=None)
    orch.files[f"{ROOT}/app/lib/pom.xml"] = _pom(parent_relative=None)
    _ask(proofs, orch, fresh=True)

    _ask(proofs, orch)

    assert (proofs.walks, proofs.reuses) == (2, 1)


class ChangingDuringWalkOrchestrator(CountingGraphOrchestrator):
    """The root pom's text changes between two reads of one walk."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.root_reads = 0

    def execute_command(self, command, workdir=None, timeout=None, truncate_output=True):
        if command == f"cat -- {ROOT}/pom.xml":
            self.root_reads += 1
            if self.root_reads == 2:
                text = self.files[f"{ROOT}/pom.xml"] + "<!-- edited mid-walk -->"
                return {"success": True, "exit_code": 0, "output": text}
        return super().execute_command(
            command, workdir=workdir, timeout=timeout, truncate_output=truncate_output
        )


def test_a_walk_that_got_two_answers_for_one_probe_keeps_no_record():
    orch = ChangingDuringWalkOrchestrator(dict(_reactor().files))
    proofs = forced_build_graph.BuildGraphProofs()

    assert _ask(proofs, orch).verified
    assert orch.root_reads > 2
    _ask(proofs, orch)

    # Nothing was kept, so the second question could only walk again.
    assert (proofs.walks, proofs.reuse_checks, proofs.reuses) == (2, 0, 0)
    assert orch.reuse_checks() == []


def test_a_new_record_set_proves_again():
    """The record lives in one engine's memory: a new process starts empty."""
    orch = _reactor()
    _ask(forced_build_graph.BuildGraphProofs(), orch)

    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    assert proofs.walks == 1
    assert orch.reuse_checks() == []


def test_a_resolution_on_a_fake_that_cannot_check_never_reuses():
    orch = ManifestOrchestrator()
    orch.manifest = complete_build_requirements_v1(
        project_root=ROOT,
        build_system="maven",
        test_root=ROOT,
        test_system="maven",
        test_islands=[{"root": ROOT, "system": "maven"}],
    )
    orch.files = {
        f"{ROOT}/pom.xml": _pom("core"),
        f"{ROOT}/core/pom.xml": _pom(parent_relative=None),
    }
    proofs = forced_build_graph.BuildGraphProofs()

    first = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs)
    second = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs)
    forced = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs, fresh=True)

    assert first == second == forced
    assert first.status == "available"
    # The manifest fake answers no reuse check, so the second question walked
    # again: a check that cannot show "unchanged" is a walk, never a reuse.
    assert proofs.reuses == 0
    assert proofs.walks == 3


class CheckingManifestOrchestrator(ManifestOrchestrator):
    """The manifest fake, plus the reuse check answered from its own model."""

    def __init__(self):
        super().__init__()
        self.commands = []

    def reuse_checks(self):
        return [c for c in self.commands if c.startswith("python3 -c ")]

    def _answer(self, kind, path):
        if kind == "realpath":
            return self.realpaths.get(path, path)
        if kind == "file":
            return "file" if path in self.files else "absent"
        if kind == "directory":
            prefix = path.rstrip("/") + "/"
            return (
                "directory"
                if any(file_path.startswith(prefix) for file_path in self.files)
                else "absent"
            )
        if kind == "read":
            return forced_build_graph._text_digest(self.files[path]) if path in self.files else None
        raise AssertionError(kind)

    def execute_command(self, command, workdir=None, timeout=None):
        self.commands.append(command)
        if command.startswith("python3 -c "):
            unchanged = all(
                self._answer(kind, path) == answer
                for kind, path, answer in _decode_reuse_check(command)
            )
            return {
                "success": True,
                "exit_code": 0,
                "output": "__SAG_GRAPH_UNCHANGED__" if unchanged else "__SAG_GRAPH_CHANGED__",
            }
        return super().execute_command(command, workdir=workdir, timeout=timeout)


def _checking_manifest():
    orch = CheckingManifestOrchestrator()
    orch.manifest = complete_build_requirements_v1(
        project_root=ROOT,
        build_system="maven",
        test_root=ROOT,
        test_system="maven",
        test_islands=[{"root": ROOT, "system": "maven"}],
    )
    orch.files = {
        f"{ROOT}/pom.xml": _pom("core"),
        f"{ROOT}/core/pom.xml": _pom(parent_relative=_DEFAULT_PARENT),
    }
    return orch


def test_the_resolution_reuses_the_graph_proof_and_the_forced_one_walks_in_full():
    orch = _checking_manifest()
    proofs = forced_build_graph.BuildGraphProofs()

    first = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs)
    second = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs)
    assert first.status == "available" and second == first
    assert (proofs.walks, proofs.reuses) == (1, 1)
    assert len(orch.reuse_checks()) == 1

    forced = attempt_policy.resolve_survey_test_candidates(orch, proofs=proofs, fresh=True)

    assert forced == first
    # The fresh question is a full walk: no reuse check is even asked.
    assert (proofs.walks, proofs.reuses) == (2, 1)
    assert len(orch.reuse_checks()) == 1


def test_the_test_closure_question_hands_the_record_set_to_the_resolution():
    orch = _reactor()
    seen = []
    real = attempt_policy.resolve_survey_test_candidates

    def recording(orchestrator, **kwargs):
        seen.append(kwargs)
        return real(orchestrator, **kwargs)

    proofs = forced_build_graph.BuildGraphProofs()
    original = attempt_policy.resolve_survey_test_candidates
    attempt_policy.resolve_survey_test_candidates = recording
    try:
        attempt_policy.test_closure_survey(_ready_state(), orch, phase="test", proofs=proofs)
    finally:
        attempt_policy.resolve_survey_test_candidates = original

    assert seen == [{"proofs": proofs}]


# ---------------------------------------------------------------------------
# The reuse check itself, run for real on a local tree
# ---------------------------------------------------------------------------


class LocalShell:
    """Run the walk's own commands with bash on a host directory.

    macOS has no `realpath -e`; a small shim on PATH answers it the way GNU
    coreutils does for these probes (resolve, and fail when the path is absent).
    """

    def __init__(self, tmp_path):
        shim = tmp_path / "shim"
        shim.mkdir()
        realpath = shim / "realpath"
        realpath.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "args = [a for a in sys.argv[1:] if a not in ('-e', '--')]\n"
            "try:\n"
            "    print(os.path.realpath(args[0], strict=True))\n"
            "except OSError:\n"
            "    sys.exit(1)\n"
        )
        realpath.chmod(realpath.stat().st_mode | stat.S_IEXEC)
        python3 = shim / "python3"
        python3.symlink_to(sys.executable)
        self.env = {**os.environ, "PATH": f"{shim}:{os.environ.get('PATH', '')}"}
        self.commands = []

    def execute_command(self, command, workdir=None, timeout=None, truncate_output=True):
        self.commands.append(command)
        done = subprocess.run(
            ["bash", "-c", command], capture_output=True, env=self.env, timeout=60
        )
        stdout = done.stdout.decode("utf-8", "replace").strip()
        stderr = done.stderr.decode("utf-8", "replace").strip()
        return {
            "success": done.returncode == 0,
            "exit_code": done.returncode,
            "output": (stdout + "\n" + stderr).strip() if stderr else stdout,
        }


def _local_reactor(tmp_path):
    root = tmp_path / "reactor"
    (root / "core").mkdir(parents=True)
    (root / "app").mkdir()
    (root / "pom.xml").write_text(_pom("core", "app") + "\n")
    # The children inherit the root (the default `../pom.xml`), as in iotdb.
    (root / "core" / "pom.xml").write_text(_pom(parent_relative=_DEFAULT_PARENT) + "\n")
    (root / "app" / "pom.xml").write_text(_pom(parent_relative=_DEFAULT_PARENT) + "\n")
    return str(root.resolve())


def _local_ask(proofs, shell, root, **kwargs):
    return proofs.prove(shell, project_root=root, candidate_root=root, system="maven", **kwargs)


def test_the_real_reuse_check_reports_an_unchanged_tree_as_unchanged(tmp_path):
    shell = LocalShell(tmp_path)
    root = _local_reactor(tmp_path)
    proofs = forced_build_graph.BuildGraphProofs()

    assert _local_ask(proofs, shell, root).verified
    walk_cost = len(shell.commands)
    assert shell.commands.count(f"cat -- {root}/pom.xml") > 1
    assert _local_ask(proofs, shell, root).verified

    assert len(shell.commands) == walk_cost + 1
    assert (proofs.walks, proofs.reuses) == (1, 1)


@pytest.mark.parametrize("change", ["content", "whitespace-only", "new-mvn", "symlink", "removed"])
def test_the_real_reuse_check_sees_each_kind_of_change(tmp_path, change):
    shell = LocalShell(tmp_path)
    root = _local_reactor(tmp_path)
    proofs = forced_build_graph.BuildGraphProofs()
    assert _local_ask(proofs, shell, root).verified

    core = os.path.join(root, "core")
    if change == "content":
        with open(os.path.join(core, "pom.xml"), "w") as handle:
            handle.write(_pom("lib", parent_relative=None))
        os.mkdir(os.path.join(core, "lib"))
        with open(os.path.join(core, "lib", "pom.xml"), "w") as handle:
            handle.write(_pom(parent_relative=None))
    elif change == "whitespace-only":
        # The walk parses the text the transport presents, outer whitespace
        # removed: the same text is the same proof, so this one is reused.
        with open(os.path.join(core, "pom.xml"), "a") as handle:
            handle.write("\n\n")
    elif change == "new-mvn":
        os.mkdir(os.path.join(root, ".mvn"))
    elif change == "symlink":
        moved = os.path.join(root, "core-moved")
        os.rename(core, moved)
        os.symlink(moved, core)
    elif change == "removed":
        os.remove(os.path.join(root, "app", "pom.xml"))

    result = _local_ask(proofs, shell, root)

    if change == "whitespace-only":
        assert (proofs.walks, proofs.reuses) == (1, 1)
    else:
        assert proofs.walks == 2 and proofs.reuses == 0
    if change == "removed":
        assert result.status == "unavailable"


# ---------------------------------------------------------------------------
# The engine asks only where the answer is used
# ---------------------------------------------------------------------------


def _counted_survey(monkeypatch):
    calls = []
    real = attempt_policy.resolve_survey_test_candidates

    def counted(orchestrator, **kwargs):
        calls.append(kwargs)
        return real(orchestrator, **kwargs)

    monkeypatch.setattr(attempt_policy, "resolve_survey_test_candidates", counted)
    monkeypatch.setattr("sag.agent.react_engine.resolve_survey_test_candidates", counted)
    return calls


def _engine(phase, *, iteration=3, max_iterations=150):
    engine = ReActEngine.__new__(ReActEngine)
    engine.phase_machine = SimpleNamespace(
        current_phase=phase,
        current_attempt_id=f"{phase}-1",
        is_complete=False,
    )
    engine.run_evidence_state = _ready_state()
    engine.orchestrator = ManifestOrchestrator()
    engine.config = SimpleNamespace(max_iterations=max_iterations, phase_min_floors={})
    engine._run_max_iterations = max_iterations
    engine.current_iteration = iteration
    return engine


@pytest.mark.parametrize("phase", ["provision", "analyze", "build", "report"])
def test_a_phase_without_a_test_closure_question_never_reads_the_survey(monkeypatch, phase):
    calls = _counted_survey(monkeypatch)
    engine = _engine(phase)

    assert engine._missing_required_test_attempt() is None

    assert calls == []


def test_the_test_phase_before_its_entry_is_ready_never_reads_the_survey(monkeypatch):
    calls = _counted_survey(monkeypatch)
    engine = _engine("test")
    from sag.agent.evidence_state import RunEvidenceState

    engine.run_evidence_state = RunEvidenceState(run_id="test-attempt-policy")

    assert engine._missing_required_test_attempt() is None

    assert calls == []


@pytest.mark.parametrize("phase", ["provision", "analyze", "build", "test"])
def test_the_turn_floor_with_budget_to_spare_never_reads_the_survey(monkeypatch, phase):
    """The per-turn floor check used the answer only within two turns of the
    floor; it asked before every model turn anyway (one walk per turn)."""
    calls = _counted_survey(monkeypatch)
    engine = _engine(phase)

    assert engine._enforce_phase_floors() is False

    assert calls == []


def _requirement():
    return AttemptRequirement(
        root="/workspace/demo",
        system="gradle",
        required_action={
            "tool": "build",
            "params": {"action": "test", "working_directory": "/workspace/demo"},
        },
    )


def _resolution(requirement, status="available"):
    return CandidateResolution(
        status=status,
        candidates=(requirement,) if status == "available" else (),
        project_root="/workspace/demo",
        workspace_root="/workspace",
        primary=requirement if status == "available" else None,
    )


def _forcing_engine(monkeypatch, fresh_resolution):
    requirement = _requirement()
    engine = ReActEngine.__new__(ReActEngine)
    engine.phase_machine = PhaseMachine(start_phase="test")
    engine.steps = []
    engine.tools = {}
    engine.current_iteration = 7
    engine.config = SimpleNamespace(verbose=False)
    engine.orchestrator = object()
    engine._build_graph_proofs = forced_build_graph.BuildGraphProofs()
    # The close that decided to force read a REUSED proof.
    engine._last_test_candidate_resolution = _resolution(requirement)
    engine._get_timestamp = lambda: "2026-11-19T00:00:00Z"
    engine.control_event_sink = SimpleNamespace(sequence=0)
    engine.executed = []
    asked = []

    def resolve(orchestrator, **kwargs):
        asked.append(kwargs)
        return fresh_resolution(requirement)

    monkeypatch.setattr("sag.agent.react_engine.resolve_survey_test_candidates", resolve)

    def execute(call):
        engine.executed.append(call)
        result = ToolResult.completed_success(
            output="50 tests passed",
            metadata={"command": "./gradlew test", "runner_dispatched": True, "exit_code": 0},
        )
        return ToolExecution(
            call=call,
            result=result,
            status="success",
            raw_params=call.raw_params,
            validated_params=dict(call.raw_params),
            observation_text="50 tests passed",
            attempted_execution=True,
        )

    engine._emit_control_event = lambda kind, payload: None
    engine._execute_tool_call = execute
    engine._mark_forced_test_refusals = lambda execution, requirement: None
    engine._record_execution_bundle = lambda execution, call: (execution.result, "exec-1", [])
    engine._emit_control_tool_result = lambda **kwargs: None
    engine._apply_tool_execution_loop_effects = lambda execution: None
    def add_observation_step(observation):
        step = ReActStep(
            step_type=StepType.OBSERVATION,
            content=observation,
            timestamp="2026-11-19T00:00:00Z",
        )
        engine.steps.append(step)
        return step

    engine._add_observation_step = add_observation_step
    return engine, requirement, asked


def test_the_forced_action_proves_its_candidate_fresh_before_it_executes(monkeypatch):
    engine, requirement, asked = _forcing_engine(monkeypatch, _resolution)

    assert engine._force_required_test_attempt(requirement, trigger="floor") is True

    assert asked == [{"proofs": engine._build_graph_proofs, "fresh": True}]
    assert len(engine.executed) == 1


def test_a_forced_action_whose_fresh_proof_fails_is_not_executed(monkeypatch):
    engine, requirement, asked = _forcing_engine(
        monkeypatch, lambda requirement: _resolution(requirement, status="unsafe_coordinates")
    )

    assert engine._force_required_test_attempt(requirement, trigger="floor") is False

    assert asked == [{"proofs": engine._build_graph_proofs, "fresh": True}]
    assert engine.executed == []
    assert engine._last_test_candidate_resolution.status == "unsafe_coordinates"


# ---------------------------------------------------------------------------
# The engine and its phase tool share one record set
# ---------------------------------------------------------------------------


def _engine_through_init(monkeypatch, tmp_path, orch, state):
    from test_test_attempt_policy import AcceptingGate

    from sag.tools.phase_tool import PhaseTool

    class _Validator:
        def __init__(self, **kwargs):
            pass

    monkeypatch.setattr("sag.agent.react_engine.PhysicalValidator", _Validator)
    # An engine built here must not write into a session another test left
    # installed: the report of a later test reads its counts from there.
    monkeypatch.setattr("sag.config.logger._session_logger", None)
    tool = PhaseTool(
        machine=SimpleNamespace(current_phase="test", current_attempt_id="test-1", is_complete=False),
        validator=None,
        orchestrator=orch,
        project_name="reactor",
        gate_fn=AcceptingGate(),
        run_evidence_state=state,
    )
    context_manager = SimpleNamespace(
        contexts_dir=tmp_path,
        orchestrator=orch,
        physical_validator=None,
    )
    engine = ReActEngine(
        context_manager,
        [tool],
        run_evidence_state=state,
        llm_client=SimpleNamespace(),
        orchestrator=orch,
    )
    return engine, tool


def test_an_engine_gives_its_phase_tool_its_own_record_set(monkeypatch, tmp_path):
    engine, tool = _engine_through_init(monkeypatch, tmp_path, _checking_manifest(), _ready_state())

    assert isinstance(engine._build_graph_proofs, forced_build_graph.BuildGraphProofs)
    assert engine.tools["phase"] is tool
    assert tool.build_graph_proofs is engine._build_graph_proofs


def test_a_test_close_by_the_phase_tool_reuses_the_engines_proof(monkeypatch, tmp_path):
    orch = _checking_manifest()
    engine, tool = _engine_through_init(monkeypatch, tmp_path, orch, _ready_state())

    assert engine._resolve_test_candidates().status == "available"
    assert (engine._build_graph_proofs.walks, engine._build_graph_proofs.reuses) == (1, 0)

    result = tool.execute(action="done", outcome="failed")

    # No receipt yet, so the close is refused; the question it asked cost one
    # reuse check, not a second walk.
    assert result.error_code == "TEST_ATTEMPT_REQUIRED"
    assert (engine._build_graph_proofs.walks, engine._build_graph_proofs.reuses) == (1, 1)
    assert len(orch.reuse_checks()) == 1
