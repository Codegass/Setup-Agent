"""A wrapper pin with no exact distribution gets the nearest installable Maven
of its line that is not below it.

dev3 (check-dev3/maven.md F2, F3): httpcomponents-client pinned 3.9.14 and
iotdb 3.9.12 in their wrappers; the tool installed the default 3.9.9, below
both pins, though 3.9.16 is installable. struts-examples pinned 3.9.5, got
3.9.9, and the sentence read as if 3.9.5 were what was installed.
"""

from __future__ import annotations

import pytest
from test_maven_tool_installs_the_provision_maven import (
    PROJECT,
    NoMavenOrchestrator,
    _enforcer_pom,
    _tool,
)

from sag.tools.internal.maven_versions import (
    MAVEN_PROVISION_VERSION,
    installable_maven_distributions,
    maven_version_tuple,
)

pytestmark = pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")


def _wrapper(version):
    return (
        "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/"
        f"apache-maven/{version}/apache-maven-{version}-bin.zip\n"
    )


def _expected(pin, admits=lambda version: True):
    """From today's map: the lowest installable of the pin's line not below it."""
    line = maven_version_tuple(pin)[:2]
    candidates = sorted(
        (
            version
            for version in installable_maven_distributions()
            if maven_version_tuple(version)[:2] == line
            and maven_version_tuple(version) >= maven_version_tuple(pin)
            and admits(version)
        ),
        key=maven_version_tuple,
    )
    return candidates[0] if candidates else None


def _run(pin, *, pom=None):
    expected = _expected(pin) or MAVEN_PROVISION_VERSION
    orch = NoMavenOrchestrator(wrapper="EXECUTABLE", properties=_wrapper(pin), pom=pom)
    return orch, _tool(orch, installed_version=expected), expected


@pytest.mark.parametrize("pin", ["3.9.12", "3.9.14"])
def test_a_pin_without_its_distribution_installs_the_nearest_release_not_below_it(pin):
    expected = _expected(pin)
    assert expected == "3.9.16"  # today's map; the assertion above is the rule
    orch, tool, _ = _run(pin)

    result = tool.execute(command="test", working_directory=PROJECT, use_wrapper=False)

    assert result.succeeded is True
    assert orch.maven.downloads == [expected]
    assert f"Apache Maven {expected} was installed and made active" in result.output
    assert (
        f"the project's Maven wrapper names {pin}, which this harness does not install, "
        "so the nearest 3.9 release not below it was installed"
    ) in result.output
    assert result.metadata["maven_install"]["maven_version_floor"] == expected


def test_a_pin_below_the_line_default_names_what_was_installed_not_the_pin():
    pin = "3.9.5"
    expected = _expected(pin)
    orch, tool, _ = _run(pin)

    result = tool.execute(command="test", working_directory=PROJECT, use_wrapper=False)

    assert orch.maven.downloads == [expected]
    assert f"Apache Maven {expected} was installed and made active" in result.output
    assert f"{pin} is the version the project's Maven wrapper names" not in result.output
    assert (
        f"the project's Maven wrapper names {pin}, which this harness does not install, "
        "so the nearest 3.9 release not below it was installed"
    ) in result.output


def test_a_pin_above_every_release_of_its_line_gets_the_default_and_says_so():
    newest = max(
        (v for v in installable_maven_distributions() if v.startswith("3.9.")),
        key=maven_version_tuple,
    )
    pin = "3.9." + str(maven_version_tuple(newest)[2] + 1)
    assert _expected(pin) is None
    orch, tool, _ = _run(pin)

    result = tool.execute(command="test", working_directory=PROJECT, use_wrapper=False)

    assert orch.maven.downloads == [MAVEN_PROVISION_VERSION]
    assert (
        f"the project's Maven wrapper names {pin}, and this harness installs no 3.9 "
        "release that is not below it, so the default was installed"
    ) in result.output


def test_a_pom_range_that_excludes_the_nearest_release_moves_to_the_next():
    pin, pom_range = "3.9.5", "[3.9.10,)"
    first = _expected(pin)
    expected = _expected(pin, lambda v: maven_version_tuple(v) >= (3, 9, 10))
    assert first != expected and expected is not None
    orch = NoMavenOrchestrator(
        wrapper="EXECUTABLE", properties=_wrapper(pin), pom=_enforcer_pom(pom_range)
    )

    result = _tool(orch, installed_version=expected).execute(
        command="test", working_directory=PROJECT, use_wrapper=False
    )

    assert orch.maven.downloads == [expected]
    assert f"Apache Maven {expected} was installed and made active" in result.output
    assert f"the project's Maven wrapper names {pin}" in result.output


@pytest.mark.parametrize("pin", ["3.9.11", "3.9.9"])
def test_an_exact_installable_pin_is_unchanged(pin):
    orch = NoMavenOrchestrator(wrapper="EXECUTABLE", properties=_wrapper(pin))

    result = _tool(orch, installed_version=pin).execute(
        command="test", working_directory=PROJECT, use_wrapper=False
    )

    assert orch.maven.downloads == [pin]
    assert f"{pin} is the version the project's Maven wrapper names" in result.output


def test_no_pin_is_unchanged():
    orch = NoMavenOrchestrator()

    result = _tool(orch).execute(command="test", working_directory=PROJECT)

    assert orch.maven.downloads == [MAVEN_PROVISION_VERSION]
    assert "Maven wrapper names" not in result.output
