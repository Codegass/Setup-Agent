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

import re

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
            {
                "path": _bin(installed_version),
                "version": installed_version,
                "source": "env_overlay",
            },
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


def _enforcer_pom(version):
    return (
        "<project><build><plugins><plugin><artifactId>maven-enforcer-plugin</artifactId>"
        f"<configuration><rules><requireMavenVersion><version>{version}</version>"
        "</requireMavenVersion></rules></configuration></plugin></plugins></build></project>"
    )


@pytest.mark.parametrize("pom_range", ["[3.6.3,3.9)", "[3.2.5,3.9.0)", "(,3.9)", "[3.0.5,3.8.99]"])
def test_a_pom_range_the_default_misses_installs_the_newest_maven_inside_it(pom_range):
    # The newest installable distribution inside the range, not the line
    # nearest its lower bound (that was Maven 3.3.9 for [3.2.5,3.9), which
    # current plugins refuse by their own prerequisite), and not a refusal
    # for (,3.9), which Maven 3.8.8 satisfies.
    orch = NoMavenOrchestrator(pom=_enforcer_pom(pom_range))

    result = _tool(orch, installed_version="3.8.8").execute(
        command="test", working_directory=PROJECT
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.8.8"]
    assert orch.ran("apt-get") == []
    assert "Apache Maven 3.8.8 was installed and made active" in result.output
    assert f"the project's pom.xml requires Maven {pom_range}" in result.output


def test_the_range_the_pom_states_is_what_the_route_checks_the_distribution_against(monkeypatch):
    from sag.tools.internal.system_tool import SystemTool

    asked = []
    real = SystemTool.execute

    def recording(self, **kwargs):
        asked.append(kwargs)
        return real(self, **kwargs)

    monkeypatch.setattr(SystemTool, "execute", recording)
    orch = NoMavenOrchestrator(pom=_enforcer_pom("[3.6.3,3.9)"))

    _tool(orch, installed_version="3.8.8").execute(command="test", working_directory=PROJECT)

    assert asked == [
        {"action": "install_maven", "maven_version": "3.8.8", "requirement": "[3.6.3,3.9)"}
    ]


def test_a_range_the_default_satisfies_keeps_the_default():
    # The lower bound is on another line (3.6), so moving to it would show.
    orch = NoMavenOrchestrator(pom=_enforcer_pom("[3.6.3,)"))

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.9"]
    assert "pom.xml" not in result.output


def test_a_wrapper_pin_outside_the_pom_range_gives_the_default_when_the_default_is_inside():
    orch = NoMavenOrchestrator(
        wrapper="EXECUTABLE",
        properties=(
            "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/"
            "apache-maven/3.9.16/apache-maven-3.9.16-bin.zip\n"
        ),
        pom=_enforcer_pom("[3.2.5,3.9.9]"),
    )

    result = _tool(orch).execute(command="test", working_directory=PROJECT, use_wrapper=False)

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.9"]
    assert "the project's pom.xml requires Maven [3.2.5,3.9.9]" in result.output


def test_a_bare_pom_version_is_read_as_the_minimum_the_enforcer_reads():
    orch = NoMavenOrchestrator(pom=_enforcer_pom("3.9.10"))

    result = _tool(orch, installed_version="3.9.16").execute(
        command="test", working_directory=PROJECT
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.16"]
    assert "the project's pom.xml requires Maven [3.9.10,)" in result.output


def test_a_pom_range_no_installable_maven_satisfies_fails_naming_the_range_and_what_was_tried():
    orch = NoMavenOrchestrator(pom=_enforcer_pom("[4.0,)"))

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is False
    assert result.error_code == "MAVEN_INSTALL_FAILED"
    assert orch.maven.downloads == []
    assert orch.monitored_commands == []
    assert orch.ran("apt-get") == []
    assert "[4.0,)" in result.error
    assert "3.9.16, 3.9.11, 3.9.9, 3.8.8, 3.6.3, 3.5.4, 3.3.9" in result.error
    assert result.metadata["maven_install"]["requirement"] == "[4.0,)"
    assert result.metadata["runner_dispatched"] is False


def test_a_wrapper_pin_the_harness_cannot_install_gives_the_nearest_release_and_says_so():
    # The default 3.9.9 is below the pin; the nearest 3.9 release not below
    # it is the answer (tests/test_maven_wrapper_pin_nearest.py has the rest).
    orch = NoMavenOrchestrator(
        wrapper="EXECUTABLE",
        properties=(
            "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/"
            "apache-maven/3.9.10/apache-maven-3.9.10-bin.zip\n"
        ),
    )

    result = _tool(orch, installed_version="3.9.11").execute(
        command="test", working_directory=PROJECT, use_wrapper=False
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.11"]
    assert (
        "the project's Maven wrapper names 3.9.10, which this harness does not install, "
        "so the nearest 3.9 release not below it was installed"
    ) in result.output


def test_a_present_but_not_executable_wrapper_still_gives_its_pin():
    orch = NoMavenOrchestrator(
        wrapper="PRESENT",
        properties=(
            "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/"
            "apache-maven/3.9.11/apache-maven-3.9.11-bin.zip\n"
        ),
    )

    result = _tool(orch, installed_version="3.9.11").execute(
        command="test", working_directory=PROJECT
    )

    assert result.succeeded is True
    assert orch.maven.downloads == ["3.9.11"]
    assert "the version the project's Maven wrapper names" in result.output


def test_the_build_result_records_what_the_tool_installed():
    orch = NoMavenOrchestrator()

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.metadata["auto_installed"] is True
    install = result.metadata["maven_install"]
    assert install["maven_version_floor"] == "3.9.9"
    assert install["maven_version"] == "3.9.9"
    assert install["error_code"] is None
    assert install["distribution_url"].endswith(
        "maven-3/3.9.9/binaries/apache-maven-3.9.9-bin.tar.gz"
    )


def test_a_failed_route_states_its_facts_in_the_error(monkeypatch):
    from sag.tools.base import ToolResult
    from sag.tools.internal.system_tool import SystemTool

    monkeypatch.setattr(
        SystemTool,
        "execute",
        lambda self, **kwargs: ToolResult.completed_failure(
            output="",
            error="The installable Maven distribution does not satisfy the requested requirement.",
            error_code="MAVEN_DISTRIBUTION_REQUIREMENT_MISMATCH",
            facts={"installable_version": "3.9.9", "requirement": "(,3.9)"},
        ),
    )
    orch = NoMavenOrchestrator()

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.error_code == "MAVEN_INSTALL_FAILED"
    assert "installable_version 3.9.9" in result.error
    assert "requirement (,3.9)" in result.error
    assert result.metadata["maven_install"]["route_facts"] == {
        "installable_version": "3.9.9",
        "requirement": "(,3.9)",
    }


def test_the_route_raising_fails_the_call_with_no_apt_fallback(monkeypatch):
    from sag.tools.internal.system_tool import SystemTool

    def boom(self, **kwargs):
        raise RuntimeError("the container went away")

    monkeypatch.setattr(SystemTool, "execute", boom)
    orch = NoMavenOrchestrator()

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is False
    assert result.error_code == "MAVEN_INSTALL_ERROR"
    assert "the container went away" in result.error
    assert result.metadata["runner_dispatched"] is False
    assert orch.ran("apt-get") == []
    assert orch.monitored_commands == []


def test_an_installed_maven_the_resolver_cannot_find_is_still_named_in_the_answer():
    orch = NoMavenOrchestrator()
    tool = MavenTool(orch, toolchain_manager=SequencedToolchainManager([None, None]))
    tool._record_test_summary = lambda *args, **kwargs: None

    result = tool.execute(command="test", working_directory=PROJECT)

    assert result.succeeded is False
    assert orch.maven.downloads == ["3.9.9"]
    assert "Apache Maven 3.9.9 was installed and made active" in result.output
    assert result.metadata["maven_install"]["maven_version"] == "3.9.9"


def _handed_off():
    return {
        "output": "[INFO] Downloading plugins ...",
        "exit_code": None,
        "dispatch_status": "running_detached",
        "runner_dispatched": True,
        "dispatch": {
            "job_id": "job1",
            "log_path": "/tmp/sag_jobs/job1.log",
            "runner_dispatched": True,
        },
    }


def test_a_first_build_handed_off_at_the_window_still_says_what_was_installed():
    # logging-flume's shape: the first build ran about 19 minutes.
    orch = NoMavenOrchestrator()
    orch.monitored_result = _handed_off()

    result = _tool(orch).execute(command="install", working_directory=PROJECT)

    assert result.metadata["dispatch_status"] == "running_detached"
    assert "Apache Maven 3.9.9 was installed and made active" in result.output
    assert result.metadata["auto_installed"] is True
    assert result.metadata["maven_install"]["maven_version"] == "3.9.9"


def test_a_first_build_that_timed_out_still_says_what_was_installed():
    orch = NoMavenOrchestrator()
    orch.monitored_result = {
        "output": "[INFO] Compiling ...",
        "exit_code": 124,
        "termination_reason": "timeout",
        "runner_dispatched": True,
    }

    result = _tool(orch).execute(command="install", working_directory=PROJECT)

    assert result.succeeded is False
    assert "Apache Maven 3.9.9 was installed and made active" in result.output
    assert result.metadata["maven_install"]["maven_version"] == "3.9.9"


class ResolvingNoMavenOrchestrator(NoMavenOrchestrator):
    """The no-Maven container, also answering the production resolver's own
    discovery commands (its find, its existence probe, its registry file)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.registry = None

    def execute_command(self, command, workdir=None, timeout=None):
        if command.startswith("find ") and "apache-maven-" in command:
            self.commands.append((command, workdir, timeout))
            found = "\n".join(f"{home}/bin/mvn" for home in self.maven.installed)
            return {"success": True, "output": found, "exit_code": 0}
        probe = re.fullmatch(r"test -x (\S+) && echo EXISTS \|\| echo MISSING", command)
        if probe:
            self.commands.append((command, workdir, timeout))
            present = self.maven.version_of(probe.group(1)) is not None
            return {"success": True, "output": "EXISTS" if present else "MISSING", "exit_code": 0}
        if command.startswith("cat /workspace/.setup_agent/toolchains.json"):
            self.commands.append((command, workdir, timeout))
            return {"success": True, "output": self.registry or "{}", "exit_code": 0}
        if command.startswith("cat > /workspace/.setup_agent/toolchains.json"):
            self.commands.append((command, workdir, timeout))
            self.registry = command.split("\n", 1)[1].rsplit("\n", 1)[0]
            return {"success": True, "output": "", "exit_code": 0}
        return super().execute_command(command, workdir=workdir, timeout=timeout)


def test_the_production_resolver_runs_the_build_on_the_maven_the_tool_installed():
    orch = ResolvingNoMavenOrchestrator()
    tool = MavenTool(orch)  # the real ToolchainManager, as agent.py builds it
    tool._record_test_summary = lambda *args, **kwargs: None

    result = tool.execute(command="test", working_directory=PROJECT)

    assert result.succeeded is True, result.error
    assert orch.maven.downloads == ["3.9.9"]
    assert orch.monitored_commands[0][0].startswith(_bin("3.9.9") + " ")
    assert result.metadata["maven_runtime"]["executable"] == _bin("3.9.9")
    assert result.metadata["maven_runtime"]["version"] == "3.9.9"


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


@pytest.mark.parametrize(
    "pom_range, installed",
    [
        # Maven's exact pin; the default is that version.
        ("[3.9.9]", "3.9.9"),
        # An exact pin of another distribution the harness installs.
        ("[3.9.11]", "3.9.11"),
        # Two sets; the default lies in the second.
        ("[3.8.1,3.9.0),(3.9.0,)", "3.9.9"),
        # Two sets that leave out the default.
        ("(,3.9.9),(3.9.9,)", "3.9.16"),
    ],
)
def test_an_exact_pin_or_a_range_of_several_sets_installs_a_maven_inside_it(pom_range, installed):
    orch = NoMavenOrchestrator(pom=_enforcer_pom(pom_range))

    result = _tool(orch, installed_version=installed).execute(
        command="test", working_directory=PROJECT
    )

    assert result.succeeded is True, result.error
    assert orch.maven.downloads == [installed]
    assert orch.ran("apt-get") == []
    assert f"Apache Maven {installed} was installed and made active" in result.output
    assert result.metadata["maven_install"]["requirement"] == pom_range


def test_a_pom_range_the_harness_cannot_read_installs_the_default_and_says_it_was_not_read():
    # Properties on both bounds: the POM's range is not something the
    # harness can check a distribution against, so it is not claimed that
    # no distribution satisfies it.
    orch = NoMavenOrchestrator(pom=_enforcer_pom("[${maven.min},${maven.max})"))

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert result.succeeded is True, result.error
    assert orch.maven.downloads == ["3.9.9"]
    assert orch.ran("apt-get") == []
    assert (
        "the project's pom.xml states the Maven range [${maven.min},${maven.max}), which "
        "this harness cannot read, so the default was installed without checking it"
    ) in result.output
    install = result.metadata["maven_install"]
    assert install["requirement"] is None
    assert install["unread_requirement"] == "[${maven.min},${maven.max})"
    assert "distributions_tried" not in install
