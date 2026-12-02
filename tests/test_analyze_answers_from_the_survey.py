"""A `project analyze` call does not survey the same checkout twice.

The smoke of 2026-11-16: the survey runs at PROVISION entry (68 s for
commons-pool, 140 s for logging-flume), and the model's own `project analyze`
call then ran the whole survey again (29 s and 101 s): the analyze action
never consulted the survey already made, although the phase intros' guarantee
(`ensure_facts`) did. An analyze call now answers from the survey made in this
container when the checkout is certainly the one it read: the same HEAD, a
working tree with no change at all (`git status --porcelain --ignored` empty
when the survey ran and now), and the same digest of the files the survey reads
(which also covers parent POMs beside the checkout). When any of that cannot be
established, it surveys again. The answer is the text a fresh survey gives.
"""

from __future__ import annotations

import hashlib
import json
import subprocess

import pytest
from test_framework_survey import IntegrationCM, SurveyOrch

from sag.agent.tool_orchestration import format_tool_result
from sag.tools.internal.project_analyzer import (
    SURVEY_ANSWER_DIGEST_ATTRIBUTE,
    SURVEY_ANSWER_PATH,
    SURVEY_FACTS_VERSION,
    ProjectAnalyzerTool,
)

SURVEY_READ = "cat /workspace/proj/pyproject.toml"
# The one status command the certainty test may ask: it must see ignored files.
STATUS = "git -C /workspace/proj --no-optional-locks status --porcelain --ignored"


class GitSurveyOrch(SurveyOrch):
    """The python-shaped survey double, with `git status` answered.

    Only the exact command is answered; any other status command (one that
    does not ask for ignored files, say) is refused, so a check that cannot
    see build output never reads as a clean tree."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.status = ""  # clean
        self.status_sequence = []  # answers taken first, one per status call
        self.status_fails = False

    def execute_command(self, command, workdir=None, timeout=None, **kwargs):
        if "status --porcelain" in command:
            self.commands.append(command)
            if command != STATUS:
                return {"success": False, "exit_code": 2, "output": "unexpected status command"}
            if self.status_fails:
                return {"success": False, "exit_code": 128, "output": "fatal: not a git repository"}
            status = self.status_sequence.pop(0) if self.status_sequence else self.status
            return {"success": True, "exit_code": 0, "output": status}
        return super().execute_command(command, workdir=workdir, timeout=timeout, **kwargs)


def _surveyed():
    orch = GitSurveyOrch()
    tool = ProjectAnalyzerTool(orch, IntegrationCM())
    # The survey the engine runs at PROVISION entry.
    assert tool.ensure_facts("/workspace/proj") == "created"
    return orch, tool


def _analyze(orch, tool):
    start = len(orch.commands)
    writes = orch.manifest_writes
    result = tool.execute(action="analyze", project_path="/workspace/proj")
    surveyed = SURVEY_READ in orch.commands[start:] or orch.manifest_writes != writes
    return result, surveyed


def test_an_analyze_on_the_unchanged_checkout_runs_no_survey_and_gives_the_same_text():
    orch, tool = _surveyed()

    cached, surveyed = _analyze(orch, tool)

    assert cached.succeeded
    assert surveyed is False
    # The text the model reads is the text a fresh survey gives.
    orch.files.pop(SURVEY_ANSWER_PATH)
    fresh, surveyed_again = _analyze(orch, tool)
    assert surveyed_again is True
    assert format_tool_result("project", cached) == format_tool_result("project", fresh)
    assert cached.output == fresh.output


def test_a_second_analyze_also_answers_from_the_survey():
    orch, tool = _surveyed()
    _analyze(orch, tool)
    _, surveyed = _analyze(orch, tool)
    assert surveyed is False


def test_a_changed_file_the_survey_reads_surveys_again():
    # A pom.xml or a workflow file edited: the survey's file digest moves.
    orch, tool = _surveyed()
    orch.config_seed = "pyproject-v2-edited"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_an_edited_pom_in_the_working_tree_surveys_again():
    orch, tool = _surveyed()
    orch.status = " M pom.xml\n"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_an_edited_workflow_file_surveys_again():
    orch, tool = _surveyed()
    orch.status = " M .github/workflows/maven.yml\n"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_new_file_or_build_output_surveys_again():
    orch, tool = _surveyed()
    orch.status = "!! target/\n"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_new_head_surveys_again():
    orch, tool = _surveyed()
    orch.target_sha = "b" * 40
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_when_the_tree_cannot_be_read_it_surveys_again():
    orch, tool = _surveyed()
    orch.status_fails = True
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_when_the_head_cannot_be_read_it_surveys_again():
    orch, tool = _surveyed()
    orch.target_sha = ""
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_when_the_file_digest_cannot_be_taken_it_surveys_again():
    orch, tool = _surveyed()
    orch.config_seed = ""
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_survey_of_a_changed_tree_is_not_answered_from():
    orch = GitSurveyOrch()
    orch.status = " M pom.xml\n"
    tool = ProjectAnalyzerTool(orch, IntegrationCM())
    assert tool.ensure_facts("/workspace/proj") == "created"
    # Clean again now (the edit reverted): what that survey read is unknown.
    orch.status = ""
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_after_surveying_again_the_next_analyze_answers_from_that_survey():
    orch, tool = _surveyed()
    orch.config_seed = "pyproject-v2-edited"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True
    _, surveyed = _analyze(orch, tool)
    assert surveyed is False


# --- a survey over a changing tree, on the analyze path ---------------------------------


def _analyze_only():
    orch = GitSurveyOrch()
    return orch, ProjectAnalyzerTool(orch, IntegrationCM())


def test_an_analyze_survey_over_a_dirty_tree_is_not_answered_from_once_it_is_clean():
    # The model edits pom.xml, analyzes, reverts the edit, analyzes again.
    orch, tool = _analyze_only()
    orch.status = " M pom.xml\n"
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True
    orch.status = ""
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_tree_that_changed_during_the_survey_is_not_answered_from():
    orch, tool = _analyze_only()
    orch.status_sequence = ["", " M pom.xml\n"]  # clean before, dirty after
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_tree_dirty_before_and_clean_after_the_survey_is_not_answered_from():
    orch, tool = _analyze_only()
    orch.status_sequence = [" M pom.xml\n", ""]
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_an_analyze_survey_over_a_clean_tree_answers_the_next_analyze():
    orch, tool = _analyze_only()
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True
    _, surveyed = _analyze(orch, tool)
    assert surveyed is False


# --- each guard of the answer ------------------------------------------------------------


def test_a_new_trunk_store_surveys_again():
    # A `continue` run in the same container: this run's trunk holds no survey.
    orch, _ = _surveyed()
    _, surveyed = _analyze(orch, ProjectAnalyzerTool(orch, IntegrationCM()))
    assert surveyed is True


def test_a_manifest_or_document_map_with_other_stamps_surveys_again(monkeypatch):
    orch, tool = _surveyed()
    seen = []

    def problem(project_path, stamps):
        seen.append(stamps)
        return "the manifest carries another survey's stamps"

    monkeypatch.setattr(tool, "_live_build_requirements_problem", problem)
    result = tool.execute(action="analyze", project_path="/workspace/proj")
    assert seen and seen[0]["target_sha"] == "a" * 40
    # It did not answer from the record: the survey ran and met the same problem.
    assert len(seen) >= 2 or not result.succeeded


def _rewrite_record(orch, **changes):
    record = json.loads(orch.files[SURVEY_ANSWER_PATH])
    record.update(changes)
    raw = json.dumps(record, sort_keys=True)
    orch.files[SURVEY_ANSWER_PATH] = raw
    # Vouched for, so only the changed field can refuse it.
    setattr(orch, SURVEY_ANSWER_DIGEST_ATTRIBUTE, hashlib.sha256(raw.encode()).hexdigest())


def test_a_record_of_another_facts_version_surveys_again():
    orch, tool = _surveyed()
    _rewrite_record(orch, analyzer_version=SURVEY_FACTS_VERSION - 1)
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_a_record_for_another_project_path_surveys_again():
    orch, tool = _surveyed()
    _rewrite_record(orch, project_path="/workspace/other")
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_the_unchanged_record_rewritten_and_vouched_for_still_answers():
    # The two tests above change one field; this one changes none.
    orch, tool = _surveyed()
    _rewrite_record(orch)
    _, surveyed = _analyze(orch, tool)
    assert surveyed is False


def test_an_analyze_whose_trunk_update_failed_is_not_answered_from():
    orch = GitSurveyOrch()
    cm = IntegrationCM()
    tool = ProjectAnalyzerTool(orch, cm)

    def failing(trunk):
        raise OSError("trunk not saved")

    cm._save_trunk_context = failing
    tool.execute(action="analyze", project_path="/workspace/proj")
    record = json.loads(orch.files[SURVEY_ANSWER_PATH])
    assert record["usable"] is False
    del cm._save_trunk_context
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


def test_an_analyze_that_does_not_update_the_trunk_surveys():
    orch, tool = _surveyed()
    start = len(orch.commands)
    tool.execute(action="analyze", project_path="/workspace/proj", update_context=False)
    # The survey's own marker probes ran: it surveyed instead of answering.
    probe = "test -f /workspace/proj/pyproject.toml && echo 'exists' || echo 'missing'"
    assert probe in orch.commands[start:]


# --- the record is vouched for by the host ---------------------------------------------


def test_a_record_changed_in_the_container_is_not_answered_from():
    # The bash tool can write /workspace/.setup_agent; the stamps are kept,
    # the facts are not the survey's.
    orch, tool = _surveyed()
    record = json.loads(orch.files[SURVEY_ANSWER_PATH])
    record["fact_sheet"]["project_type"] = "Rust"
    orch.files[SURVEY_ANSWER_PATH] = json.dumps(record, sort_keys=True)
    result, surveyed = _analyze(orch, tool)
    assert surveyed is True
    assert "Rust" not in result.output


def test_a_record_another_process_wrote_is_not_answered_from():
    orch, tool = _surveyed()
    delattr(orch, SURVEY_ANSWER_DIGEST_ATTRIBUTE)
    _, surveyed = _analyze(orch, tool)
    assert surveyed is True


# --- the certainty test against a real git repository ------------------------------------


class _LocalShell:
    def execute_command(self, command, workdir=None, timeout=None, **kwargs):
        done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60)
        return {
            "success": done.returncode == 0,
            "exit_code": done.returncode,
            "output": done.stdout + done.stderr,
        }


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "pom.xml").write_text("<project/>\n")
    (root / ".gitignore").write_text("target/\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _unchanged(path):
    return ProjectAnalyzerTool(_LocalShell(), None)._tree_unchanged(str(path))


def test_the_tree_check_on_a_real_repository(repo, tmp_path):
    assert _unchanged(repo) is True
    (repo / "pom.xml").write_text("<project><edited/></project>\n")
    assert _unchanged(repo) is False
    _git(repo, "checkout", "--", "pom.xml")
    assert _unchanged(repo) is True
    (repo / "NEW.md").write_text("new\n")
    assert _unchanged(repo) is False
    (repo / "NEW.md").unlink()
    # Build output, ignored by the checkout's .gitignore, counts as a change.
    (repo / "target").mkdir()
    (repo / "target" / "Foo.class").write_text("x")
    assert _unchanged(repo) is False
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    assert _unchanged(plain) is None


# --- the same text through the project facade, java line and hold sentence included -------


_JAVA_FIELDS = {
    "project_type": "Java",
    "build_system": "maven",
    "java_version": "17",
    "java_version_basis": "ci-workflow",
    "java_version_source": "maven-compiler",
    "java_version_enforced": True,
    "java_declared": "17 or newer",
    "ci_java_versions": ["17"],
    "ci_java_version_files": [".github/workflows/maven.yml"],
}


@pytest.mark.parametrize("released", [None, "build"], ids=["held", "released"])
def test_the_cached_answer_through_the_project_facade_is_the_fresh_text(monkeypatch, released):
    from test_java_choice_seen import CHOICE_FACTS

    from sag.tools.project_tool import ProjectTool

    orch = GitSurveyOrch()
    analyzer = ProjectAnalyzerTool(orch, IntegrationCM())
    survey = analyzer._perform_comprehensive_analysis

    def maven_shaped(path):
        return {**survey(path), **_JAVA_FIELDS}

    monkeypatch.setattr(analyzer, "_perform_comprehensive_analysis", maven_shaped)
    facade = ProjectTool(analyzer_tool=analyzer)
    monkeypatch.setattr(facade, "_survey_facts", lambda: dict(CHOICE_FACTS))
    monkeypatch.setattr(facade, "_hold_view", lambda facts: (released, None))

    assert analyzer.ensure_facts("/workspace/proj") == "created"
    start = len(orch.commands)
    cached = facade.execute(action="analyze", project_path="/workspace/proj")
    assert SURVEY_READ not in orch.commands[start:]
    orch.files.pop(SURVEY_ANSWER_PATH)
    fresh = facade.execute(action="analyze", project_path="/workspace/proj")

    cached_text = format_tool_result("project", cached)
    assert cached_text == format_tool_result("project", fresh)
    java_line = next(line for line in cached_text.splitlines() if "java version to use" in line)
    if released:
        assert "did not succeed" in java_line
    else:
        assert "Builds run on Java 17 until a build on it has failed." in java_line
