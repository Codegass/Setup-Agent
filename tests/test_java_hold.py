"""The JDK SAG chose is the JDK the build runs on, until a build on it has failed.

The pre-flight holds the survey's choice: the required major is the choice
and the active JDK matches only when it is that major. A pinned task's JDK
comes first, a floor the build tool printed next, the hold last. The hold ends
for the rest of the run after a build on the chosen major has not succeeded,
or after installing it failed; then an active JDK inside the declared range is
kept again. The state lives in the container, tied to the run.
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
        "build on Java 17 has failed, a JDK you provision is kept."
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
    assert "the build runs on Java 11, and from now on a JDK you provision is kept" in (
        outcome.narration
    )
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


def test_the_release_survives_a_new_engine_in_the_same_container_and_not_a_new_run():
    def run(run_id, body):
        context = contextvars.copy_context()
        return context.run(lambda: (set_active_receipt_run_id(run_id), body())[1])

    orch = FakeJdkContainer(installed=("11", "17"), linked_major="11")
    run("run-a", lambda: record_build_without_success(orch, "17"))
    stored = json.loads(orch.files[JAVA_HOLD_PATH])
    assert stored["run_id"] == "run-a"
    assert stored["builds_without_success"] == ["17"]
    # The same run, a new pre-flight object (as a new engine would build).
    same_run = run(
        "run-a",
        lambda: JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST),
    )
    assert same_run.matched is True and orch.resolved_major() == "11"
    # A new run starts held.
    new_run = run(
        "run-b",
        lambda: JdkPreflight(orch).run(None, requirements=_requirements(), manifest=MANIFEST),
    )
    assert new_run.provisioned is True and orch.resolved_major() == "17"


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
    note_terminal_exit(orch, {**obligation, "run_id": "another-run"}, 1)
    assert read_hold_state(orch)["builds_without_success"] == []
    note_terminal_exit(orch, obligation, 1)
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


# --- through the build facade --------------------------------------------------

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
        ToolResult.completed_failure(output="BUILD FAILURE: 3 tests failed"),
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
        "it: from now on a JDK you provision is kept."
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
    assert "the build runs on Java 11, and from now on a JDK you provision is kept" in result.output
    again = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert len(backend.calls) == 2
    assert "[pre-flight]" not in (again.output or "")
