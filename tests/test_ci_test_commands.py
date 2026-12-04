"""The CI's tested-build commands, read from the workflow files as surveyed facts.

What the worker learned about the CI's commands in one phase did not reach the
phase that picks the test command, and the survey recorded no CI command at
all: in one attempt the worker read a job whose test run is two steps, each
guarded by one value of a matrix axis, took one of them as "the" test
command, and by the time it issued it the guards were out of its window. The
survey now records, per workflow file, each tested-build job's commands with
their guards and the matrix axis that selects them, and says so in one general
sentence. All fixtures are synthetic.
"""

from __future__ import annotations

import textwrap

from sag.tools.internal.ci_test_commands import (
    STATE_NONE_FOUND,
    STATE_RECORDED,
    STATE_UNREADABLE,
    compact_ci_test_commands,
    read_ci_test_commands,
    render_ci_test_commands_entry,
    render_ci_test_commands_survey_line,
)

WF = ".github/workflows/"


def _yaml(text: str) -> str:
    return textwrap.dedent(text).lstrip()


def _read(files, skipped=()):
    return read_ci_test_commands(files, skipped)


def _workflow(record, name):
    (entry,) = [entry for entry in record["workflows"] if entry["file"] == WF + name]
    return entry


ONE_STEP = _yaml(
    """
    on: [push, pull_request]
    jobs:
      build:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@v4
          - run: mvn -B verify
    """
)

TWO_LEGS = _yaml(
    """
    on:
      push:
      pull_request:
    jobs:
      tests:
        strategy:
          matrix:
            part: [first, second]
        steps:
          - uses: actions/checkout@v4
          - name: First part
            if: ${{ matrix.part == 'first' }}
            run: mvn clean verify -pl core -am
          - name: Second part
            if: ${{ matrix.part == 'second' }}
            run: |
              mvn clean install -DskipTests
              mvn clean test -Dsome.module.skip=true
    """
)


def test_a_job_with_one_tested_build_step_is_recorded_with_its_command():
    record = _read({WF + "ci.yml": ONE_STEP})

    entry = _workflow(record, "ci.yml")
    assert entry["state"] == STATE_RECORDED
    assert entry["triggers"] == ["push", "pull_request"]
    assert entry["jobs"] == [{"job": "build", "steps": [{"commands": [{"command": "mvn -B verify"}]}]}]


def test_two_steps_selected_by_one_axis_are_both_listed_with_the_general_sentence():
    record = _read({WF + "tests.yml": TWO_LEGS})

    (job,) = _workflow(record, "tests.yml")["jobs"]
    assert job["axis_selects_steps"] == "part"
    assert [step["if"] for step in job["steps"]] == [
        "${{ matrix.part == 'first' }}",
        "${{ matrix.part == 'second' }}",
    ]
    assert [[c["command"] for c in step["commands"]] for step in job["steps"]] == [
        ["mvn clean verify -pl core -am"],
        ["mvn clean install -DskipTests", "mvn clean test -Dsome.module.skip=true"],
    ]
    assert all(step["axis"] == "part" for step in job["steps"])
    # The axis's values are held once, on the job.
    assert job["axes"] == {"part": {"values": ["first", "second"]}}

    lines = render_ci_test_commands_entry(compact_ci_test_commands(record))
    assert lines == [
        "Survey: CI test commands on record (facts read from the CI files, not a choice of "
        "command), most relevant first:",
        "Survey: - job tests in .github/workflows/tests.yml (on push, pull_request):",
        "Survey:   if ${{ matrix.part == 'first' }}: mvn clean verify -pl core -am",
        "Survey:   if ${{ matrix.part == 'second' }}: mvn clean install -DskipTests; then "
        "mvn clean test -Dsome.module.skip=true",
        "Survey:   In CI every value of matrix.part (first, second) runs, so this job's test "
        "run is all of its steps guarded by matrix.part together, not any one of them.",
    ]


def test_a_step_whose_command_carries_a_skip_option_is_listed_as_written():
    # A POM can read such an option its own way: whether that step's tests run
    # is not decided here, so it is listed beside the other leg, not dropped.
    text = _yaml(
        """
        on: push
        jobs:
          tests:
            strategy:
              matrix:
                part: [a, b]
            steps:
              - if: matrix.part == 'a'
                run: mvn integration-test -pl core -DskipTests -Dcore.only=true
              - if: matrix.part == 'b'
                run: mvn test
        """
    )
    (job,) = _workflow(_read({WF + "t.yml": text}), "t.yml")["jobs"]
    assert [step["commands"][0]["command"] for step in job["steps"]] == [
        "mvn integration-test -pl core -DskipTests -Dcore.only=true",
        "mvn test",
    ]
    assert job["axis_selects_steps"] == "part"


def test_a_guard_on_a_non_matrix_expression_is_listed_without_the_axis_sentence():
    text = _yaml(
        """
        on: pull_request
        jobs:
          build:
            steps:
              - if: runner.os == 'Linux'
                run: ./mvnw verify
              - if: github.event_name == 'push'
                run: ./mvnw -B deploy
        """
    )
    record = _read({WF + "b.yml": text})
    (job,) = _workflow(record, "b.yml")["jobs"]
    assert [step["if"] for step in job["steps"]] == [
        "runner.os == 'Linux'",
        "github.event_name == 'push'",
    ]
    assert "axis_selects_steps" not in job
    assert not any("axis" in step for step in job["steps"])
    lines = render_ci_test_commands_entry(compact_ci_test_commands(record))
    assert "Survey:   if runner.os == 'Linux': ./mvnw verify" in lines
    assert not any("every value" in line for line in lines)


def test_include_adds_a_value_and_exclude_removes_one():
    text = _yaml(
        """
        on: push
        jobs:
          t:
            strategy:
              matrix:
                part: [a, b, c]
                include:
                  - part: d
                exclude:
                  - part: b
            steps:
              - if: matrix.part == 'a'
                run: mvn test
              - if: matrix.part != 'a'
                run: mvn verify
        """
    )
    (job,) = _workflow(_read({WF + "t.yml": text}), "t.yml")["jobs"]
    assert job["axes"]["part"]["values"] == ["a", "c", "d"]


def test_an_axis_from_an_expression_sag_does_not_resolve_says_so_and_nothing_more():
    text = _yaml(
        """
        on: push
        jobs:
          t:
            strategy:
              matrix: ${{ fromJson(needs.plan.outputs.matrix) }}
            steps:
              - if: matrix.part == 'a'
                run: mvn test
              - if: matrix.part == 'b'
                run: mvn verify
        """
    )
    record = _read({WF + "t.yml": text})
    (job,) = _workflow(record, "t.yml")["jobs"]
    assert job["axes"] == {"part": {"unread": "the matrix is not a literal mapping"}}
    lines = render_ci_test_commands_entry(compact_ci_test_commands(record))
    assert "Survey:   if matrix.part == 'a': mvn test" in lines
    assert (
        "Survey:   (the values of matrix.part were not read: the matrix is not a literal "
        "mapping)"
    ) in lines
    # Whether every value of the axis selects one of these steps is not read, so
    # the sentence about the axis is not said.
    assert "axis_selects_steps" not in job
    assert not any("every value" in line for line in lines)


def test_a_command_that_is_an_expression_makes_the_workflow_unreadable_not_none():
    text = _yaml(
        """
        on: push
        jobs:
          t:
            steps:
              - run: ${{ matrix.command }}
        """
    )
    entry = _workflow(_read({WF + "t.yml": text}), "t.yml")
    assert entry["state"] == STATE_UNREADABLE
    assert entry["reason"].startswith("job t: a command is an expression SAG does not resolve")


def test_a_reusable_workflow_and_an_unread_composite_action_are_named_as_not_followed():
    text = _yaml(
        """
        on: push
        jobs:
          call:
            uses: some-org/shared/.github/workflows/build.yml@v1
          local:
            steps:
              - uses: ./.github/actions/build-it
              - run: mvn verify
        """
    )
    record = _read({WF + "w.yml": text})
    entry = _workflow(record, "w.yml")
    assert entry["not_followed"] == [
        "job call: reusable workflow some-org/shared/.github/workflows/build.yml@v1",
        "job local: local action build-it (not read)",
    ]
    lines = render_ci_test_commands_entry(compact_ci_test_commands(record))
    assert lines[-1].startswith(
        "Survey: 2 calls not followed (.github/workflows/w.yml job call: reusable workflow "
        "some-org/shared/.github/workflows/build.yml@v1"
    )


def test_a_composite_action_it_can_read_is_followed_one_level():
    action = _yaml(
        """
        runs:
          using: composite
          steps:
            - shell: bash
              if: inputs.full == 'true'
              run: mvn -B verify
        """
    )
    workflow = _yaml(
        """
        on: push
        jobs:
          t:
            steps:
              - uses: ./.github/actions/build-it
                if: github.event_name == 'push'
        """
    )
    record = _read({WF + "t.yml": workflow, ".github/actions/build-it/action.yml": action})
    (job,) = _workflow(record, "t.yml")["jobs"]
    assert job["steps"] == [
        {
            "commands": [{"command": "mvn -B verify"}],
            "if": "(github.event_name == 'push') and (inputs.full == 'true')",
        }
    ]


def test_an_unparsable_file_could_not_be_read_and_never_reads_as_none():
    record = _read({WF + "bad.yml": "jobs: [unclosed", WF + "ok.yml": ONE_STEP})
    bad = _workflow(record, "bad.yml")
    assert bad["state"] == STATE_UNREADABLE
    assert bad["reason"].startswith("its YAML could not be parsed")
    compact = compact_ci_test_commands(record)
    assert compact["workflow_states"] == {"recorded": 1, "none_found": 0, "unreadable": 1}
    assert render_ci_test_commands_entry(compact)[-1].startswith(
        "Survey: 1 workflow could not be read (.github/workflows/bad.yml: its YAML could not be"
    )

    only_bad = compact_ci_test_commands(_read({WF + "bad.yml": "jobs: [unclosed"}))
    assert render_ci_test_commands_entry(only_bad)[0].startswith(
        "Survey: CI test commands: none on record; 1 workflow could not be read"
    )
    assert render_ci_test_commands_survey_line(only_bad) == (
        "Survey: CI test commands: none on record; 1 workflow could not be read"
    )


def test_a_file_past_a_bound_the_survey_did_not_fetch_could_not_be_read():
    record = _read({}, skipped=[WF + "huge.yml: larger than 200000 bytes"])
    assert record["workflows"] == [
        {"file": WF + "huge.yml", "state": STATE_UNREADABLE, "reason": "larger than 200000 bytes"}
    ]


def test_a_workflow_read_with_no_tested_build_is_none_found():
    text = _yaml(
        """
        on: push
        jobs:
          lint:
            steps:
              - run: mvn -B spotless:check
              - run: mvn -B package -DskipTests
        """
    )
    record = _read({WF + "lint.yml": text})
    assert _workflow(record, "lint.yml")["state"] == STATE_NONE_FOUND
    compact = compact_ci_test_commands(record)
    assert render_ci_test_commands_entry(compact) == [
        "Survey: CI test commands: none on record; 1 workflow was read with none found."
    ]
    assert render_ci_test_commands_survey_line(compact) == (
        "Survey: CI test commands: none found in 1 workflow"
    )


def test_workflows_run_on_a_push_or_a_pull_request_come_first():
    nightly = _yaml(
        """
        on:
          schedule:
            - cron: '0 0 * * *'
        jobs:
          nightly:
            steps:
              - run: mvn verify -Pnightly
        """
    )
    record = _read({WF + "a-nightly.yml": nightly, WF + "z-ci.yml": ONE_STEP})
    compact = compact_ci_test_commands(record)
    assert [job["file"] for job in compact["jobs"]] == [WF + "z-ci.yml", WF + "a-nightly.yml"]
    assert compact["jobs"][1]["triggers"] == ["schedule"]


def test_caps_cut_long_commands_and_say_how_many_more_there_are():
    long_command = "mvn verify " + " ".join(f"-Dprop{index}=value{index}" for index in range(40))
    jobs = "\n".join(
        f"  job{index}:\n    steps:\n      - run: {long_command if index == 0 else 'mvn test'}"
        for index in range(6)
    )
    record = _read({WF + "many.yml": f"on: push\njobs:\n{jobs}\n"})
    first = _workflow(record, "many.yml")["jobs"][0]["steps"][0]["commands"][0]
    assert first["cut"] is True and first["command"].endswith(" …")
    assert len(first["command"]) <= 200

    lines = render_ci_test_commands_entry(compact_ci_test_commands(record))
    assert lines[2].endswith(" …") and len(lines[2]) < 160
    assert lines[-1] == "Survey: 4 more jobs with 4 commands on record, not shown."


def test_a_code_scanning_job_is_not_a_tested_build():
    text = _yaml(
        """
        on: push
        jobs:
          analyze:
            steps:
              - uses: github/codeql-action/init@v3
              - run: mvn clean test
        """
    )
    assert _workflow(_read({WF + "codeql.yml": text}), "codeql.yml")["state"] == STATE_NONE_FOUND


def test_the_analyze_line_counts_and_names_an_axis_selected_job():
    compact = compact_ci_test_commands(_read({WF + "tests.yml": TWO_LEGS, WF + "ci.yml": ONE_STEP}))
    assert render_ci_test_commands_survey_line(compact) == (
        "Survey: CI test commands on record: 4 commands in 2 jobs of 2 workflows; job tests in "
        ".github/workflows/tests.yml (on push, pull_request) runs 2 steps selected by "
        "matrix.part, and in CI every value runs, so its test run is all of them together"
    )


def test_no_workflow_files_give_no_record_and_no_lines():
    assert compact_ci_test_commands(_read({})) is None
    assert render_ci_test_commands_entry(None) == []
    assert render_ci_test_commands_survey_line(None) == ""


def test_ci_launcher_families_are_scoped_by_recorded_directory():
    from sag.tools.internal.ci_test_commands import ci_launcher_families

    record = _read(
        {
            WF + "maven.yml": ONE_STEP,
            WF + "wrappers.yml": _yaml(
                """
                jobs:
                  tests:
                    steps:
                      - run: ./mvnw test
                        working-directory: ./
                      - run: ./gradlew test
                        working-directory: sub
                """
            ),
            WF + "unreadable.yml": None,
        }
    )
    assert ci_launcher_families(record) == {".": {"maven"}, "sub": {"gradle"}}

    record["workflows"].append(
        _workflow(
            _read({WF + "gradle.yml": ONE_STEP.replace("mvn -B verify", "./gradlew test")}),
            "gradle.yml",
        )
    )
    assert ci_launcher_families(record)["."] == {"maven", "gradle"}
    assert ci_launcher_families(_read({WF + "unreadable.yml": None})) == {}


def test_ci_launcher_families_preserves_symbolic_and_unfollowed_directories():
    from sag.tools.internal.ci_test_commands import UNFOLLOWED_DIRECTORY, ci_launcher_families

    record = _read(
        {
            WF + "paths.yml": _yaml(
                """
                jobs:
                  tests:
                    steps:
                      - run: ./gradlew test
                        working-directory: ./${{ matrix.directory }}/
                      - run: cd - && mvn test
                """
            )
        }
    )
    assert ci_launcher_families(record) == {
        "./${{ matrix.directory }}/": {"gradle"},
        UNFOLLOWED_DIRECTORY: {"maven"},
    }
