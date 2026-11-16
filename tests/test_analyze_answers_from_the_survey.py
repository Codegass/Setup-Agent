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

from test_framework_survey import IntegrationCM, SurveyOrch

from sag.agent.tool_orchestration import format_tool_result
from sag.tools.internal.project_analyzer import SURVEY_ANSWER_PATH, ProjectAnalyzerTool

SURVEY_READ = "cat /workspace/proj/pyproject.toml"


class GitSurveyOrch(SurveyOrch):
    """The python-shaped survey double, with `git status` answered."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.status = ""  # clean
        self.status_fails = False

    def execute_command(self, command, workdir=None, timeout=None, **kwargs):
        if "status --porcelain" in command:
            self.commands.append(command)
            if self.status_fails:
                return {"success": False, "exit_code": 128, "output": "fatal: not a git repository"}
            return {"success": True, "exit_code": 0, "output": self.status}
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
