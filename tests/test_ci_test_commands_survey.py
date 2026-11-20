"""Where the CI's tested-build commands go once the survey has read them.

The survey records them as a fact of their own (the fact sheet key and the
trunk's survey facts); the analyze brief says a line about them; the worker's
test-entry message and the advisor's test-entry section list them with their
job and guard. With a pinned task the pinned task stays the only authority:
none of these show the CI's commands as commands to run. Synthetic fixtures.
"""

from __future__ import annotations

import json
import textwrap
from types import SimpleNamespace

from test_advisor_test_entry_facts import _engine, _facts
from test_java_choice_sites import POM_RELEASE_8, DockerLikeOrch, HostShellOrch
from test_provision_from_task import _task

from sag.agent.physical_survey import analyze_build_configuration
from sag.agent.survey_brief import render_survey_brief
from sag.project_fact_sheet import project_fact_sheet_metadata
from sag.tools.internal.project_analyzer import SURVEY_FACTS_VERSION, compact_survey_facts

TWO_LEGS = textwrap.dedent(
    """
    on: [push, pull_request]
    jobs:
      tests:
        strategy:
          matrix:
            part: [first, second]
        steps:
          - if: matrix.part == 'first'
            run: mvn clean verify -pl core -am
          - if: matrix.part == 'second'
            run: mvn clean test -Dsome.module.skip=true
    """
).lstrip()

SENTENCE = (
    "Survey:   In CI every value of matrix.part (first, second) runs, so this job's test run "
    "is all of its steps guarded by matrix.part together, not any one of them."
)


def _checkout(tmp_path):
    root = tmp_path / "proj"
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / "pom.xml").write_text(POM_RELEASE_8)
    (root / ".github" / "workflows" / "tests.yml").write_text(TWO_LEGS)
    (root / ".github" / "workflows" / "broken.yml").write_text("jobs: [unclosed")
    return root


def _analysis(tmp_path, orch=None):
    root = _checkout(tmp_path)
    config = analyze_build_configuration(orch or DockerLikeOrch(), str(root), "Java")
    return root, config


def test_the_survey_records_the_commands_from_the_files_it_already_reads(tmp_path):
    orch = HostShellOrch()
    _root, config = _analysis(tmp_path, orch)

    record = config["ci_test_commands"]
    states = {entry["file"]: entry["state"] for entry in record["workflows"]}
    assert states == {
        ".github/workflows/broken.yml": "unreadable",
        ".github/workflows/tests.yml": "recorded",
    }
    # Still one listing and one read of the CI files.
    assert len([command for command in orch.commands if ".github" in command]) == 2


def test_the_fact_sheet_and_the_survey_facts_carry_a_bounded_ranked_copy(tmp_path):
    root, config = _analysis(tmp_path)
    analysis = {"project_path": str(root), "project_type": "Java", **config}

    facts = compact_survey_facts(analysis)
    compact = facts["ci_test_commands"]
    assert compact["jobs"][0]["job"] == "tests"
    assert compact["workflow_states"] == {"recorded": 1, "none_found": 0, "unreadable": 1}

    sheet = project_fact_sheet_metadata(analysis)
    assert sheet["ci_test_commands"] == compact
    assert len(json.dumps(sheet["ci_test_commands"])) < 16_000


def test_the_analyze_brief_has_one_line_about_them(tmp_path):
    root, config = _analysis(tmp_path)
    summary = {"survey_facts": compact_survey_facts({"project_path": str(root), **config})}

    lines = render_survey_brief(summary)
    (line,) = [line for line in lines if "CI test commands" in line]
    assert line == (
        "Survey: CI test commands on record: 2 commands in 1 job of 1 workflow; job tests in "
        ".github/workflows/tests.yml (on push, pull_request) runs 2 steps selected by "
        "matrix.part, and in CI every value runs, so its test run is all of them together; 1 "
        "workflow could not be read"
    )
    # Its own 300 characters beside the 900 of the other lines.
    others = [item for item in lines if item != line]
    assert len("\n".join(others)) <= 900 and len(line) <= 300

    pinned = render_survey_brief(summary, ci_commands=False)
    assert not any("CI test commands" in item for item in pinned)


def _summary(tmp_path):
    root, config = _analysis(tmp_path)
    return {"survey_facts": compact_survey_facts({"project_path": str(root), **config})}


def _with_summary(engine, summary):
    engine.context_manager = SimpleNamespace(
        load_trunk_context=lambda: SimpleNamespace(environment_summary=summary),
        orchestrator=None,
    )


def test_the_worker_and_the_advisor_read_the_same_lines_at_test_entry(tmp_path):
    summary = _summary(tmp_path)
    engine, _ = _engine("brief", "test", requirement=False)
    _with_summary(engine, summary)

    lines = engine._test_entry_worker_lines()
    assert lines[0].startswith("Survey: CI test commands on record")
    assert "Survey:   if matrix.part == 'first': mvn clean verify -pl core -am" in lines
    assert SENTENCE in lines
    assert lines[-1].startswith("Survey: 1 workflow could not be read (.github/workflows/broken.yml")

    engine, _ = _engine("brief", "test", requirement=False)
    _with_summary(engine, summary)
    assert _facts(engine)["survey_ci_test_commands"] == lines


def test_with_a_pinned_task_no_ci_command_is_shown_as_a_command_to_run(tmp_path):
    summary = _summary(tmp_path)
    engine, _ = _engine("brief", "test", requirement=False)
    _with_summary(engine, summary)
    engine.orchestrator = SimpleNamespace(acceptance_task=_task())

    assert not any("CI test commands" in line for line in engine._test_entry_worker_lines())

    engine, _ = _engine("brief", "test")
    _with_summary(engine, summary)
    engine.orchestrator = SimpleNamespace(acceptance_task=_task())
    assert "survey_ci_test_commands" not in _facts(engine)

    engine, _ = _engine("brief", "analyze", requirement=False)
    _with_summary(engine, summary)
    engine.orchestrator = SimpleNamespace(acceptance_task=_task())
    assert not any("CI test commands" in line for line in engine._survey_brief_lines())


def test_the_survey_version_is_bumped_so_an_older_record_is_surveyed_again():
    # v18 records hold no CI commands; reusing one would leave the test entry
    # without them, so a v18 stamp is not current.
    assert SURVEY_FACTS_VERSION == 19
