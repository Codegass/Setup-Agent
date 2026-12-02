"""The CI's tested-build commands: what the check of the review fixes left open.

A quoted process-substitution mark handed to a shell through a pipe or a file;
the axis sentence said of steps that pick an environment; one job whose
matrix axes grew the compact copy and the test entry past their bounds; a
directory shown from a placeholder, a subshell or `cd -`; and the analyze
line's counts cut away by its length cap. All fixtures are synthetic.
"""

from __future__ import annotations

import json
import textwrap

import pytest

from sag.tools.internal.ci_test_commands import (
    COMPACT_MAX_BYTES,
    compact_ci_test_commands,
    read_ci_test_commands,
    render_ci_test_commands_entry,
    render_ci_test_commands_survey_line,
)

WF = ".github/workflows/"
REFUSED = "Process substitution is not allowed for security reasons"


def _yaml(text: str) -> str:
    return textwrap.dedent(text).lstrip()


def _read(name, text):
    return read_ci_test_commands({WF + name: text})


def _entry(record):
    return render_ci_test_commands_entry(compact_ci_test_commands(record))


def _size(compact) -> int:
    return len(json.dumps(compact, ensure_ascii=False).encode("utf-8"))


# --- the command check --------------------------------------------------------------


@pytest.fixture
def validate():
    from test_bash_tool_timeout import FakeBashOrchestrator

    from sag.tools.bash import BashTool

    return BashTool(FakeBashOrchestrator())._validate_command


@pytest.mark.parametrize(
    "command",
    [
        # Text that holds a mark, read by a shell from a pipe.
        "echo 'cat <(echo SMUGGLED)' | bash",
        "echo 'cat <(echo SMUGGLED)' | sh",
        "echo 'cat <(echo SMUGGLED)' | env bash",
        "echo 'cat <(echo SMUGGLED)' | bash -s",
        "printf 'cat <(echo SMUGGLED)\\n' | bash",
        "echo 'cat <(echo SMUGGLED)' | xargs -0 bash -c",
        "grep -h '<(' notes.txt | python3",
        "echo 'cat <(echo SMUGGLED)' && bash run.sh",
        # Text that holds a mark, written to a file a shell then reads.
        "echo 'cat <(echo SMUGGLED)' > /tmp/x.sh; bash /tmp/x.sh",
        "echo 'cat <(echo SMUGGLED)' > /tmp/x.sh",
        "echo 'cat <(echo SMUGGLED)' >> run.sh",
        "echo 'cat <(echo SMUGGLED)' &> run.sh",
        # A line continuation inside the mark.
        "cat <\\\n(echo SMUGGLED)",
    ],
)
def test_a_quoted_mark_that_reaches_a_shell_is_refused(validate, command):
    assert validate(command) == (False, REFUSED)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n -E '<(a|b)' pom.xml | head -5 | wc -l",
        "grep -n -E '<(a|b)' pom.xml 2>/dev/null",
        "grep -n -E '<(a|b)' pom.xml 2>&1 | head -5",
        "grep -n -E '<(a|b)' pom.xml || echo none",
    ],
)
def test_a_quoted_mark_read_as_text_through_filters_is_still_allowed(validate, command):
    assert validate(command) == (True, "")


# --- an axis that picks the environment -----------------------------------------------


def _os_axis(extra: str = "", runs_on: str = "${{ matrix.os }}") -> str:
    return _yaml(f"""
        on: push
        jobs:
          build:
            strategy:
              matrix:
                os: [ubuntu-latest, windows-latest]
            runs-on: {runs_on}
            steps:{extra}
              - if: matrix.os == 'ubuntu-latest'
                run: ./mvnw -B verify
              - if: matrix.os == 'windows-latest'
                run: mvnw.cmd -B verify
        """)


def test_steps_picked_by_the_axis_the_runner_is_taken_from_get_no_sentence():
    record = _read("ci.yml", _os_axis())
    (job,) = record["workflows"][0]["jobs"]
    assert "axis_selects_steps" not in job
    entry = "\n".join(_entry(record))
    assert "every value of matrix.os" not in entry
    assert "if matrix.os == 'ubuntu-latest': ./mvnw -B verify" in entry
    assert "if matrix.os == 'windows-latest': mvnw.cmd -B verify" in entry
    assert "selected by" not in render_ci_test_commands_survey_line(compact_ci_test_commands(record))


@pytest.mark.parametrize(
    "extra",
    [
        # A setup action takes its input from the axis.
        "\n              - uses: actions/setup-java@v4\n                with:\n"
        "                  java-version: ${{ matrix.os }}",
        # A step's shell is taken from it.
        "\n              - run: echo hi\n                shell: ${{ matrix.os }}",
    ],
)
def test_steps_picked_by_an_axis_a_setup_input_or_shell_is_taken_from_get_no_sentence(extra):
    record = _read("ci.yml", _os_axis(extra, runs_on="ubuntu-latest"))
    (job,) = record["workflows"][0]["jobs"]
    assert "axis_selects_steps" not in job


def test_steps_picked_by_an_axis_the_environment_is_not_taken_from_keep_the_sentence():
    record = _read("ci.yml", _os_axis(runs_on="ubuntu-latest"))
    (job,) = record["workflows"][0]["jobs"]
    assert job["axis_selects_steps"] == "os"


# --- one job with many axes stays bounded ----------------------------------------------


def _many_axes(steps: int, matrix: bool) -> str:
    values = "[" + ", ".join(f"value-{index:02d}-{'x' * 40}" for index in range(16)) + "]"
    lines = ["on: push", "jobs:", "  t:"]
    if matrix:
        lines += ["    strategy:", "      matrix:", f"        base: &v {values}"]
        lines += [f"        ax{index}: *v" for index in range(steps)]
    lines.append("    steps:")
    for index in range(steps):
        lines += [f"      - if: matrix.ax{index} == 'x'", f"        run: mvn -B verify -Dn={index}"]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("steps", [30, 450])
@pytest.mark.parametrize("matrix", [True, False])
def test_a_job_with_an_axis_per_step_stays_in_the_bounds(steps, matrix):
    record = _read("many.yml", _many_axes(steps, matrix))
    compact = compact_ci_test_commands(record)
    assert _size(compact) <= COMPACT_MAX_BYTES
    (job,) = compact["jobs"]
    assert job["steps_total"] == steps
    entry = _entry(record)
    assert len(entry) <= 12
    assert sum(len(line) for line in entry) <= 2_500
    assert any(f"and {steps - 4} more steps in this job" in line for line in entry)


def test_one_job_past_the_byte_bound_is_made_smaller_and_keeps_its_counts():
    directory = "d" * 80
    long = "./mvnw -B -ntp verify " + "-Dproperty.with.a.long.name=value " * 8
    values = ", ".join(f"value-{index:02d}-{'x' * 40}" for index in range(16))
    steps = "\n".join(
        f"      - if: matrix.a{step} == 'x' && matrix.b{step} == 'y' && github.event_name == 'push'\n"
        f"        working-directory: {directory}\n        run: |\n"
        + "\n".join(f"          {long}{step}{command}" for command in range(6))
        for step in range(4)
    )
    axes = "\n".join(f"        a{step}: [{values}]\n        b{step}: [{values}]" for step in range(4))
    record = _read(
        "big.yml", f"on: push\njobs:\n  t:\n    strategy:\n      matrix:\n{axes}\n    steps:\n{steps}\n"
    )
    compact = compact_ci_test_commands(record)
    assert _size(compact) <= COMPACT_MAX_BYTES
    (job,) = compact["jobs"]
    assert job["steps_total"] == 4 and job["commands_total"] == 24
    assert compact["jobs_total"] == 1 and compact["commands_total"] == 24


def test_an_oversized_compact_copy_handed_back_is_bounded_again():
    record = _read("many.yml", _many_axes(30, True))
    compact = compact_ci_test_commands(record)
    swollen = json.loads(json.dumps(compact))
    swollen["jobs"] = swollen["jobs"] * 40
    again = compact_ci_test_commands(swollen)
    assert _size(again) <= COMPACT_MAX_BYTES
    assert again["jobs_total"] == compact["jobs_total"]


def test_the_fact_sheet_leaves_out_the_ci_key_when_it_alone_passes_the_limit(monkeypatch):
    import sag.project_fact_sheet as sheet_module

    analysis = {
        "build_system": "Maven",
        "documentation": {"build_commands": ["mvn verify"], "test_commands": ["mvn test"]},
    }
    without = sheet_module.project_fact_sheet_metadata(analysis)
    record = _read("many.yml", _many_axes(30, True))
    monkeypatch.setattr(
        sheet_module, "_METADATA_LIMIT", len(json.dumps(without).encode("utf-8")) + 200
    )

    sheet = sheet_module.project_fact_sheet_metadata({**analysis, "ci_test_commands": record})
    assert "fact_sheet_truncated" not in sheet
    assert "ci_test_commands" not in sheet
    assert sheet["documentation"] == without["documentation"]


# --- the directory a command runs in ----------------------------------------------------


def _commands(script: str, working_directory: str = "") -> list:
    step = f"      - run: |\n" + "".join(f"          {line}\n" for line in script.splitlines())
    if working_directory:
        step = f"      - working-directory: {working_directory}\n        run: |\n" + "".join(
            f"          {line}\n" for line in script.splitlines()
        )
    record = _read("d.yml", f"on: push\njobs:\n  t:\n    steps:\n{step}")
    (job,) = record["workflows"][0]["jobs"]
    return [command for step in job["steps"] for command in step["commands"]], record


def test_a_cd_to_an_expression_is_shown_as_written():
    commands, record = _commands("cd ${{ matrix.module }}\nmvn -B verify")
    assert commands == [{"command": "mvn -B verify", "in": "${{ matrix.module }}"}]
    assert not any("SAG_ACTIONS_EXPRESSION" in line for line in _entry(record))


def test_a_cd_inside_a_subshell_ends_with_it():
    commands, _record = _commands("(cd docs && mvn -B site)\nmvn -B verify")
    assert commands == [
        {"command": "mvn -B site", "in": "docs"},
        {"command": "mvn -B verify"},
    ]


@pytest.mark.parametrize(
    "script",
    [
        "cd sub\nmvn -B test\ncd -\nmvn -B verify",
        "pushd sub\nmvn -B test\npopd\nmvn -B verify",
    ],
)
def test_a_directory_change_sag_does_not_follow_is_said(script):
    commands, record = _commands(script)
    assert commands[-1] == {"command": "mvn -B verify", "in": "a directory SAG did not follow"}
    assert "then in a directory SAG did not follow: mvn -B verify" in "\n".join(_entry(record))


def test_an_absolute_cd_after_one_sag_does_not_follow_is_read_again():
    commands, _record = _commands("cd -\ncd /work && mvn -B verify")
    assert commands == [{"command": "mvn -B verify", "in": "/work"}]


def test_an_expression_base_directory_is_kept_and_appended_to():
    commands, _record = _commands("cd sub\nmvn -B verify", working_directory="${{ matrix.dir }}")
    assert commands == [{"command": "mvn -B verify", "in": "${{ matrix.dir }}/sub"}]


# --- the analyze line keeps its counts under the brief's cap ---------------------------


def test_the_counts_survive_the_brief_cap_beside_a_named_axis_job():
    from sag.agent.survey_brief import render_survey_brief

    integration = _yaml("""
        on:
          push:
          pull_request:
          workflow_dispatch:
        jobs:
          integration-test:
            strategy:
              matrix:
                it_suite: [cluster, standalone]
            steps:
              - if: matrix.it_suite == 'cluster'
                run: ./mvnw -B verify -P with-integration-tests,cluster-it
              - if: matrix.it_suite == 'standalone'
                run: ./mvnw -B verify -P with-integration-tests,standalone-it
          dynamic:
            steps:
              - run: ${{ matrix.command }}
          shared:
            uses: an-organisation/shared-workflows/.github/workflows/build.yml@main
        """)
    record = read_ci_test_commands(
        {WF + "integration-tests.yml": integration, WF + "broken-workflow.yml": "on: [push\n"}
    )
    compact = compact_ci_test_commands(record)
    summary = {
        "survey_facts": {
            "documentation": {"test_commands": ["./mvnw -B test"]},
            "ci_test_commands": compact,
        }
    }
    (line,) = [
        line for line in render_survey_brief(summary) if line.startswith("Survey: CI test commands")
    ]
    assert len(line) <= 300
    assert "1 command or step could not be read" in line
    assert "1 workflow could not be read" in line
    assert "1 call to reusable workflows or actions not followed" in line
