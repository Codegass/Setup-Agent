"""A build that Maven's own version contract refused does not end the JDK hold.

commons-pool in the smoke of 2026-11-16: the first build ran on Java 21 (the
held choice) with Maven 3.8.7, and the project's enforcer refused that Maven
before any compiler ran ("Detected Maven Version: 3.8.7 is not in the allowed
range [3.9,)", error code MAVEN_VERSION_ERROR). By the hold's rule the failed
build released the hold, for a reason that has nothing to do with Java. Such a
build is not recorded now, at the Maven tool and at the build facade, and the
facade's answer does not say the hold ended. Every other dispatched build that
ended without success still ends it, an enforcer rule on the Java version
among them.
"""

from __future__ import annotations

import json

import pytest
from test_build_tool_preflight_integration import (
    MavenScriptedOrch,
    ScriptedBackendTool,
    _internal_maven_tool,
    _patch_provision,
    _structured_java,
    _tool,
)
from test_java_hold import _facade_orch

from sag.tools.base import ToolResult
from sag.tools.internal.java_hold import JAVA_HOLD_PATH, read_hold_state

pytestmark = pytest.mark.usefixtures(
    "facade_contract_authority",
    "exact_build_facade_authority",
    "exact_internal_runner_authority",
)

# commons-pool's first build, as Maven printed it (main.log, 2026-11-16).
MAVEN_VERSION_REFUSAL = (
    "[INFO] --- maven-enforcer-plugin:3.6.3:enforce (enforce-maven-version) @ commons-pool3 ---\n"
    "[INFO] BUILD FAILURE\n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-enforcer-plugin:3.6.3:enforce "
    "(enforce-maven-version) on project commons-pool3: \n"
    "[ERROR] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion failed with "
    "message:\n"
    "[ERROR] Detected Maven Version: 3.8.7 is not in the allowed range [3.9,).\n"
    "[ERROR] -> [Help 1]\n"
)
# An enforcer rule on the Java version fails at the same point and is about Java.
JAVA_VERSION_REFUSAL = (
    "[ERROR] Rule 1: org.apache.maven.enforcer.rules.version.RequireJavaVersion failed with "
    "message:\n"
    "[ERROR] Detected JDK Version: 17.0.9 is not in the allowed range [21,).\n"
    "[INFO] BUILD FAILURE\n"
)
RELEASE_LINE = "did not succeed, so builds are no longer held"
STILL_HELD_LINE = (
    "[pre-flight] This build was refused for its Maven version, not its JDK, so builds are "
    "still held on Java {major}."
)
# An enforcer Maven rule that does not stop the build (`<fail>false</fail>`, a
# WARN-level rule): its line is printed, and the build goes on.
NON_FATAL_MAVEN_LINE = (
    "[WARNING] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion failed "
    "with message:\n"
    "[WARNING] Detected Maven Version: 3.8.7 is not in the allowed range [3.9,).\n"
)
THEN_A_COMPILE_FAILURE = (
    "[INFO] --- maven-compiler-plugin:3.13.0:compile (default-compile) @ proj ---\n"
    "[ERROR] COMPILATION ERROR : \n"
    "[ERROR] /workspace/proj/src/main/java/Foo.java:[3,8] cannot find symbol\n"
    "[INFO] BUILD FAILURE\n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.13.0:"
    "compile (default-compile) on project proj: Compilation failure\n"
)
THEN_TEST_FAILURES = (
    "[ERROR] Tests run: 12, Failures: 2, Errors: 0, Skipped: 0\n"
    "[INFO] BUILD FAILURE\n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.2:"
    "test (default-test) on project proj: There are test failures.\n"
)


class _HoldFileMavenOrch(MavenScriptedOrch):
    """The Maven double with the hold's file kept and the dispatch flag set."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.files = {}

    def read_file(self, path):
        if path == JAVA_HOLD_PATH:
            content = self.files.get(path)
            return (
                None if content is None else {"success": True, "exit_code": 0, "content": content}
            )
        return super().read_file(path)

    def write_file(self, path, content):
        self.files[path] = content
        return {"success": True, "exit_code": 0}

    def execute_command(self, cmd, workdir=None, timeout=None):
        if cmd.endswith("&& echo exists || echo missing"):
            # The build facade's marker probe: the checkout has its pom.xml.
            self.commands.append(cmd)
            found = "/workspace/proj/pom.xml" in cmd
            return {"success": True, "exit_code": 0, "output": "exists" if found else "missing"}
        result = super().execute_command(cmd, workdir=workdir, timeout=timeout)
        if cmd.startswith("mvn"):
            result = {**result, "runner_dispatched": True}
        return result


def _held_on_17(build_output):
    return _HoldFileMavenOrch(
        java="17",
        manifest={
            "java_version": "17",
            "java_version_source": "maven-compiler",
            "java_requirements": {
                **_structured_java(runtime="[11,)", release=None),
                "unresolved": [],
                "ci_java_majors": ["17"],
                "java_version_file_major": None,
            },
        },
        build_output=build_output,
        build_ok=False,
    )


# --- the Maven tool's own record ----------------------------------------------------


def test_the_maven_tool_does_not_record_a_build_the_maven_version_contract_refused(monkeypatch):
    _patch_provision(monkeypatch)
    orch = _held_on_17(MAVEN_VERSION_REFUSAL)

    result = _internal_maven_tool(orch).execute(command="test", working_directory="/workspace/proj")

    assert result.error_code == "MAVEN_VERSION_ERROR"
    assert result.metadata["maven_version_refused"] is True
    assert JAVA_HOLD_PATH not in orch.files


def test_the_maven_tool_still_records_a_build_an_enforcer_java_rule_refused(monkeypatch):
    _patch_provision(monkeypatch)
    orch = _held_on_17(JAVA_VERSION_REFUSAL)

    result = _internal_maven_tool(orch).execute(command="test", working_directory="/workspace/proj")

    assert result.error_code != "MAVEN_VERSION_ERROR"
    # The build on the held 17 ended the hold (the bounded retry then ran on
    # the 21 the rule names, and failed too).
    assert "17" in json.loads(orch.files[JAVA_HOLD_PATH])["builds_without_success"]


def test_a_maven_version_line_beside_a_java_failure_still_records(monkeypatch):
    # The tool classifies this build as a Java failure (the Java rule is read
    # last), so the build is about Java and ends the hold.
    _patch_provision(monkeypatch)
    orch = _held_on_17(MAVEN_VERSION_REFUSAL + JAVA_VERSION_REFUSAL)

    result = _internal_maven_tool(orch).execute(command="test", working_directory="/workspace/proj")

    assert result.error_code == "JAVA_VERSION_ERROR"
    assert "17" in json.loads(orch.files[JAVA_HOLD_PATH])["builds_without_success"]


# --- the build facade's record and its sentence -------------------------------------------


def _dispatched_failure(output, error_code, refused=None):
    metadata = {"runner_dispatched": True}
    if refused is not None:
        metadata["maven_version_refused"] = refused
    return ToolResult.completed_failure(
        output=output,
        error="Maven build failed with exit code 1",
        error_code=error_code,
        metadata=metadata,
    )


def test_the_facade_keeps_the_hold_after_a_build_the_maven_version_contract_refused(monkeypatch):
    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool(
        _dispatched_failure(MAVEN_VERSION_REFUSAL, "MAVEN_VERSION_ERROR", refused=True),
        ToolResult.completed_success(output="BUILD SUCCESS"),
    )

    first = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )

    assert orch.java == "17"
    assert RELEASE_LINE not in first.output
    assert STILL_HELD_LINE.format(major="17") in first.output
    assert read_hold_state(orch)["builds_without_success"] == []
    # The hold still stands: the model's JDK is replaced at the next build.
    orch.java = "11"
    second = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )
    assert orch.java == "17"
    assert "[pre-flight] This build runs on Java 17" in second.output


@pytest.mark.parametrize("error_code", ["MAVEN_BUILD_ERROR", "JAVA_VERSION_ERROR", None])
def test_the_facade_still_ends_the_hold_after_any_other_failed_build(monkeypatch, error_code):
    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    # The output names no Java floor, so the facade's bounded retry stays out.
    backend = ScriptedBackendTool(_dispatched_failure("BUILD FAILURE", error_code))

    first = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )

    assert RELEASE_LINE in first.output
    assert "builds are still held" not in first.output
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


def test_the_facade_ends_the_hold_when_the_tool_did_not_read_a_maven_refusal(monkeypatch):
    # MAVEN_VERSION_ERROR whose log the tool read as a build that went on
    # past a non-fatal Maven line: the build failed on the held JDK.
    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool(
        _dispatched_failure("BUILD FAILURE", "MAVEN_VERSION_ERROR", refused=False)
    )

    first = _tool(orch, maven=backend).execute(
        action="compile", working_directory="/workspace/proj"
    )

    assert RELEASE_LINE in first.output
    assert "builds are still held" not in first.output
    assert read_hold_state(orch)["builds_without_success"] == ["17"]


# --- the facade over the real Maven tool ----------------------------------------------


def _facade_over_the_maven_tool(orch):
    from sag.tools.build.build_tool import BuildTool

    return BuildTool(orch, maven_tool=_internal_maven_tool(orch), gradle_tool=ScriptedBackendTool())


def test_the_facade_over_the_real_maven_tool_keeps_the_hold_after_commons_pools_refusal(
    monkeypatch,
):
    _patch_provision(monkeypatch)
    orch = _held_on_17(MAVEN_VERSION_REFUSAL)
    orch.java = "11"

    first = _facade_over_the_maven_tool(orch).execute(
        action="test", working_directory="/workspace/proj"
    )

    assert first.error_code == "MAVEN_VERSION_ERROR"
    assert orch.java == "17"
    assert JAVA_HOLD_PATH not in orch.files
    assert RELEASE_LINE not in first.output
    assert STILL_HELD_LINE.format(major="17") in first.output
    # The hold stands: the model's JDK is replaced again at the next build.
    orch.java = "11"
    second = _facade_over_the_maven_tool(orch).execute(
        action="test", working_directory="/workspace/proj"
    )
    assert orch.java == "17"
    assert "[pre-flight] This build runs on Java 17" in second.output


@pytest.mark.parametrize(
    "then", [THEN_A_COMPILE_FAILURE, THEN_TEST_FAILURES], ids=["compile", "tests"]
)
def test_a_non_fatal_maven_line_then_a_failure_on_the_jdk_ends_the_hold(monkeypatch, then):
    _patch_provision(monkeypatch)
    orch = _held_on_17(NON_FATAL_MAVEN_LINE + then)
    orch.java = "11"

    first = _facade_over_the_maven_tool(orch).execute(
        action="test", working_directory="/workspace/proj"
    )

    # The tool still names the Maven contract; the build failed on Java 17.
    assert first.error_code == "MAVEN_VERSION_ERROR"
    assert first.metadata["maven_version_refused"] is False
    assert "17" in json.loads(orch.files[JAVA_HOLD_PATH])["builds_without_success"]
    assert RELEASE_LINE in first.output
    assert "builds are still held" not in first.output


@pytest.mark.parametrize(
    "then", [THEN_A_COMPILE_FAILURE, THEN_TEST_FAILURES], ids=["compile", "tests"]
)
def test_the_maven_tool_records_a_non_fatal_maven_line_then_a_failure(monkeypatch, then):
    _patch_provision(monkeypatch)
    orch = _held_on_17(NON_FATAL_MAVEN_LINE + then)

    _internal_maven_tool(orch).execute(command="test", working_directory="/workspace/proj")

    assert "17" in json.loads(orch.files[JAVA_HOLD_PATH])["builds_without_success"]


# --- the one reading of the log ---------------------------------------------------------

from sag.tools.internal.maven_version_refusal import (  # noqa: E402
    maven_version_contract_ended_build,
)


def test_commons_pools_log_is_a_maven_version_refusal():
    assert maven_version_contract_ended_build(MAVEN_VERSION_REFUSAL) is True
    # Maven's colours do not change the reading.
    coloured = MAVEN_VERSION_REFUSAL.replace("[ERROR]", "[\x1b[1;31mERROR\x1b[m]")
    assert maven_version_contract_ended_build(coloured) is True


@pytest.mark.parametrize(
    "beside",
    [
        "[ERROR] No compiler is provided in this environment.\n",
        "java.lang.OutOfMemoryError: Java heap space\n",
        "[ERROR] Could not transfer artifact org.example:x:pom:1 from central\n",
        "java.lang.UnsupportedClassVersionError: Foo has been compiled by a more recent version\n",
        JAVA_VERSION_REFUSAL,
    ],
    ids=["no-compiler", "out-of-memory", "network", "class-version", "java-rule"],
)
def test_a_failure_the_handler_names_instead_is_not_a_maven_version_refusal(beside):
    assert maven_version_contract_ended_build(MAVEN_VERSION_REFUSAL + beside) is False


@pytest.mark.parametrize(
    "log",
    [
        # A Maven inside the range was not refused (p7-camel-quarkus: 3.9.15, [3.9.0,)).
        MAVEN_VERSION_REFUSAL.replace(
            "3.8.7 is not in the allowed range [3.9,)",
            "3.9.15 is not in the allowed range [3.9.0,)",
        ),
        # No goal failed by the enforcer's hand.
        MAVEN_VERSION_REFUSAL.replace(
            "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-enforcer-plugin:3.6.3:"
            "enforce (enforce-maven-version) on project commons-pool3: \n",
            "",
        ),
        NON_FATAL_MAVEN_LINE + THEN_A_COMPILE_FAILURE,
        NON_FATAL_MAVEN_LINE + THEN_TEST_FAILURES,
        "[INFO] BUILD FAILURE\n",
        "",
    ],
    ids=["inside-range", "no-failed-goal", "compile", "tests", "no-maven-line", "empty"],
)
def test_anything_else_is_not_a_maven_version_refusal(log):
    assert maven_version_contract_ended_build(log) is False


def test_an_enforcer_failure_beside_ignored_test_failures_is_not_a_refusal():
    # --fail-at-end with maven.test.failure.ignore: the enforcer's goal is the
    # only one that failed, and a test failed on the JDK in another module.
    log = MAVEN_VERSION_REFUSAL + "[ERROR] Tests run: 5, Failures: 1, Errors: 0, Skipped: 0\n"
    assert maven_version_contract_ended_build(log) is False


def test_an_enforcer_failure_beside_a_failed_compile_under_fail_at_end_is_not_a_refusal():
    log = MAVEN_VERSION_REFUSAL + (
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.13.0:"
        "compile (default-compile) on project other-module: Compilation failure\n"
    )
    assert maven_version_contract_ended_build(log) is False


# --- a detached build's exit --------------------------------------------------------------


def _detached_exit(monkeypatch, log):
    import sag.agent.job_obligations as job_obligations
    from test_java_provision_activation_domain import FakeJdkContainer

    from sag.agent.invocation_receipts import active_receipt_run_id

    read = []

    def reading(orchestrator, log_path):
        read.append(log_path)
        if isinstance(log, Exception):
            raise log
        return log

    monkeypatch.setattr(job_obligations, "_read_complete_log", reading)
    orch = FakeJdkContainer()
    obligation = {
        "run_id": active_receipt_run_id(),
        "effective_jdk": {"major": "17"},
        "log_path": "/tmp/sag_jobs/job1.log",
    }
    job_obligations.note_terminal_exit(orch, obligation, 1)
    assert read == ["/tmp/sag_jobs/job1.log"]
    return read_hold_state(orch)["builds_without_success"]


def test_a_detached_build_maven_s_version_contract_ended_is_not_recorded(monkeypatch):
    assert _detached_exit(monkeypatch, MAVEN_VERSION_REFUSAL) == []


@pytest.mark.parametrize(
    "log",
    [
        "[INFO] BUILD FAILURE\n",
        NON_FATAL_MAVEN_LINE + THEN_A_COMPILE_FAILURE,
        None,
        OSError("log gone"),
    ],
    ids=["other-failure", "went-on", "unreadable", "read-raised"],
)
def test_any_other_detached_failure_is_recorded(monkeypatch, log):
    assert _detached_exit(monkeypatch, log) == ["17"]
