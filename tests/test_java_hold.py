"""The JDK SAG chose is the JDK the build runs on, until a build on it has failed.

The pre-flight holds the survey's choice: the required major is the choice
and the active JDK matches only when it is that major. A pinned task's JDK
comes first, a floor the build tool printed next, the hold last. The hold ends
after a build on the chosen major has not succeeded, or after installing it
failed; then an active JDK inside the declared range is kept again. The state
lives in the container: every command run in it (setup, continue, run) shares
it, and a fresh container starts held.
"""

from __future__ import annotations

import contextvars
import json
from types import SimpleNamespace

import pytest
from test_java_provision_activation_domain import FakeJdkContainer

from sag.agent.invocation_receipts import set_active_receipt_run_id
from sag.tools.internal.build_preflight import JdkPreflight
from sag.tools.internal.java_hold import (
    JAVA_HOLD_PATH,
    read_hold_state,
    record_build_without_success,
    record_failed_install,
)

MANIFEST = {"ci_java_version_files": [".github/workflows/maven.yml"]}


def _requirements(**overrides):
    # Declared: release 8, so 8 or newer. The CI builds and tests on 11 and 17:
    # the survey's choice is 17.
    requirements = {
        "runtime": [],
        "compiler_release": "8",
        "compiler_source": "pom.xml:maven.compiler.release",
        "compiler_toolchain": False,
        "unresolved": [],
        "ci_java_majors": ["11", "17"],
        "java_version_file_major": None,
    }
    requirements.update(overrides)
    return requirements


def _installs(orch):
    return [command for command in orch.commands if command.startswith("apt-get install")]


def test_an_active_jdk_inside_the_range_is_replaced_by_the_choice_and_the_line_says_so():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        None, source="maven-compiler", requirements=_requirements(), manifest=MANIFEST
    )
    assert outcome.provisioned is True
    assert orch.resolved_major() == "17"
    assert outcome.held_major == "17"
    assert outcome.narration == (
        "[pre-flight] This build runs on Java 17: the project's CI builds and tests on it "
        "(.github/workflows/maven.yml). Java 11 was active; Java 17 is now active. After a "
        "build on Java 17 has failed, a JDK you provision inside the declared range (8 or newer) "
        "is kept."
    )
    # No build-file source is claimed for a CI choice.
    assert "Required:" not in outcome.narration


def test_the_chosen_jdk_already_active_is_a_match_with_no_line():
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.matched is True
    assert outcome.narration == ""
    assert _installs(orch) == []


def test_unresolved_declarations_do_not_stop_a_ci_choice():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        None,
        requirements=_requirements(unresolved=["profile_activation:java9-compile"]),
        manifest=MANIFEST,
    )
    assert outcome.provisioned is True
    assert orch.resolved_major() == "17"
    assert "This build runs on Java 17" in outcome.narration


def test_unresolved_declarations_do_not_stop_a_version_file_choice():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        None,
        requirements=_requirements(
            unresolved=["${java.version}"], ci_java_majors=[], java_version_file_major="21"
        ),
    )
    assert outcome.provisioned is True
    assert orch.resolved_major() == "21"
    assert "the repository's Java version file names it" in outcome.narration


def test_unresolved_declarations_with_no_ci_or_version_file_choice_keep_todays_gate():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        None, requirements=_requirements(unresolved=["${java.version}"], ci_java_majors=[])
    )
    assert outcome.unknown is True
    assert "preserving the active JVM" in outcome.narration
    assert _installs(orch) == []


def test_after_a_failed_build_on_the_chosen_major_an_in_range_jdk_the_model_installed_is_kept():
    orch = FakeJdkContainer(installed=("11", "17"), linked_major="17")
    assert record_build_without_success(orch, "17") is True
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.matched is True
    assert outcome.held_major is None
    # The model then provisions 11: inside the declared range, so it is kept.
    orch.alternatives = {
        "java": "/usr/lib/jvm/java-11-openjdk-arm64/bin/java",
        "javac": "/usr/lib/jvm/java-11-openjdk-arm64/bin/javac",
    }
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.matched is True
    assert orch.resolved_major() == "11"
    assert _installs(orch) == []


def test_a_failed_build_on_another_major_does_not_end_the_hold():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    record_build_without_success(orch, "11")
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.provisioned is True
    assert orch.resolved_major() == "17"


def test_a_failed_install_of_the_chosen_major_ends_the_hold_and_the_build_still_runs(monkeypatch):
    monkeypatch.setattr(JdkPreflight, "_provision", lambda self, version: None)
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.provisioned is False
    assert "conflicts" not in outcome.narration
    assert outcome.conflicts == ()
    assert outcome.narration.startswith(
        "[pre-flight] This build should run on Java 17: the project's CI builds and tests on it"
    )
    assert (
        "the build runs on Java 11, and from now on a JDK you provision inside the declared "
        "range (8 or newer) is kept"
    ) in outcome.narration
    assert read_hold_state(orch)["failed_installs"] == ["17"]
    # The next build does not try again: the in-range active JDK is kept.
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.matched is True


def test_a_pinned_tasks_jdk_outranks_the_choice():
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    orch.acceptance_task = SimpleNamespace(steps=[SimpleNamespace(java_major=11)])
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.provisioned is True
    assert orch.resolved_major() == "11"
    assert "This build runs on Java 11: the pinned task's steps run on it" in outcome.narration


def test_a_floor_the_runner_printed_outranks_the_hold():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        "21",
        source="runner_observed:build-1",
        requirements=_requirements(),
        runtime_constraints=["[21,)"],
    )
    assert outcome.provisioned is True
    assert orch.resolved_major() == "21"
    assert outcome.held_major is None
    assert "[pre-flight] Required: Java 21" in outcome.narration


def test_no_choice_holds_nothing():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    nothing = _requirements(compiler_release=None, compiler_source=None, ci_java_majors=[])
    outcome = JdkPreflight(orch).run(None, requirements=nothing)
    assert outcome.held_major is None
    assert orch.resolved_major() == "11"
    assert _installs(orch) == []


def _as_run(run_id, body):
    context = contextvars.copy_context()
    return context.run(lambda: (set_active_receipt_run_id(run_id), body())[1])


def test_the_release_survives_a_new_command_in_the_same_container():
    # `continue` and `run` each start their own evidence run id in the same
    # container; what ended the hold is a fact about that container.
    orch = FakeJdkContainer(installed=("11", "17"), linked_major="11")
    _as_run("setup-run", lambda: record_build_without_success(orch, "17"))
    stored = json.loads(orch.files[JAVA_HOLD_PATH])
    assert stored["builds_without_success"] == ["17"]
    later = _as_run(
        "run-task-run",
        lambda: JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST),
    )
    assert later.matched is True and orch.resolved_major() == "11"
    assert later.held_major is None


def test_a_fresh_container_starts_held():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    assert JAVA_HOLD_PATH not in orch.files
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.provisioned is True and orch.resolved_major() == "17"


def test_a_failed_install_is_recorded_once():
    orch = FakeJdkContainer()
    record_failed_install(orch, "17")
    record_failed_install(orch, "17")
    assert read_hold_state(orch)["failed_installs"] == ["17"]


def test_an_unreadable_hold_state_holds_nothing():
    class Unreadable(FakeJdkContainer):
        def read_file(self, path):
            return {"success": False, "output": "transport down"}

    orch = Unreadable(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.held_major is None
    assert outcome.matched is True


def test_the_gradle_exact_major_path_is_unchanged():
    # A Gradle manifest carries no requirements: its exact major is forced at
    # every dispatch, with no hold and no release.
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    record_build_without_success(orch, "21")
    outcome = JdkPreflight(orch).run("21", source="gradle")
    assert outcome.provisioned is True
    assert outcome.held_major is None
    assert "[pre-flight] Required: Java 21 (source: gradle)" in outcome.narration


@pytest.mark.parametrize("kill", [True, False])
def test_a_build_the_controller_ended_on_the_chosen_major_ends_the_hold(kill):
    from sag.agent.react_engine import ReActEngine

    orch = FakeJdkContainer(installed=("11", "17"), linked_major="17")
    engine = ReActEngine.__new__(ReActEngine)
    engine.orchestrator = orch
    job = {"job_id": "j1", "effective_jdk": {"major": "17"}}
    cleanup = SimpleNamespace(term_sent=not kill, kill_sent=kill)
    engine._note_controller_ended_build(job, SimpleNamespace(cleanup=cleanup))
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


def test_a_job_the_controller_did_not_end_records_nothing():
    from sag.agent.react_engine import ReActEngine

    orch = FakeJdkContainer()
    engine = ReActEngine.__new__(ReActEngine)
    engine.orchestrator = orch
    job = {"job_id": "j1", "effective_jdk": {"major": "17"}}
    engine._note_controller_ended_build(job, SimpleNamespace(cleanup=None))
    assert read_hold_state(orch)["builds_without_success"] == []


def test_a_detached_build_that_exits_non_zero_on_a_major_is_recorded():
    from sag.agent.invocation_receipts import active_receipt_run_id
    from sag.agent.job_obligations import note_terminal_exit

    orch = FakeJdkContainer()
    obligation = {"run_id": active_receipt_run_id(), "effective_jdk": {"major": "17"}}
    note_terminal_exit(orch, obligation, 0)
    assert read_hold_state(orch)["builds_without_success"] == []
    note_terminal_exit(orch, {**obligation, "effective_jdk": {}}, 1)
    assert read_hold_state(orch)["builds_without_success"] == []
    # An earlier command's detached build in this container counts too.
    note_terminal_exit(orch, {**obligation, "run_id": "another-run"}, 1)
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


# --- through the build facade --------------------------------------------------


def _ran_and_failed(output):
    # What the Maven tool answers for a build it dispatched and that failed.
    from sag.tools.base import ToolResult

    return ToolResult.completed_failure(
        output=output, error="build failed", metadata={"runner_dispatched": True}
    )

_FACADE_FIXTURES = pytest.mark.usefixtures(
    "facade_contract_authority",
    "exact_build_facade_authority",
    "exact_internal_runner_authority",
)


def _facade_orch(java="11"):
    from test_build_tool_preflight_integration import RuntimeScriptedOrch

    return RuntimeScriptedOrch(
        java=java,
        manifest={
            "java_version": "17",
            "java_version_basis": "ci-workflow",
            "java_version_source": "maven-compiler",
            "ci_java_versions": ["11", "17"],
            "ci_java_version_files": [".github/workflows/maven.yml"],
            "java_requirements": _requirements(),
        },
    )


@_FACADE_FIXTURES
def test_the_facade_builds_on_the_choice_and_a_failed_build_on_it_ends_the_hold(monkeypatch):
    from test_build_tool_preflight_integration import (
        ScriptedBackendTool,
        _patch_provision,
        _tool,
    )

    from sag.tools.base import ToolResult

    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool(
        _ran_and_failed("BUILD FAILURE: 3 tests failed"),
        ToolResult.completed_success(output="BUILD SUCCESS"),
    )
    first = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert orch.java == "17"
    assert (
        "[pre-flight] This build runs on Java 17: the project's CI builds and tests on it "
        "(.github/workflows/maven.yml). Java 11 was active; Java 17 is now active."
    ) in first.output
    assert (
        "[pre-flight] This build on Java 17 did not succeed, so builds are no longer held on "
        "it: from now on a JDK you provision inside the declared range (8 or newer) is kept."
    ) in first.output
    # The model provisions 11, inside the declared range: it is kept.
    orch.java = "11"
    second = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert second.succeeded
    assert orch.java == "11"
    assert "[pre-flight]" not in (second.output or "")


@_FACADE_FIXTURES
def test_the_facade_still_builds_when_the_chosen_major_cannot_be_installed(monkeypatch):
    from test_build_tool_preflight_integration import (
        ScriptedBackendTool,
        _patch_provision,
        _tool,
    )

    _patch_provision(monkeypatch, ok=False)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool()
    result = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert len(backend.calls) == 1
    assert result.succeeded
    assert "This build should run on Java 17" in result.output
    assert (
        "the build runs on Java 11, and from now on a JDK you provision inside the declared "
        "range (8 or newer) is kept"
    ) in result.output
    again = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert len(backend.calls) == 2
    assert "[pre-flight]" not in (again.output or "")


# --- after review -----------------------------------------------------------------


def _task(*majors):
    return SimpleNamespace(steps=[SimpleNamespace(java_major=major) for major in majors])


def test_a_task_whose_steps_name_two_jdks_holds_nothing():
    # Step 2 runs on 21 and the model activated it: the pre-flight must not
    # switch back to step 1's 17, nor to the survey's choice.
    orch = FakeJdkContainer(installed=("17", "21"), linked_major="21")
    orch.acceptance_task = _task(17, 21)
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.held_major is None
    assert outcome.matched is True
    assert orch.resolved_major() == "21"
    assert _installs(orch) == []


def test_a_task_whose_steps_all_name_one_jdk_holds_it():
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    orch.acceptance_task = _task(11, None, 11)
    outcome = JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST)
    assert outcome.held_major == "11"
    assert orch.resolved_major() == "11"


def test_no_choice_with_an_active_jdk_is_a_match_with_no_line():
    # sling-commons-mime's shape: nothing declared, no CI majors, Java 17 active.
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    nothing = _requirements(compiler_release=None, compiler_source=None, ci_java_majors=[])
    outcome = JdkPreflight(orch).run(None, requirements=nothing)
    assert outcome.matched is True
    assert outcome.unknown is False
    assert outcome.narration == ""


def test_no_choice_and_no_active_jdk_still_says_there_is_no_candidate():
    orch = FakeJdkContainer(installed=(), linked_major=None)
    nothing = _requirements(compiler_release=None, compiler_source=None, ci_java_majors=[])
    outcome = JdkPreflight(orch).run(None, requirements=nothing)
    assert outcome.matched is False
    assert "no proved installable JDK candidate" in outcome.narration


def test_a_ci_choice_the_resolved_floor_excludes_is_not_held_past_unresolved_declarations():
    # The enforcer says 17 or newer, one profile is unresolved, and the CI
    # launches on 11 only: holding 11 would replace a working 17 with a JDK
    # the build refuses. Today's gate stays.
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    requirements = _requirements(
        runtime=[{"constraint": "[17,)", "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
        unresolved=["profile_activation:jdk11"],
        ci_java_majors=["11"],
    )
    outcome = JdkPreflight(orch).run(None, requirements=requirements, manifest=MANIFEST)
    assert outcome.held_major is None
    assert "preserving the active JVM" in outcome.narration
    assert orch.resolved_major() == "17"
    assert _installs(orch) == []


def test_after_the_hold_ends_an_out_of_range_jdk_is_replaced_under_a_true_header():
    orch = FakeJdkContainer(installed=("11", "21"), linked_major="11")
    requirements = _requirements(
        runtime=[{"constraint": "[17,)", "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
        ci_java_majors=["21"],
    )
    record_build_without_success(orch, "21")
    outcome = JdkPreflight(orch).run(None, requirements=requirements, manifest=MANIFEST)
    assert outcome.provisioned is True
    assert orch.resolved_major() == "21"
    assert "Required:" not in outcome.narration
    assert outcome.narration.startswith(
        "[pre-flight] Java 11 is outside the declared range (17 or newer); installing Java 21: "
        "the project's CI builds and tests on it (.github/workflows/maven.yml)."
    )


def test_the_hold_line_says_which_jdks_are_kept_when_a_range_is_declared():
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    requirements = _requirements(
        runtime=[{"constraint": "[11,)", "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
    )
    outcome = JdkPreflight(orch).run(None, requirements=requirements, manifest=MANIFEST)
    assert outcome.narration.endswith(
        "After a build on Java 17 has failed, a JDK you provision inside the declared range "
        "(11 or newer) is kept."
    )


_GNU_BASE64 = "base64 -w 0 --"


def _host_base64_takes_gnu_flags() -> bool:
    """Whether the host's base64 runs the read transport as the product sends it.

    GNU's does (a Linux container, CI). macOS's rejects `-w`; its `-i FILE` is
    the same read there. On GNU `-i` means --ignore-garbage and the output is
    wrapped at 76 columns, which the product's strict decoder refuses.
    """
    import subprocess

    probe = subprocess.run(["/bin/sh", "-c", f"{_GNU_BASE64} /dev/null"], capture_output=True)
    return probe.returncode == 0


class _ControlOnly:
    """Only what the Docker orchestrator offers for files: a shell.

    No read_file, write_file or files map. The container paths are mapped to
    a host directory, and GNU base64's flags to the host's where the host's
    base64 is not GNU's.
    """

    def __init__(self, root, fail=False):
        self.root = root
        self.fail = fail
        self.commands = []

    def execute_control_command(self, command, workdir=None, timeout=None, **kwargs):
        import subprocess

        self.commands.append(command)
        if self.fail:
            return {"success": False, "exit_code": 255, "output": "transport down"}
        local = command.replace("/workspace/.setup_agent", str(self.root))
        if _GNU_BASE64 in local and not _host_base64_takes_gnu_flags():
            local = local.replace(_GNU_BASE64, "base64 -i")
        done = subprocess.run(["/bin/sh", "-c", local], capture_output=True, text=True)
        # GNU `base64 -w 0` prints no newline; macOS's base64 does.
        output = (
            done.stdout.strip()
            if kwargs.get("truncate_output", True)
            else done.stdout.rstrip("\n")
        )
        return {"success": done.returncode == 0, "exit_code": done.returncode, "output": output}

    execute_command = execute_control_command


def test_the_hold_state_goes_through_the_container_shell(tmp_path):
    orch = _ControlOnly(tmp_path)
    assert read_hold_state(orch)["builds_without_success"] == []
    assert record_build_without_success(orch, "17") is True
    on_disk = json.loads((tmp_path / "java_hold.json").read_text())
    assert on_disk["builds_without_success"] == ["17"]
    assert read_hold_state(orch)["builds_without_success"] == ["17"]
    assert not (tmp_path / "java_hold.json.tmp").exists()


def test_a_hold_state_the_shell_cannot_read_holds_nothing(tmp_path):
    from sag.tools.internal.java_hold import held_java

    orch = _ControlOnly(tmp_path, fail=True)
    assert read_hold_state(orch) is None
    assert held_java(orch, _requirements()) is None
    assert record_build_without_success(orch, "17") is False


def test_reconciling_a_detached_build_that_exited_non_zero_ends_the_hold(monkeypatch):
    import sag.agent.job_obligations as jo

    orch = FakeJdkContainer()
    obligation = {
        "job_id": "job-1",
        "run_id": "some-run",
        "effective_jdk": {"major": "17"},
    }
    monkeypatch.setattr(jo, "_receipt_claims", lambda execute: [])
    monkeypatch.setattr(jo, "settlement_attempts_integrity_failure", lambda record: None)
    monkeypatch.setattr(jo, "is_terminal_unpersisted", lambda record: False)
    monkeypatch.setattr(jo, "process_is_live", lambda record: True)
    monkeypatch.setattr(
        jo,
        "observe_detached_terminal",
        lambda orchestrator, record: SimpleNamespace(
            state=jo.PROCESS_TERMINAL, exit_code=1, marker_ref="marker"
        ),
    )
    monkeypatch.setattr(jo, "write_obligation", lambda execute, record: True)
    monkeypatch.setattr(jo, "settlement_is_pending", lambda record: False)
    jo.reconcile_job_obligations(orch, obligations=[obligation])
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


@_FACADE_FIXTURES
def test_a_failed_build_on_another_jdk_after_a_failed_install_is_not_called_a_build_on_the_choice(
    monkeypatch,
):
    from test_build_tool_preflight_integration import ScriptedBackendTool, _patch_provision, _tool

    _patch_provision(monkeypatch, ok=False)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool(_ran_and_failed("BUILD FAILURE: 3 tests failed"))
    result = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert "This build should run on Java 17" in result.output
    assert "This build on Java 17 did not succeed" not in result.output
    state = json.loads(orch.files[JAVA_HOLD_PATH])
    assert state["failed_installs"] == ["17"]
    assert state["builds_without_success"] == ["11"]


@_FACADE_FIXTURES
def test_a_refusal_before_any_maven_ran_does_not_end_the_hold(monkeypatch):
    from test_build_tool_preflight_integration import ScriptedBackendTool, _patch_provision, _tool

    from sag.tools.base import ToolResult

    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    refusal = ToolResult.completed_failure(
        output="Maven 3.9 or newer is not installed",
        error="maven version not resolved",
        error_code="MAVEN_VERSION_NOT_RESOLVED",
    )
    result = _tool(orch, maven=ScriptedBackendTool(refusal)).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert orch.java == "17"
    assert "did not succeed" not in result.output
    assert JAVA_HOLD_PATH not in orch.files


@_FACADE_FIXTURES
def test_a_successful_build_keeps_the_hold_and_the_next_build_switches_back(monkeypatch):
    from test_build_tool_preflight_integration import ScriptedBackendTool, _patch_provision, _tool

    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool()
    _tool(orch, maven=backend).execute(action="compile", working_directory="/workspace/proj")
    assert orch.java == "17"
    orch.java = "11"  # the model activates 11
    again = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert orch.java == "17"
    assert "This build runs on Java 17" in again.output


@pytest.mark.parametrize(
    ("result", "recorded"),
    [
        ({"exit_code": 1, "dispatch_status": "completed_detached", "runner_dispatched": True}, ["17"]),
        ({"exit_code": 1, "runner_dispatched": True}, ["17"]),
        ({"exit_code": 1, "dispatch_status": "running_detached", "runner_dispatched": True}, []),
        ({"exit_code": 1}, []),
        ({"exit_code": 1, "runner_dispatched": False}, []),
        ({"exit_code": 0, "runner_dispatched": True}, []),
    ],
)
def test_the_maven_tool_records_a_finished_failed_build(result, recorded):
    from sag.tools.internal.maven_tool import MavenTool

    orch = FakeJdkContainer()
    tool = MavenTool.__new__(MavenTool)
    tool.orchestrator = orch
    tool._note_build_result(result, lambda: "17")
    assert read_hold_state(orch)["builds_without_success"] == recorded


def test_a_manifest_from_the_earlier_ci_reader_is_surveyed_again():
    # v15 manifests carry CI majors that count toolchain-only JDKs; held now,
    # they would install a JDK the CI never builds on.
    from sag.tools.internal.project_analyzer import SURVEY_FACTS_VERSION

    assert SURVEY_FACTS_VERSION >= 16


def test_no_text_still_describes_the_kept_in_range_jdk_or_the_removed_clone_line():
    import inspect

    from sag.tools.internal import gradle_tool
    from sag.tools.internal.project_setup_tool import ProjectSetupTool

    assert "Java Version Required" not in ProjectSetupTool.get_usage_example(None)
    assert "the pre-flight keeps an in-range JDK" not in inspect.getsource(gradle_tool)


def test_a_patch_level_floor_past_unresolved_declarations_still_holds_a_major_it_admits():
    # The enforcer says 17.0.5 or newer and one profile is unresolved; the CI
    # launches on 17. An install takes 17's newest patch, which the range
    # admits, so 17 is held exactly as the choice itself was filtered.
    orch = FakeJdkContainer(installed=("21",), linked_major="21")
    requirements = _requirements(
        runtime=[{"constraint": "[17.0.5,)", "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
        unresolved=["profile_activation:jdk11"],
        ci_java_majors=["17"],
    )
    outcome = JdkPreflight(orch).run(None, requirements=requirements, manifest=MANIFEST)
    assert outcome.held_major == "17"
    assert orch.resolved_major() == "17"
    assert "preserving the active JVM" not in outcome.narration


@pytest.mark.parametrize(
    "runtime, ci_majors, held",
    [
        ("[17,)", ["11"], False),
        ("[17.0.5,)", ["17"], True),
        ("[17,21.0.3)", ["21"], False),
        ("[17,)", ["21"], True),
    ],
)
def test_the_hold_and_the_survey_fact_agree_on_whether_a_choice_is_held(runtime, ci_majors, held):
    from sag.tools.internal.java_hold import choice_applies, held_java, survey_choice
    from sag.tools.internal.project_analyzer import compact_survey_facts

    requirements = _requirements(
        runtime=[{"constraint": runtime, "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
        unresolved=["profile_activation:jdk11"],
        ci_java_majors=ci_majors,
    )
    orch = FakeJdkContainer()
    assert choice_applies(requirements) is held
    state = {"builds_without_success": [], "failed_installs": []}
    assert (held_java(orch, requirements, state=state) is not None) is held
    major, basis = survey_choice(requirements)
    facts = compact_survey_facts(
        {
            "java_version": major,
            "java_version_basis": basis,
            "java_declared": "17 or newer",
            "java_unresolved": ["profile_activation:jdk11"],
            "java_requirements": requirements,
        }
    )
    assert facts["java_choice_held"] is held
