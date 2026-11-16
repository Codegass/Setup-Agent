"""When no Maven is installed, the Maven tool installs the provision route's Maven.

The smoke of 2026-11-16 (commons-pool, vscode-remote-try-java, logging-flume):
the model provisioned Java only, and the Maven tool then installed a Maven by
itself inside the first build call with `apt-get install -y maven`, which gives
Maven 3.8.7 in this image. About half the development projects refuse 3.8.7 at
once (commons-pool: "Detected Maven Version: 3.8.7 is not in the allowed range
[3.9,)"). The tool now installs through `project(action='provision',
maven_version=...)`'s own code: the default distribution (3.9.9 today), or the
version the project states (its wrapper's distributionUrl, its POM's
requireMavenVersion range), activated the way a provision activates it. When
that install fails, the build call fails with the route's own output; the
distribution's package is never installed instead.
"""

from __future__ import annotations

import pytest
from test_maven_gradle_tool_contracts import (
    FakeBuildToolOrchestrator,
    SequencedToolchainManager,
)
from test_maven_version_provision import FakeMavenContainer

from sag.runtime.env_overlay import EnvOverlayStore
from sag.tools.internal.maven_tool import MavenTool
from sag.tools.internal.maven_versions import MAVEN_PROVISION_VERSION

pytestmark = pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")

PROJECT = "/workspace/project"


def _bin(version):
    return f"/opt/apache-maven-{version}/bin/mvn"


class NoMavenOrchestrator(FakeBuildToolOrchestrator):
    """A container with no `mvn` at all, whose Maven install is the provision
    route's download (FakeMavenContainer answers it as a container would)."""

    # The env overlay keeps its state in ``files``/``write_file`` here; the
    # overlay store uses that in-memory transport only when no clean control
    # channel is present, so the inherited one is masked.
    execute_control_command = None

    def __init__(self, *, download_succeeds=True, wrapper=None, properties=None, pom=None):
        super().__init__()
        self.maven = FakeMavenContainer(system_version=None, download_succeeds=download_succeeds)
        # The env overlay the route writes and every later dispatch reads.
        self.files = self.maven.files
        self.wrapper = wrapper  # None, "PRESENT" or "EXECUTABLE"
        self.properties = properties
        self.pom = pom

    def write_file(self, path, content):
        return self.maven.write_file(path, content)

    def execute_command(self, command, workdir=None, timeout=None):
        if (
            "apache-maven-" in command
            or "mvn -version" in command
            or command.startswith("rm -rf ")
            or "echo 'present'" in command
        ):
            self.commands.append((command, workdir, timeout))
            return self.maven.execute_command(command)
        if command in ("which mvn", "command -v mvn"):
            self.commands.append((command, workdir, timeout))
            if self.maven.resolved_version() is None:
                return {"success": False, "output": "", "exit_code": 1}
            return {"success": True, "output": self.maven.resolved_mvn(), "exit_code": 0}
        if command.startswith("if [ -x ") and "/mvnw" in command:
            self.commands.append((command, workdir, timeout))
            return {"success": True, "output": self.wrapper or "MISSING", "exit_code": 0}
        if "maven-wrapper.properties" in command and command.startswith("cat "):
            self.commands.append((command, workdir, timeout))
            if self.properties is None:
                return {"success": False, "output": "", "exit_code": 1}
            return {"success": True, "output": self.properties, "exit_code": 0}
        if command == f"cat {PROJECT}/pom.xml":
            self.commands.append((command, workdir, timeout))
            if self.pom is None:
                return {"success": False, "output": "", "exit_code": 1}
            return {"success": True, "output": self.pom, "exit_code": 0}
        return super().execute_command(command, workdir=workdir, timeout=timeout)

    def ran(self, needle):
        return [command for command, _, _ in self.commands if needle in command]


def _tool(orch, installed_version=MAVEN_PROVISION_VERSION):
    # Nothing resolves before the install; the provisioned distribution after it.
    manager = SequencedToolchainManager(
        [
            None,
            {"path": _bin(installed_version), "version": installed_version, "source": "env_overlay"},
        ]
    )
    tool = MavenTool(orch, toolchain_manager=manager)
    tool._record_test_summary = lambda *args, **kwargs: None
    return tool


def test_a_build_with_no_maven_installs_the_provision_routes_default_maven():
    orch = NoMavenOrchestrator()

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is True
    # The route's default distribution, from the route's own download.
    assert MAVEN_PROVISION_VERSION == "3.9.9"
    assert orch.maven.downloads == ["3.9.9"]
    assert orch.ran("maven-3/3.9.9/binaries/apache-maven-3.9.9-bin.tar.gz")
    # The distribution's package is never how the tool gets a Maven.
    assert orch.ran("apt-get") == []
    # The same facts a provision leaves: the active Maven, first on PATH.
    assert orch.maven.resolved_mvn() == _bin("3.9.9")
    environment = EnvOverlayStore(orch).authorized_environment({})
    assert environment["PATH"].split(":")[0] == "/opt/apache-maven-3.9.9/bin"
    assert environment["MAVEN_HOME"] == "/opt/apache-maven-3.9.9"
    # The build ran on it, and the answer says what was installed and why.
    assert orch.monitored_commands[0][0].startswith(_bin("3.9.9") + " ")
    assert (
        "[toolchain] No Maven was installed, so Apache Maven 3.9.9 was installed and made "
        "active, as project(action='provision', maven_version=...) installs it."
    ) in result.output
    assert result.metadata["maven_runtime"]["version"] == "3.9.9"


def test_the_version_the_wrapper_pins_is_honoured_when_the_build_runs_mvn():
    # logging-flume's shape: the checkout ships ./mvnw, the model ran `mvn`.
    orch = NoMavenOrchestrator(
        wrapper="EXECUTABLE",
        properties=(
            "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/"
            "apache-maven/3.9.11/apache-maven-3.9.11-bin.zip\n"
        ),
    )

    result = _tool(orch, installed_version="3.9.11").execute(
        command="test", working_directory=PROJECT, use_wrapper=False
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.11"]
    assert orch.ran("apt-get") == []
    assert "Apache Maven 3.9.11 was installed and made active" in result.output
    assert "the version the project's Maven wrapper names" in result.output


def test_a_requirement_the_pom_states_is_honoured():
    # A requireMavenVersion range the default distribution does not satisfy.
    orch = NoMavenOrchestrator(
        pom=(
            "<project><build><plugins><plugin><artifactId>maven-enforcer-plugin</artifactId>"
            "<configuration><rules><requireMavenVersion><version>[3.6.3,3.9)</version>"
            "</requireMavenVersion></rules></configuration></plugin></plugins></build></project>"
        )
    )

    result = _tool(orch, installed_version="3.6.3").execute(
        command="test", working_directory=PROJECT
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.6.3"]
    assert orch.ran("apt-get") == []
    assert "the project's pom.xml requires Maven [3.6.3,3.9)" in result.output


def test_a_requirement_the_default_satisfies_keeps_the_default():
    orch = NoMavenOrchestrator(
        pom=(
            "<project><requireMavenVersion><version>[3.9,)</version>"
            "</requireMavenVersion></project>"
        )
    )

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.9"]


def test_a_failed_install_fails_the_call_with_the_routes_output_and_no_apt_fallback():
    orch = NoMavenOrchestrator(download_succeeds=False)

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is False
    assert result.error_code == "MAVEN_INSTALL_FAILED"
    # The route's own output and its own error, in the tool's failure.
    assert "curl: (22) The requested URL returned error: 404" in result.output
    assert "Failed to install Apache Maven 3.9.9" in (result.error or "")
    assert result.metadata["runner_dispatched"] is False
    assert result.metadata["maven_install"]["error_code"] == "MAVEN_INSTALL_FAILED"
    # No fallback to the distribution's package, and no build ran.
    assert orch.ran("apt-get") == []
    assert orch.monitored_commands == []
    assert any(
        "the distribution's own Maven package was not installed instead" in suggestion
        for suggestion in (result.suggestions or ())
    )
