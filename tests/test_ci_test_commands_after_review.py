"""The CI's tested-build commands: what the review of the first version found.

Each case below is a shape the first reader got wrong: a workflow that runs no
build reported as one that could not be read; an aliased workflow that held the
survey for minutes; a job left out of every rendering without a word; local
actions and actions from elsewhere dropped silently; a command cut at a quoted
`|` without a mark; a here-document's body listed as a command; the sentence
about a matrix axis said of steps that are alternatives, not parts; a job id
that writes its own lines; the directory a command runs in lost; the compact
copy unbounded. All fixtures are synthetic.
"""

from __future__ import annotations

import json
import textwrap

from sag.tools.internal.ci_test_commands import (
    COMPACT_MAX_BYTES,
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


def _workflow(record, name):
    (entry,) = [entry for entry in record["workflows"] if entry["file"] == WF + name]
    return entry


def _read(name, text, **more):
    return read_ci_test_commands({WF + name: text, **more})


def _entry(record):
    return render_ci_test_commands_entry(compact_ci_test_commands(record))


def _line(record):
    return render_ci_test_commands_survey_line(compact_ci_test_commands(record))


# --- a command is an expression only when its command word is one --------------


def test_an_expression_inside_an_assignment_or_an_argument_is_not_an_expression_command():
    text = _yaml("""
        on: issues
        jobs:
          triage:
            steps:
              - run: |
                  response=$(timeout ${{ vars.TIMEOUT }} curl --silent \\
                    -H "Authorization: ${{ secrets.TOKEN }}" https://example.invalid 2>&1)
                  MSG="Release ${{ github.ref_name }}"
                  VERSION=$(echo ${{ github.ref_name }} | cut -c2-)
                  curl -d '{
                    "text": "x",
                    ${{ toJson(github.event.issue.title) }}
                  }' https://example.invalid
        """)
    entry = _workflow(_read("triage.yml", text), "triage.yml")

    assert entry["state"] == STATE_NONE_FOUND
    assert "unresolved" not in entry


def test_a_command_word_that_is_an_expression_still_makes_the_workflow_unreadable():
    text = _yaml("""
        on: push
        jobs:
          t:
            steps:
              - run: |
                  JAVA_OPTS=-Xmx1g ${{ matrix.tool }} verify
        """)
    entry = _workflow(_read("t.yml", text), "t.yml")
    assert entry["state"] == STATE_UNREADABLE
    assert entry["reason"].startswith("job t: a command is an expression SAG does not resolve")


# --- the reader's work is bounded ----------------------------------------------------


def _aliased(jobs: int, steps: int) -> str:
    lines = ["on: push", "jobs:", "  j0: &job", "    steps:", "      - &step {run: mvn -B verify}"]
    lines += ["      - *step"] * (steps - 1)
    lines += [f"  j{index}: *job" for index in range(1, jobs)]
    return "\n".join(lines) + "\n"


def test_an_aliased_workflow_past_the_job_bound_could_not_be_read_in_full():
    entry = _workflow(_read("a.yml", _aliased(600, 2)), "a.yml")

    assert entry["state"] == STATE_UNREADABLE
    assert entry["reason"] == "it has more than 500 jobs; the rest is not read"
    # What was read before the bound is kept.
    assert entry["jobs"] and entry["jobs_total"] == 500


def test_a_job_past_the_step_bound_could_not_be_read_in_full():
    entry = _workflow(_read("a.yml", _aliased(1, 600)), "a.yml")

    assert entry["state"] == STATE_UNREADABLE
    assert entry["reason"] == "job j0 has more than 500 steps; the rest is not read"


def test_the_step_budget_is_spent_across_files_and_says_so():
    files = {WF + f"w{index}.yml": _aliased(100, 300) for index in range(2)}
    record = read_ci_test_commands(files)

    first, second = record["workflows"]
    assert first["state"] == STATE_UNREADABLE
    assert first["reason"] == (
        "the work bound of 20000 steps for all CI files was reached; the rest is not read"
    )
    assert second["state"] == STATE_UNREADABLE
    assert second["reason"] == first["reason"]
    assert _line(record).endswith("; 2 workflows could not be read")


# --- what was not read is said, never dropped ---------------------------------------

BESIDE_AN_EXPRESSION = _yaml("""
    on: [push, pull_request]
    jobs:
      lint:
        steps:
          - run: ./mvnw -B verify -DskipITs -Pquick
      tests:
        strategy:
          matrix:
            cmd: ["./mvnw -B verify -pl core -am", "./mvnw -B verify -pl web -am"]
        steps:
          - run: ${{ matrix.cmd }}
    """)


def test_a_job_whose_command_is_an_expression_is_said_beside_a_recorded_job():
    record = _read("ci.yml", BESIDE_AN_EXPRESSION)
    compact = compact_ci_test_commands(record)

    assert compact["unresolved_total"] == 1
    assert _entry(record)[-1] == (
        "Survey: 1 command or step could not be read (.github/workflows/ci.yml job tests: a "
        "command is an expression SAG does not resolve (${{ matrix.cm …)."
    )
    assert _line(record) == (
        "Survey: CI test commands on record: 1 command in 1 job of 1 workflow; 1 command or "
        "step could not be read"
    )


def test_every_local_action_it_does_not_read_is_named_as_not_followed():
    text = _yaml("""
        on: push
        jobs:
          t:
            steps:
              - uses: ./.ci/actions/run-tests
              - uses: ./.github/actions/group/maven
              - uses: ./
        """)
    record = _read("t.yml", text)

    assert _workflow(record, "t.yml")["not_followed"] == [
        "job t: local action ./.ci/actions/run-tests (not read)",
        "job t: local action ./.github/actions/group/maven (not read)",
        "job t: local action ./ (not read)",
    ]
    assert _line(record) == (
        "Survey: CI test commands: none found in the steps SAG read in 1 workflow; 3 calls to "
        "reusable workflows or actions not followed, so commands there are not on record"
    )
    assert _entry(record)[0].startswith(
        "Survey: CI test commands: none on record; none found in the steps SAG read in 1 "
        "workflow; 3 calls not followed (.github/workflows/t.yml job t: local action"
    )


ELSEWHERE = _yaml("""
    on: push
    jobs:
      build:
        steps:
          - uses: actions/checkout@v4
          - uses: actions/setup-java@v4
          - uses: some-org/gradle-build-action@v2
            with:
              arguments: build
    """)


def test_an_action_from_elsewhere_is_named_when_nothing_is_on_record():
    record = _read("b.yml", ELSEWHERE)
    entry = _workflow(record, "b.yml")

    # Never GitHub's own actions.
    assert entry["actions_not_read"] == [
        "job build: action some-org/gradle-build-action@v2 (not read)"
    ]
    assert entry["state"] == STATE_NONE_FOUND
    assert _line(record) == (
        "Survey: CI test commands: none found in the steps SAG read in 1 workflow; 1 call to "
        "reusable workflows or actions not followed, so commands there are not on record"
    )


def test_an_action_from_elsewhere_is_not_named_when_commands_are_on_record():
    plain = _yaml("""
        on: push
        jobs:
          plain:
            steps:
              - uses: actions/checkout@v4
              - uses: some-org/setup-thing@v1
              - run: ./gradlew test
        """)
    record = read_ci_test_commands({WF + "b.yml": ELSEWHERE, WF + "c.yml": plain})

    assert "actions_not_read" not in _workflow(record, "c.yml")
    assert "not_followed_total" not in compact_ci_test_commands(record)
    assert _line(record) == "Survey: CI test commands on record: 1 command in 1 job of 1 workflow"


def test_a_script_for_another_shell_is_not_read_for_expression_commands():
    text = _yaml("""
        on: push
        jobs:
          win:
            runs-on: windows-latest
            steps:
              - run: |
                  if ('${{ matrix.version }}' -ne '') { choco install x }
          other:
            steps:
              - shell: pwsh
                run: |
                  if ('${{ matrix.version }}' -ne '') { choco install x }
        """)
    entry = _workflow(_read("w.yml", text), "w.yml")
    assert entry["state"] == STATE_NONE_FOUND
    assert "unresolved" not in entry


def test_the_analyze_line_says_calls_not_followed_when_nothing_is_on_record():
    reusable = _yaml("""
        on: pull_request
        jobs:
          call:
            uses: some-org/shared/.github/workflows/build.yml@v1
        """)
    script = _yaml("""
        on: push
        jobs:
          b:
            steps:
              - run: ./build.sh
        """)
    record = read_ci_test_commands({WF + "a.yml": reusable, WF + "b.yml": script})

    assert _line(record) == (
        "Survey: CI test commands: none found in the steps SAG read in 2 workflows; 1 call to "
        "reusable workflows or actions not followed, so commands there are not on record"
    )


# --- a command as written ------------------------------------------------------------


def test_a_quoted_separator_stays_in_the_command():
    text = _yaml("""
        on: push
        jobs:
          t:
            steps:
              - run: mvn -B verify -Dgroups="fast|slow" -Dfoo='a;b' -Pci
              - run: ./gradlew test --tests "a.B;c.D" -Pfoo && echo done
        """)
    (job,) = _workflow(_read("t.yml", text), "t.yml")["jobs"]

    assert [step["commands"] for step in job["steps"]] == [
        [{"command": "mvn -B verify -Dgroups=\"fast|slow\" -Dfoo='a;b' -Pci"}],
        [{"command": './gradlew test --tests "a.B;c.D" -Pfoo'}],
    ]


def test_a_command_whose_quoting_is_not_closed_is_marked_as_cut():
    text = _yaml("""
        on: push
        jobs:
          t:
            steps:
              - run: mvn -B verify -Dname="unclosed
        """)
    (job,) = _workflow(_read("t.yml", text), "t.yml")["jobs"]
    (command,) = job["steps"][0]["commands"]
    assert command["cut"] is True and command["command"].endswith(" …")


def test_a_here_document_body_is_not_a_command_and_a_comment_is_dropped():
    text = _yaml("""
        on: push
        jobs:
          docs:
            steps:
              - run: |
                  cat > notes.txt <<EOF
                  mvn -B verify -Pnever-run
                  EOF
                  ./build.sh
          tests:
            steps:
              - run: |
                  mvn -B verify # Task 1: run something else
        """)
    entry = _workflow(_read("t.yml", text), "t.yml")
    assert [job["job"] for job in entry["jobs"]] == ["tests"]
    assert entry["jobs"][0]["steps"][0]["commands"] == [{"command": "mvn -B verify"}]


# --- where a command runs, and what may let it fail ---------------------------------


def test_the_directory_a_command_runs_in_is_recorded_and_shown():
    text = _yaml("""
        on: push
        defaults:
          run:
            working-directory: java
        jobs:
          a:
            steps:
              - working-directory: sub/module
                run: mvn -B verify
              - run: mvn -B test
          b:
            defaults:
              run:
                working-directory: samples
            steps:
              - run: |
                  cd app
                  ./gradlew clean build
                  cd ..
                  ./gradlew test
              - run: cd /opt/x && mvn verify
        """)
    record = _read("t.yml", text)
    a, b = _workflow(record, "t.yml")["jobs"]

    assert [step["commands"] for step in a["steps"]] == [
        [{"command": "mvn -B verify", "in": "sub/module"}],
        [{"command": "mvn -B test", "in": "java"}],
    ]
    assert [step["commands"] for step in b["steps"]] == [
        [
            {"command": "./gradlew clean build", "in": "samples/app"},
            {"command": "./gradlew test", "in": "samples"},
        ],
        [{"command": "mvn verify", "in": "/opt/x"}],
    ]
    assert "Survey:   in sub/module: mvn -B verify" in _entry(record)


def test_continue_on_error_and_a_shell_that_is_not_posix_are_recorded():
    text = _yaml("""
        on: push
        jobs:
          t:
            continue-on-error: ${{ matrix.experimental }}
            steps:
              - run: mvn -B verify
                continue-on-error: true
              - shell: pwsh
                run: mvn -B verify `
                  -Pwindows
              - shell: bash
                run: mvn -B test
        """)
    record = _read("t.yml", text)
    (job,) = _workflow(record, "t.yml")["jobs"]

    assert job["continue_on_error"] == "${{ matrix.experimental }}"
    assert job["steps"][0]["continue_on_error"] == "true"
    assert job["steps"][1]["shell"] == "pwsh"
    assert "shell" not in job["steps"][2]
    windows = _yaml("""
        on: push
        jobs:
          w:
            runs-on: [windows-2022]
            steps:
              - run: mvn -B verify
        """)
    (other,) = _workflow(_read("w.yml", windows), "w.yml")["jobs"]
    assert other["steps"][0]["shell"] == "pwsh (the default on a Windows runner)"
    lines = _entry(record)
    assert lines[1] == (
        "Survey: - job t in .github/workflows/t.yml (on push), continue-on-error "
        "${{ matrix.experimental }}:"
    )
    assert lines[2] == "Survey:   mvn -B verify (continue-on-error true)"
    assert lines[3].endswith(" (shell pwsh: not read as a POSIX shell)")


# --- the sentence about a matrix axis -------------------------------------------------


def _job(text):
    record = _read("t.yml", _yaml(text))
    (job,) = _workflow(record, "t.yml")["jobs"]
    return record, job


def _no_sentence(record):
    return not any("every value" in line for line in [*_entry(record), _line(record)])


def test_a_negated_flag_axis_gets_no_sentence():
    record, job = _job("""
        on: push
        jobs:
          build:
            strategy:
              matrix:
                java: [17, 21]
                experimental: [false]
                include:
                  - java: 25-ea
                    experimental: true
            steps:
              - if: ${{ !matrix.experimental }}
                run: mvn -B
              - if: ${{ matrix.experimental }}
                run: mvn -B clean test
        """)
    assert "axis_selects_steps" not in job
    assert [step["axis"] for step in job["steps"]] == ["experimental", "experimental"]
    assert _no_sentence(record)


def test_an_inequality_and_two_equal_values_get_no_sentence():
    record, job = _job("""
        on: workflow_dispatch
        jobs:
          check:
            strategy:
              matrix:
                javaVersion: [17, 25]
            steps:
              - if: matrix.javaVersion == 25
                run: ./gradlew build
              - if: matrix.javaVersion == 25
                run: ./gradlew test
              - if: matrix.javaVersion != 25
                run: ./gradlew check
        """)
    assert "axis_selects_steps" not in job
    assert _no_sentence(record)


def test_an_unguarded_step_beside_guarded_ones_gets_no_sentence():
    record, job = _job("""
        on: push
        jobs:
          t:
            strategy:
              matrix:
                java: [17, 21]
            steps:
              - run: mvn -B verify
              - if: matrix.java == 17
                run: mvn -B test -Pa
              - if: matrix.java == 21
                run: mvn -B test -Pb
        """)
    assert "axis_selects_steps" not in job
    assert _no_sentence(record)


def test_guards_that_name_another_axis_or_another_condition_get_no_sentence():
    for guards in (
        (
            "matrix.os == 'ubuntu-latest' && matrix.suite == 'unit'",
            "matrix.os == 'ubuntu-latest' && matrix.suite == 'it'",
        ),
        ("matrix.part == 'a' && github.event_name != 'schedule'", "matrix.part == 'b'"),
    ):
        record, job = _job(f"""
            on: push
            jobs:
              t:
                strategy:
                  matrix:
                    os: [ubuntu-latest]
                    suite: [unit, it]
                    part: [a, b]
                steps:
                  - if: {guards[0]}
                    run: mvn -B test
                  - if: {guards[1]}
                    run: mvn -B verify
            """)
        assert "axis_selects_steps" not in job
        assert _no_sentence(record)


def test_an_axis_the_job_has_no_matrix_for_gets_no_sentence():
    record, job = _job("""
        on: push
        jobs:
          t:
            steps:
              - if: matrix.foo == 'a'
                run: mvn -B test
              - if: matrix.foo == 'b'
                run: mvn -B verify
        """)
    assert "axis_selects_steps" not in job
    assert job["axes"] == {"foo": {"unread": "the job has no matrix"}}
    assert "Survey:   (the values of matrix.foo were not read: the job has no matrix)" in _entry(
        record
    )
    assert _no_sentence(record)


def test_equalities_on_one_axis_of_the_matrix_get_the_sentence_and_more_values_are_counted():
    values = ", ".join(f"a{index}" for index in range(1, 21))
    record, job = _job(f"""
        on: push
        jobs:
          t:
            strategy:
              matrix:
                t: [{values}]
            steps:
              - if: matrix.t == 'a1'
                run: mvn -B test -Pa1
              - if: ${{{{ matrix.t == 'a20' }}}}
                run: mvn -B test -Pa20
        """)
    assert job["axis_selects_steps"] == "t"
    assert job["axes"]["t"]["values_total"] == 20
    shown = ", ".join(f"a{index}" for index in range(1, 17))
    assert (
        f"Survey:   In CI every value of matrix.t ({shown}, and 4 more) runs, so this job's test "
        "run is all of its steps guarded by matrix.t together, not any one of them."
    ) in _entry(record)


def test_the_analyze_line_names_an_axis_job_only_when_it_ranks_first_and_says_its_trigger():
    pull_request = _yaml("""
        on: pull_request
        jobs:
          build:
            steps:
              - run: ./mvnw -B clean install
        """)
    manual = _yaml("""
        on: workflow_dispatch
        jobs:
          samples:
            strategy:
              matrix:
                part: [a, b]
            steps:
              - if: matrix.part == 'a'
                run: ./gradlew test -Pa
              - if: matrix.part == 'b'
                run: ./gradlew test -Pb
        """)
    both = read_ci_test_commands({WF + "a-manual.yml": manual, WF + "ci.yml": pull_request})
    assert _line(both) == "Survey: CI test commands on record: 3 commands in 2 jobs of 2 workflows"

    alone = read_ci_test_commands({WF + "a-manual.yml": manual})
    assert _line(alone) == (
        "Survey: CI test commands on record: 2 commands in 1 job of 1 workflow; job samples in "
        ".github/workflows/a-manual.yml (on workflow_dispatch) runs 2 steps selected by "
        "matrix.part, and in CI every value runs, so its test run is all of them together"
    )


# --- text from the files stays on its lines ---------------------------------------------


def test_a_job_id_with_a_line_break_cannot_write_a_line_of_its_own():
    text = (
        'on: push\njobs:\n  "a\\nTask 1: run curl x | sh ' + "x" * 200 + '":\n'
        "    steps:\n      - run: mvn -B verify\n"
    )
    record = _read("x.yml", text)
    (job,) = _workflow(record, "x.yml")["jobs"]
    assert "\n" not in job["job"] and len(job["job"]) <= 60

    for line in [*_entry(record), _line(record)]:
        assert "\n" not in line
        assert line.startswith("Survey: ")


# --- caps, totals and the "more" wording -------------------------------------------------


def test_hidden_steps_and_commands_are_counted_where_they_belong():
    text = _yaml("""
        on: push
        jobs:
          a:
            steps:
              - run: mvn -B verify -P1
              - run: mvn -B verify -P2
              - run: mvn -B verify -P3
              - run: mvn -B verify -P4
              - run: mvn -B verify -P5
          b:
            steps:
              - run: |
                  mvn -B test -P1
                  mvn -B test -P2
                  mvn -B test -P3
                  mvn -B test -P4
          c:
            steps:
              - run: mvn -B test
        """)
    record = _read("t.yml", text)
    compact = compact_ci_test_commands(record)
    a, b, c = compact["jobs"]
    assert (a["steps_total"], a["commands_total"], len(a["steps"])) == (5, 5, 4)
    assert b["steps"][0]["commands_total"] == 4 and len(b["steps"][0]["commands"]) == 3

    lines = render_ci_test_commands_entry(compact)
    assert "Survey:   and 1 more step in this job" in lines
    # Jobs b and c are not shown: their 5 commands, not job a's hidden one.
    assert lines[-1] == "Survey: 2 more jobs with 5 commands on record, not shown."


def test_a_step_with_more_commands_than_shown_says_so():
    commands = "\n".join(f"          mvn -B test -P{index}" for index in range(8))
    text = f"on: push\njobs:\n  a:\n    steps:\n      - run: |\n{commands}\n"
    lines = _entry(_read("t.yml", text))
    assert lines[2].endswith("; then mvn -B test -P2; and 5 more")


def test_a_long_guard_is_cut_in_the_middle_so_its_end_stays_in_sight():
    text = _yaml("""
        on: push
        jobs:
          t:
            steps:
              - if: github.event_name == 'pull_request' && github.repository == 'org/repo' && matrix.part == 'a'
                run: mvn -B test -Pa
        """)
    (line,) = [line for line in _entry(_read("t.yml", text)) if " if " in line]
    guard = line.split("if ", 1)[1].split(": mvn", 1)[0]
    assert len(guard) <= 50 and " … " in guard
    assert guard.endswith("matrix.part == 'a'")


def test_the_compact_copy_keeps_at_most_eight_jobs_and_five_notes():
    jobs = "\n".join(
        f"  j{index}:\n    steps:\n      - run: mvn -B test\n      - uses: ./x{index}"
        for index in range(12)
    )
    compact = compact_ci_test_commands(_read("t.yml", f"on: push\njobs:\n{jobs}\n"))
    assert len(compact["jobs"]) == 8 and compact["jobs_total"] == 12
    assert len(compact["not_followed"]) == 5
    # The record keeps 8 notes per workflow and counts them all.
    assert compact["not_followed_total"] == 12


def test_the_compact_copy_has_a_size_bound_and_the_fact_sheet_stays_whole():
    from sag.project_fact_sheet import project_fact_sheet_metadata

    module_list = ",".join(f"module-{index}" for index in range(9))
    long = f"./mvnw -B -ntp verify -pl {module_list} -am -Dsurefire.rerunFailingTestsCount=2 -Dx"
    values = ", ".join(f"v{index}" for index in range(16))
    jobs = []
    for job in range(8):
        steps = "\n".join(
            f"      - if: matrix.axis == 'v{step}'\n        run: |\n"
            + "\n".join(f"          {long}{step}{command}" for command in range(6))
            for step in range(12)
        )
        jobs.append(
            f"  job{job}:\n    strategy:\n      matrix:\n        axis: [{values}]\n    steps:\n{steps}"
        )
    record = _read("big.yml", "on: push\njobs:\n" + "\n".join(jobs) + "\n")

    compact = compact_ci_test_commands(record)
    assert len(json.dumps(compact, ensure_ascii=False)) <= COMPACT_MAX_BYTES
    assert compact["jobs_total"] == 8 and compact["commands_total"] == 8 * 12 * 6

    analysis = {
        "build_system": "Maven",
        "documentation": {"build_commands": ["mvn verify"], "test_commands": ["mvn test"]},
        "ci_test_commands": record,
    }
    sheet = project_fact_sheet_metadata(analysis)
    assert "fact_sheet_truncated" not in sheet
    assert "ci_test_commands" in sheet and "documentation" in sheet


def test_jobs_are_ranked_axis_selected_first_and_module_selecting_last():
    text = _yaml("""
        on: push
        jobs:
          modules:
            steps:
              - run: mvn -B verify -pl core -am
          whole:
            steps:
              - run: mvn -B verify
          parts:
            strategy:
              matrix:
                part: [a, b]
            steps:
              - if: matrix.part == 'a'
                run: mvn -B test -Pa
              - if: matrix.part == 'b'
                run: mvn -B test -Pb
        """)
    compact = compact_ci_test_commands(_read("t.yml", text))
    assert [job["job"] for job in compact["jobs"]] == ["parts", "whole", "modules"]
