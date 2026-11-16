"""A documented `Java 1.N` is Java N.

logging-flume in the smoke of 2026-11-16: the README's "Java 1.8" was read as
major 1, and the java line every intro carries said "documented requirement:
Java 1". Java's old version scheme spells major N as `1.N`; that is the major
the documented requirement names.
"""

from __future__ import annotations

import pytest

from sag.agent.physical_survey import analyze_documentation
from sag.agent.survey_brief import render_java_survey_line


class _ReadmeOrch:
    def __init__(self, readme):
        self.readme = readme

    def execute_command(self, command, **kwargs):
        if command == "cat /workspace/proj/README.md":
            return {"success": True, "exit_code": 0, "output": self.readme}
        return {"success": False, "exit_code": 1, "output": ""}


def _documented(readme):
    return analyze_documentation(_ReadmeOrch(readme), "/workspace/proj")["java_version_requirement"]


@pytest.mark.parametrize(
    "readme, major",
    [
        # logging-flume's README, lines 66-68, as the smoke's bash answer showed them.
        ("## Building\n\n* Oracle Java JDK 1.8\n* Apache Maven 3.x\n", "8"),
        ("Compiling Flume requires Java 1.8 or later.", "8"),
        ("Building requires JDK 1.7.", "7"),
        ("Requires Java 8 to build.", "8"),
        ("Requires Java 11 to build.", "11"),
        ("You need Java 17+ to build this project.", "17"),
        ("Builds on JDK 17 through 21.", "17"),
        ("Set java.version to 1.8 in your settings.", "8"),
        ("Java 1.8.0_292 is known to work.", "8"),
    ],
)
def test_the_documented_requirement_is_the_major(readme, major):
    assert _documented(readme) == major


def test_no_documented_java_states_none():
    assert _documented("Build it with Maven.") is None


def test_the_java_line_for_a_readme_saying_java_1_8_says_java_8():
    facts = {
        "java_version": "17",
        "java_version_basis": "ci-workflow",
        "java_declared": "no Java version",
        "ci_java_versions": ["17"],
        "ci_java_version_files": [".github/workflows/build.yaml"],
        "documentation": {
            "java_version_requirement": _documented("Compiling Flume requires Java 1.8 or later.")
        },
    }
    line = render_java_survey_line(facts)
    assert "documented requirement: Java 8" in line
    assert "Java 1;" not in line and not line.endswith("Java 1")
