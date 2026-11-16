"""The JDK SAG chooses: the newest LTS the project's CI builds and tests on.

When the CI names none, the version file, then the newest LTS the declared
range (and the declared compiler level) allows. The repair path, which turns a
floor a build tool printed into a retry's JDK, keeps the lowest step.
"""

from __future__ import annotations

import pytest

from sag.tools.internal.java_versions import (
    LTS_JAVA_MAJORS,
    choose_java_major,
    java_requirement_candidate,
)


def _req(*, release=None, runtime=(), unresolved=(), toolchain=False, ci=None, version_file=None):
    requirements = {
        "runtime": [
            {"constraint": value, "source": "pom.xml:requireJavaVersion"} for value in runtime
        ],
        "compiler_release": release,
        "compiler_source": "pom.xml:maven.compiler.release" if release else None,
        "compiler_toolchain": toolchain,
        "unresolved": list(unresolved),
    }
    if ci is not None:
        requirements["ci_java_majors"] = [str(major) for major in ci]
    if version_file is not None:
        requirements["java_version_file_major"] = str(version_file)
    return requirements


def test_the_lts_list_is_one_fixed_constant():
    assert LTS_JAVA_MAJORS == (8, 11, 17, 21, 25)


@pytest.mark.parametrize(
    "requirements, active, major, basis",
    [
        # 1. The active JDK has no say: with JDK 17 active the choice is the
        # CI's newest LTS. (Until 2026-11-15 an active JDK inside the range
        # was kept; the choice is now the JDK the build is held on.)
        (_req(release="8", ci=[8, 11, 17, 21, 25, 26]), "17.0.9", "25", "ci-workflow"),
        # 2. The newest LTS the CI builds and tests on, inside the range.
        (_req(release="8", ci=[8, 11, 17, 21, 25, 26]), None, "25", "ci-workflow"),
        (_req(release="8", ci=[17, 21, 24]), None, "21", "ci-workflow"),
        (_req(release="8", ci=[24]), None, "24", "ci-workflow"),
        (_req(runtime=["[17,26)"], ci=[11, 17, 21, 25]), None, "25", "ci-workflow"),
        # CI majors all below the range: fall through to the range rule.
        (_req(runtime=["[17,)"], ci=[8, 11]), None, "25", "newest-lts-in-range"),
        # Unresolved declarations: every CI major counts; without CI, no choice.
        (
            _req(release="8", unresolved=["profile_activation:x"], ci=[11, 17]),
            None,
            "17",
            "ci-workflow",
        ),
        (_req(release="8", unresolved=["profile_activation:x"]), None, None, None),
        # 4. No CI: the newest LTS the range and the compiler level allow.
        (_req(release="8"), None, "25", "newest-lts-in-range"),
        (_req(release="7"), None, "17", "newest-lts-in-range"),
        (_req(release="6"), None, "11", "newest-lts-in-range"),
        (_req(release="5"), None, "8", "newest-lts-in-range"),
        (_req(runtime=["[22,24)"]), None, "22", "lowest-in-range"),
        # Nothing declared.
        (_req(), None, None, None),
        (_req(ci=[17, 21]), None, "21", "ci-workflow"),
        # 3. The version file, when the CI names nothing.
        (_req(runtime=["[17,)"], version_file=21), None, "21", "version-file"),
        (_req(runtime=["[17,)"], version_file=11), None, "25", "newest-lts-in-range"),
        # An upper bound inside a major: a current patch of that major lies
        # outside the range, so the major is no candidate.
        (_req(runtime=["[17,21.0.3)"], ci=[21]), None, "17", "newest-lts-in-range"),
        (_req(runtime=["[17,21.0.3)"]), None, "17", "newest-lts-in-range"),
        (_req(runtime=["[17,21]"], ci=[17, 21]), None, "17", "ci-workflow"),
        (_req(runtime=["[17,21.0.3)"], version_file=21), None, "17", "newest-lts-in-range"),
        # Only that major is allowed at all: the lowest version in it, as today.
        (_req(runtime=["[21.0.1,21.0.5)"]), None, "21", "lowest-in-range"),
    ],
)
def test_choice_table(requirements, active, major, basis):
    # `active` is the JDK active when the choice is made; the rule never reads it.
    del active
    choice = choose_java_major(requirements)
    assert (choice.major, choice.basis) == (major, basis)
    if basis is not None:
        assert choice.reason


def test_ci_majors_can_be_passed_directly():
    choice = choose_java_major(_req(release="8"), ci_majors=[11, 17], version_file_major=None)
    assert (choice.major, choice.basis) == ("17", "ci-workflow")


def test_an_independent_compiler_toolchain_puts_no_javac_cap_on_the_maven_jvm():
    choice = choose_java_major(_req(release="6", runtime=["[11,)"], toolchain=True))
    assert choice.major == "25"


def test_an_empty_range_is_no_choice():
    assert choose_java_major(_req(runtime=["[11]", "[17,)"], ci=[17])).major is None


def test_a_range_with_only_an_upper_bound_keeps_todays_choice():
    choice = choose_java_major(_req(runtime=["(,11]"]))
    assert (choice.major, choice.basis) == ("11", "upper-bound")


def test_the_repair_path_function_still_takes_the_lowest_step():
    # classify_java_constraint turns "requires Java 17 or later" into the
    # retry's JDK through java_requirement_candidate: that stays the floor.
    assert java_requirement_candidate({"runtime": [{"constraint": "[17,)"}]}) == "17"
