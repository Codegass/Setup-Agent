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


class _HoldFileMavenOrch(MavenScriptedOrch):
    """The Maven double with the hold's file kept and the dispatch flag set."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.files = {}

    def read_file(self, path):
        if path == JAVA_HOLD_PATH:
            content = self.files.get(path)
            return None if content is None else {"success": True, "exit_code": 0, "content": content}
        return super().read_file(path)

    def write_file(self, path, content):
        self.files[path] = content
        return {"success": True, "exit_code": 0}

    def execute_command(self, cmd, workdir=None, timeout=None):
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
    assert JAVA_HOLD_PATH not in orch.files
    assert RELEASE_LINE not in (result.output or "")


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


def _dispatched_failure(output, error_code):
    return ToolResult.completed_failure(
        output=output,
        error="Maven build failed with exit code 1",
        error_code=error_code,
        metadata={"runner_dispatched": True},
    )


def test_the_facade_keeps_the_hold_after_a_build_the_maven_version_contract_refused(monkeypatch):
    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    backend = ScriptedBackendTool(
        _dispatched_failure(MAVEN_VERSION_REFUSAL, "MAVEN_VERSION_ERROR"),
        ToolResult.completed_success(output="BUILD SUCCESS"),
    )

    first = _tool(orch, maven=backend).execute(action="compile", working_directory="/workspace/proj")

    assert orch.java == "17"
    assert RELEASE_LINE not in first.output
    assert read_hold_state(orch)["builds_without_success"] == []
    # The hold still stands: the model's JDK is replaced at the next build.
    orch.java = "11"
    second = _tool(orch, maven=backend).execute(action="compile", working_directory="/workspace/proj")
    assert orch.java == "17"
    assert "[pre-flight] This build runs on Java 17" in second.output


@pytest.mark.parametrize("error_code", ["MAVEN_BUILD_ERROR", "JAVA_VERSION_ERROR", None])
def test_the_facade_still_ends_the_hold_after_any_other_failed_build(monkeypatch, error_code):
    _patch_provision(monkeypatch)
    orch = _facade_orch(java="11")
    # The output names no Java floor, so the facade's bounded retry stays out.
    backend = ScriptedBackendTool(_dispatched_failure("BUILD FAILURE", error_code))

    first = _tool(orch, maven=backend).execute(action="compile", working_directory="/workspace/proj")

    assert RELEASE_LINE in first.output
    assert read_hold_state(orch)["builds_without_success"] == ["17"]
