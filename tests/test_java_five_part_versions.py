"""A Java version with five numeric parts is a version, not an unknown.

JEP 322 lets a version string carry any number of numeric elements, and
Ubuntu 24.04's openjdk-17-jdk moved to `17.0.21.0.3`. The parser accepted at
most four, so the provisioned JDK 17 could never satisfy `[17,)`: env register
refused it with ENV_RUNTIME_REQUIREMENT_MISMATCH and every Maven call ran on
the image's PATH Java 8 (benchmark regression 2026-11-10, commons-csv r2/r3).
"""

import pytest

from sag.tools.internal.java_versions import (
    _java_version_tuple,
    java_constraint_matches,
    java_requirement_candidate,
    java_requirements_range,
)
from sag.tools.internal.toolchain_manager import ToolchainManager, ToolVersionRequirement

UBUNTU_JDK17 = "17.0.21.0.3"


@pytest.mark.parametrize("constraint", ["[17,)", "[17,18)", "[17.0.21.0.3]", "17"])
def test_five_part_version_satisfies_constraints_that_contain_it(constraint):
    assert java_constraint_matches(constraint, UBUNTU_JDK17) is True


@pytest.mark.parametrize(
    "constraint",
    ["[18,)", "[11,17)", "[17.0.21.0.4]", "[17.0.21]", "(,17.0.21.0.3)", "(17.0.21.0.3,)"],
)
def test_five_part_version_fails_constraints_that_exclude_it(constraint):
    # The fifth part counts: 17.0.21.0.3 is neither 17.0.21 nor 17.0.21.0.4.
    assert java_constraint_matches(constraint, UBUNTU_JDK17) is False


@pytest.mark.parametrize(
    "constraint, version, expected",
    [
        ("[17.0.21]", "17.0.21.0.0", True),
        ("[17.0.21.0.0]", "17.0.21", True),
        ("(,17.0.21]", "17.0.21.0.0", True),
        ("(17.0.21,)", "17.0.21.0.0", False),
        ("[17.0.21.0.3,)", "17.0.21.0.3.0", True),
        ("(17.0.21.0.3,)", "17.0.21.0.3.0", False),
    ],
)
def test_trailing_zero_parts_spell_the_same_version(constraint, version, expected):
    # Different lengths compare as versions, not by Python's tuple-length rule.
    assert java_constraint_matches(constraint, version) is expected


@pytest.mark.parametrize(
    "version",
    [
        "17.0.21.0.3+1",
        "17.0.21.0.3+1-1-24.04.1-Ubuntu",
        "17.0.21.0.3-ea",
        "17.0.21.0.3.",
        "${java.version}",
    ],
)
def test_qualified_five_part_versions_stay_unknown(version):
    assert java_constraint_matches("[17,)", version) is None


def test_requirement_range_contains_a_five_part_runtime():
    # The pre-flight and the physical validator check the active runtime this way.
    bound = java_requirements_range(
        {"runtime": [{"constraint": "[17,)"}], "compiler_release": "17"}, observed_major="17"
    )
    actual = _java_version_tuple(UBUNTU_JDK17)

    assert bound is not None
    assert actual is not None
    assert bound.contains(actual)


def test_active_five_part_runtime_is_the_candidate_when_it_satisfies():
    requirements = {"runtime": [{"constraint": "[17,)"}], "unresolved": ["pom.xml:profile"]}

    assert java_requirement_candidate(requirements, active_version=UBUNTU_JDK17) == "17"


@pytest.mark.parametrize(
    "raw", ["[17,)", "[17,18)", "[17.0.21.0.3]", "17", "17.0.21.0.3", ">=17"]
)
def test_registration_accepts_the_five_part_ubuntu_jdk(raw):
    requirement = ToolVersionRequirement.from_raw(raw)

    assert ToolchainManager(None).matches_requirement(UBUNTU_JDK17, requirement, tool="java")


@pytest.mark.parametrize("raw", ["[17.0.21.0.4]", "17.0.21.0.4", "[18,)"])
def test_registration_refuses_a_five_part_jdk_outside_the_requirement(raw):
    requirement = ToolVersionRequirement.from_raw(raw)

    assert not ToolchainManager(None).matches_requirement(
        UBUNTU_JDK17, requirement, tool="java"
    )
