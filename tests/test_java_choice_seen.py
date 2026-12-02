"""The model sees the JDK choice before it acts, in every phase.

The java line says what will happen with the choice ("Builds run on Java 17
until a build on it has failed."). It reaches the model in the PROVISION intro
when a checkout at the run's ref is already there, in every clone answer, in
the BUILD and TEST intros, and in the provision tool's answer when the model
installs another major. The `requirement` parameter is offered for Maven only
and is ignored, with a sentence, on the Java route.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_java_provision_activation_domain import FakeJdkContainer

from sag.agent.phase_machine import PhaseMachine
from sag.agent.react_engine import ReActEngine
from sag.agent.survey_brief import (
    MAX_SURVEY_BRIEF_CHARS,
    render_java_choice,
    render_survey_brief,
)
from sag.tools.base import ToolResult
from sag.tools.internal.java_hold import record_build_without_success
from sag.tools.project_tool import ProjectTool

SHA = "a" * 40

CHOICE_FACTS = {
    "project_type": "Java",
    "build_system": "maven",
    "build_root": "/workspace/proj",
    "root_shape": "single_module",
    "java_version": "17",
    "java_version_basis": "ci-workflow",
    "java_version_source": "maven-compiler",
    "java_version_enforced": True,
    "java_declared": "17 or newer",
    "ci_java_versions": ["17"],
    "ci_java_version_files": [".github/workflows/maven.yml"],
}
JAVA_LINE = (
    "Survey: java version to use: 17 (the newest LTS the project's CI builds and tests on; "
    "CI builds on 17 in .github/workflows/maven.yml; build config declares 17 or newer "
    "(source maven-compiler), enforced: yes). Builds run on Java 17 until a build on it has "
    "failed."
)
CHOICE_CLOSING = (
    "Survey: apart from the java version to use, these are observed facts recorded by the "
    "harness, not a plan or a runner choice."
)


# --- the wording ---------------------------------------------------------------


def test_the_java_line_says_what_will_happen_with_the_choice():
    assert render_java_choice(CHOICE_FACTS).endswith(
        "Builds run on Java 17 until a build on it has failed."
    )


def test_after_the_hold_ends_the_java_line_says_a_provisioned_jdk_is_kept():
    assert render_java_choice(CHOICE_FACTS, released=True).endswith(
        "A build on Java 17 did not succeed, so a JDK you provision inside the "
        "declared range is kept."
    )
    assert render_java_choice(CHOICE_FACTS, released="build").endswith(
        "A build on Java 17 did not succeed, so a JDK you provision inside the "
        "declared range is kept."
    )


def test_after_a_failed_install_the_java_line_says_the_install_failed_not_a_build():
    line = render_java_choice(CHOICE_FACTS, released="install")
    assert "did not succeed" not in line
    assert line.endswith(
        "Java 17 could not be installed, so a JDK you provision inside the declared "
        "range is kept."
    )


def test_with_unresolved_declarations_the_release_names_no_range():
    facts = {**CHOICE_FACTS, "java_unresolved": ["${java.version}"]}
    assert render_java_choice(facts, released="build").endswith(
        "A build on Java 17 did not succeed, so a JDK you provision is kept."
    )


def test_a_task_whose_steps_name_two_jdks_says_builds_are_not_held():
    line = render_java_choice(CHOICE_FACTS, task_major=("17", "21"))
    assert "Builds run on" not in line
    assert line.endswith(
        "The pinned task's steps run on Java 17 and 21, so builds are not held on one JDK."
    )


def test_a_pinned_tasks_jdk_is_the_one_the_java_line_names():
    assert render_java_choice(CHOICE_FACTS, task_major="11").endswith(
        "Builds run on Java 11, the JDK the pinned task's steps run on, until a build on it "
        "has failed."
    )


def test_a_fact_set_without_a_choice_says_nothing_about_holding():
    gradle = {"java_version": "21", "java_version_source": "gradle"}
    assert "Builds run on" not in render_java_choice(gradle)
    none_chosen = {**CHOICE_FACTS, "java_version": None, "java_version_basis": None}
    assert "Builds run on" not in render_java_choice(none_chosen)


def test_the_closing_line_excepts_the_java_line_when_there_is_a_choice():
    lines = render_survey_brief({"survey_facts": CHOICE_FACTS})
    assert JAVA_LINE in lines
    assert lines[-1] == CHOICE_CLOSING


def test_the_hold_sentence_survives_the_line_cap():
    long = {
        **CHOICE_FACTS,
        "java_declared": "17 up to 26 (not 26)",
        "java_unresolved": ["profile_activation:java9-compile-with-a-long-profile-name"] * 3,
        "ci_java_version_files": [
            f".github/workflows/maven-{i}-with-a-long-name.yml" for i in range(3)
        ],
        "documentation": {"java_version_requirement": "Java 17 or newer, see the building guide"},
    }
    lines = render_survey_brief({"survey_facts": long})
    java = next(line for line in lines if line.startswith("Survey: java version to use"))
    sentence = "Builds run on Java 17 until a build on it has failed."
    assert java.endswith(". " + sentence)
    # The facts are cut at 300 characters; the sentence follows them whole.
    assert len(java) <= 300 + len(sentence) + 2
    assert java.removesuffix(". " + sentence).endswith("…")
    assert sum(len(line) + 1 for line in lines) - 1 <= MAX_SURVEY_BRIEF_CHARS


# --- the intros ------------------------------------------------------------------


class CheckoutOrch(FakeJdkContainer):
    """A container holding /workspace/proj at SHA (or nothing)."""

    def __init__(self, *, checkout=True, head=SHA):
        super().__init__()
        self.checkout = checkout
        self.head = head
        self.checkout_ref = None
        self.acceptance_task = None

    def execute_control_command(self, command, **kwargs):
        self.commands.append(command)
        if command.startswith("test -e /workspace/proj/.git"):
            return {"success": self.checkout, "exit_code": 0 if self.checkout else 1, "output": ""}
        if "rev-parse HEAD" in command:
            return {"success": True, "exit_code": 0, "output": self.head}
        if "rev-parse --verify" in command:
            # A full commit id names itself.
            ref = command.rsplit(" ", 1)[-1].strip("'").removesuffix("^{commit}")
            return {"success": True, "exit_code": 0, "output": ref}
        return {"success": True, "exit_code": 0, "output": ""}


def _engine(phase, orch, facts=CHOICE_FACTS):
    engine = ReActEngine.__new__(ReActEngine)
    machine = PhaseMachine()
    for index in range(("provision", "analyze", "build", "test").index(phase)):
        machine.mark_done(f"phase {index} done", [])
    engine.phase_machine = machine
    engine.config = SimpleNamespace(phase_min_floors={}, max_iterations=150)
    engine.current_iteration = 3
    engine.orchestrator = orch
    engine.physical_validator = SimpleNamespace(docker_orchestrator=orch)
    engine.context_manager = SimpleNamespace(
        project_name="proj",
        load_trunk_context=lambda: SimpleNamespace(
            project_name="proj",
            environment_summary={"survey_facts": facts, "build_system": "maven"},
        ),
    )
    engine.surveys = []
    engine._ensure_project_facts = lambda: engine.surveys.append(1) or "present"
    return engine


def _phase_of(engine):
    return engine.phase_machine.current_phase


def test_the_provision_intro_carries_the_java_line_when_the_checkout_is_at_the_requested_ref():
    orch = CheckoutOrch()
    orch.checkout_ref = SHA
    engine = _engine("provision", orch)
    assert _phase_of(engine) == "provision"
    lines = engine._phase_intro_step().content.splitlines()
    assert engine.surveys == [1]
    objective = next(i for i, line in enumerate(lines) if line.startswith("Objective: "))
    assert lines[objective + 1] == JAVA_LINE


def test_the_provision_intro_carries_the_java_line_when_no_ref_was_given():
    engine = _engine("provision", CheckoutOrch())
    assert JAVA_LINE in engine._phase_intro_step().content.splitlines()


def test_the_provision_intro_is_silent_without_a_checkout():
    engine = _engine("provision", CheckoutOrch(checkout=False))
    content = engine._phase_intro_step().content
    assert engine.surveys == []
    assert "Survey:" not in content


def test_the_provision_intro_is_silent_when_the_checkout_is_at_another_commit():
    orch = CheckoutOrch(head="b" * 40)
    orch.checkout_ref = SHA
    engine = _engine("provision", orch)
    content = engine._phase_intro_step().content
    assert engine.surveys == []
    assert "Survey:" not in content


@pytest.mark.parametrize("phase", ["build", "test"])
def test_the_build_and_test_intros_carry_the_java_line(phase):
    engine = _engine(phase, CheckoutOrch())
    assert _phase_of(engine) == phase
    lines = engine._phase_intro_step().content.splitlines()
    assert lines.count(JAVA_LINE) == 1


def test_after_the_hold_ends_the_intro_line_says_so():
    orch = CheckoutOrch()
    record_build_without_success(orch, "17")
    lines = _engine("build", orch)._phase_intro_step().content.splitlines()
    java = next(line for line in lines if line.startswith("Survey: java version to use"))
    assert java.endswith(
        "A build on Java 17 did not succeed, so a JDK you provision inside the "
        "declared range is kept."
    )


def test_after_a_failed_install_the_intro_line_says_the_install_failed():
    from sag.tools.internal.java_hold import record_failed_install

    orch = CheckoutOrch()
    record_failed_install(orch, "17")
    lines = _engine("build", orch)._phase_intro_step().content.splitlines()
    java = next(line for line in lines if line.startswith("Survey: java version to use"))
    assert java.endswith("Java 17 could not be installed, so a JDK you provision "
                         "inside the declared range is kept.")


def test_the_java_line_survives_the_bounded_phase_contract():
    class Storage:
        def store_output(self, **kwargs):
            return "output_test123"

    engine = _engine("build", CheckoutOrch())
    engine.output_storage = Storage()
    contract = "\n".join(
        [
            "=== PHASE: BUILD ===",
            "Objective: build",
            *(
                f"observation {i:03d}: a long line about compiled modules and warnings"
                for i in range(80)
            ),
            JAVA_LINE,
        ]
    )
    text, ref = engine._bounded_phase_contract(contract, 1200)
    assert ref == "output_test123"
    assert JAVA_LINE in text.splitlines()


# --- the clone answers --------------------------------------------------------------


class _Analyzer:
    def __init__(self, facts=CHOICE_FACTS, state="present", output=None, orch=None):
        self.state = state
        self.calls = []
        self.output = output
        if orch is not None:
            self.docker_orchestrator = orch
        self.context_manager = SimpleNamespace(
            load_trunk_context=lambda: SimpleNamespace(environment_summary={"survey_facts": facts})
        )

    def ensure_facts(self, project_path="/workspace"):
        self.calls.append(project_path)
        return self.state

    def execute(self, **kwargs):
        if self.output is None:  # pragma: no cover - analyze is not called here
            raise AssertionError("not called")
        return ToolResult.completed_success(output=self.output)


class _Setup:
    def __init__(self, result):
        self.result = result
        self.orchestrator = FakeJdkContainer()

    def execute(self, action, repository_url=None, ref=None, **kwargs):
        return self.result


def FRESH():
    return ToolResult.completed_success(
        output="✅ Repository cloned successfully!\n📁 Directory: /workspace/proj\n",
        metadata={"clone_path": "/workspace/proj"},
    )


def EXISTING():
    return ToolResult.completed_success(
        output="Repository cloned successfully to proj\nThe directory /workspace/proj already held a checkout\n",
        metadata={"clone_path": "/workspace/proj", "existing_checkout": True},
    )


def _java_lines(output):
    return [line for line in output.splitlines() if "java version to use" in line]


def test_a_fresh_clone_and_an_existing_checkout_show_the_same_java_line():
    answers = []
    for result in (FRESH(), EXISTING()):
        analyzer = _Analyzer()
        tool = ProjectTool(setup_tool=_Setup(result), analyzer_tool=analyzer)
        answer = tool.execute(action="clone", repo_url="https://github.com/o/proj.git")
        assert answer.succeeded
        assert analyzer.calls == ["/workspace"]
        answers.append(_java_lines(answer.output))
    expected = "☕ " + JAVA_LINE.removeprefix("Survey: ")
    assert answers == [[expected], [expected]]


def test_a_clone_answer_whose_survey_failed_carries_no_java_line():
    tool = ProjectTool(setup_tool=_Setup(FRESH()), analyzer_tool=_Analyzer(state="failed"))
    answer = tool.execute(action="clone", repo_url="https://github.com/o/proj.git")
    assert answer.succeeded
    assert _java_lines(answer.output) == []


def test_the_setup_tool_no_longer_narrates_a_second_choice():
    import inspect

    from sag.tools.internal.project_setup_tool import ProjectSetupTool

    assert "Java Version Required" not in inspect.getsource(ProjectSetupTool._clone_repository)


# --- the provision answer --------------------------------------------------------------


class _System:
    def __init__(self, orch):
        self.docker_orchestrator = orch
        self.calls = []

    def execute(
        self,
        action,
        packages=None,
        java_version=None,
        maven_version=None,
        java_distribution=None,
        java_capabilities=None,
        requirement=None,
    ):
        self.calls.append(
            {"action": action, "java_version": java_version, "requirement": requirement}
        )
        return ToolResult.completed_success(output=f"Java {java_version} installed and active")


HOLD_SENTENCE = (
    "Builds run on Java 17, the JDK SAG chose, until a build on it has failed; the JDK just "
    "installed (Java 11) stays available."
)


def test_provisioning_another_major_than_the_held_choice_says_what_builds_run_on():
    orch = FakeJdkContainer()
    tool = ProjectTool(system_tool=_System(orch), analyzer_tool=_Analyzer())
    answer = tool.execute(action="provision", java_version="11")
    assert answer.succeeded
    assert answer.output.endswith(HOLD_SENTENCE)


def test_provisioning_the_held_choice_adds_nothing():
    tool = ProjectTool(system_tool=_System(FakeJdkContainer()), analyzer_tool=_Analyzer())
    answer = tool.execute(action="provision", java_version="17")
    assert "Builds run on" not in answer.output


def test_after_the_hold_ends_provisioning_another_major_adds_nothing():
    orch = FakeJdkContainer()
    record_build_without_success(orch, "17")
    tool = ProjectTool(system_tool=_System(orch), analyzer_tool=_Analyzer())
    answer = tool.execute(action="provision", java_version="11")
    assert "Builds run on" not in answer.output


def test_without_a_choice_provisioning_adds_nothing():
    tool = ProjectTool(
        system_tool=_System(FakeJdkContainer()),
        analyzer_tool=_Analyzer(facts={"project_type": "Java"}),
    )
    answer = tool.execute(action="provision", java_version="11")
    assert "Builds run on" not in answer.output


# --- the requirement parameter -----------------------------------------------------


def test_a_requirement_on_the_java_route_is_ignored_and_said_so():
    system = _System(FakeJdkContainer())
    tool = ProjectTool(system_tool=system)
    answer = tool.execute(action="provision", java_version="21", requirement="[21,)")
    assert answer.succeeded
    assert system.calls == [{"action": "install_java", "java_version": "21", "requirement": None}]
    assert (
        "The requirement '[21,)' was ignored: it applies only to maven_version; java_version "
        "already names the JDK."
    ) in answer.output


def test_a_requirement_on_the_maven_route_still_reaches_the_installer():
    system = _System(FakeJdkContainer())
    tool = ProjectTool(system_tool=system)
    tool.execute(action="provision", maven_version="3.9", requirement="[3.9,)")
    assert system.calls[0]["requirement"] == "[3.9,)"


def test_the_schema_offers_the_requirement_for_maven_and_env_only():
    text = ProjectTool()._get_parameters_schema()["properties"]["requirement"]["description"]
    assert "for Java" not in text
    assert "provision: only with maven_version" in text


def _task(*majors):
    return SimpleNamespace(steps=[SimpleNamespace(java_major=major) for major in majors])


def test_provisioning_on_a_gradle_project_with_a_pinned_task_adds_nothing():
    # The Gradle path forces the build file's major; the task's is not held.
    orch = FakeJdkContainer()
    orch.acceptance_task = _task(17)
    gradle = {"project_type": "Java", "build_system": "gradle", "java_version": "21",
              "java_version_source": "gradle"}
    tool = ProjectTool(system_tool=_System(orch), analyzer_tool=_Analyzer(facts=gradle))
    answer = tool.execute(action="provision", java_version="21")
    assert "Builds run on" not in answer.output


def test_provisioning_with_a_task_on_two_jdks_adds_nothing():
    orch = FakeJdkContainer()
    orch.acceptance_task = _task(17, 21)
    tool = ProjectTool(system_tool=_System(orch), analyzer_tool=_Analyzer())
    answer = tool.execute(action="provision", java_version="21")
    assert "Builds run on" not in answer.output


def test_provisioning_with_a_pinned_task_on_a_maven_project_names_the_tasks_jdk():
    orch = FakeJdkContainer()
    orch.acceptance_task = _task(11)
    tool = ProjectTool(system_tool=_System(orch), analyzer_tool=_Analyzer())
    answer = tool.execute(action="provision", java_version="21")
    assert answer.output.endswith(
        "Builds run on Java 11, the JDK the pinned task's steps run on, until a build on it has "
        "failed; the JDK just installed (Java 21) stays available."
    )


# --- the analyze answer -----------------------------------------------------------
#
# The real analyzer answers with the JSON fact sheet in ``output`` and the facts
# in ``metadata``; the text the model reads is rendered from the metadata at the
# engine boundary (``format_tool_result``). These tests go that way, with a
# result shaped like the real analyzer's.

_ANALYSIS = {
    "project_path": "/workspace/proj",
    "project_type": "Java",
    "build_system": "maven",
    "existing_files": ["pom.xml"],
    "java_version": "17",
    "java_version_basis": "ci-workflow",
    "java_version_source": "maven-compiler",
    "java_version_enforced": True,
    "java_declared": "17 or newer",
    "ci_java_versions": ["17"],
    "ci_java_version_files": [".github/workflows/maven.yml"],
    "context_updated": True,
}


def _real_analyzer_result(analysis=_ANALYSIS):
    from sag.project_fact_sheet import project_fact_sheet_metadata, serialize_project_fact_sheet

    metadata = project_fact_sheet_metadata(analysis)
    return ToolResult.completed_success(
        output=serialize_project_fact_sheet(metadata), metadata=metadata
    )


class _RealShapedAnalyzer(_Analyzer):
    def __init__(self, orch, analysis=_ANALYSIS, facts=CHOICE_FACTS):
        super().__init__(facts=facts, orch=orch)
        self.analysis = analysis

    def execute(self, **kwargs):
        return _real_analyzer_result(self.analysis)


def _analyze_text(orch, analysis=_ANALYSIS, facts=CHOICE_FACTS):
    from sag.agent.tool_orchestration import format_tool_result

    tool = ProjectTool(analyzer_tool=_RealShapedAnalyzer(orch, analysis, facts))
    answer = tool.execute(action="analyze")
    # What the model reads, rendered as the engine renders it.
    return format_tool_result("project", answer)


def _analyze(orch):
    text = _analyze_text(orch)
    return next(line for line in text.splitlines() if "java version to use" in line)


def test_the_real_analyzer_output_is_the_json_fact_sheet_not_the_text():
    # Why the sentence cannot be added to ``output``: it holds no java line.
    result = _real_analyzer_result()
    assert result.output.startswith("{")
    assert "java version to use" not in result.output


def test_the_analyze_answer_says_what_builds_run_on():
    assert _analyze(FakeJdkContainer()).endswith(
        "enforced: yes). Builds run on Java 17 until a build on it has failed."
    )


def test_the_analyze_answer_after_a_release_says_so():
    orch = FakeJdkContainer()
    record_build_without_success(orch, "17")
    line = _analyze(orch)
    assert "Builds run on" not in line
    assert line.endswith(
        "A build on Java 17 did not succeed, so a JDK you provision inside the "
        "declared range is kept."
    )


def test_the_analyze_answer_names_a_pinned_tasks_jdk():
    orch = FakeJdkContainer()
    orch.acceptance_task = _task(11)
    assert _analyze(orch).endswith(
        "Builds run on Java 11, the JDK the pinned task's steps run on, until a build on it has "
        "failed."
    )


def test_the_analyze_answer_of_a_project_with_no_choice_says_nothing_about_holding():
    nothing = {
        key: value
        for key, value in _ANALYSIS.items()
        if key not in ("java_version", "java_version_basis", "ci_java_versions")
    }
    nothing["java_declared"] = "no Java version"
    facts = {
        key: value
        for key, value in CHOICE_FACTS.items()
        if key not in ("java_version", "java_version_basis", "ci_java_versions")
    }
    text = _analyze_text(FakeJdkContainer(), analysis=nothing, facts=facts)
    line = next(line for line in text.splitlines() if "java version to use" in line)
    assert line.startswith("☕ java version to use: none chosen")
    assert "Builds run on" not in text
    assert "did not succeed" not in text


# --- the env answer and the tool description ------------------------------------------


class _Env:
    def __init__(self):
        self.calls = []

    def execute(self, action, tool=None, executable=None, env=None, activate=None,
                requirement=None):
        self.calls.append({"action": action, "tool": tool, "executable": executable})
        return ToolResult.completed_success(output=f"{tool} runtime registered and active")


def test_activating_another_jdk_through_env_says_what_builds_run_on():
    orch = FakeJdkContainer(installed=("11", "17"), linked_major="11")
    tool = ProjectTool(env_tool=_Env(), analyzer_tool=_Analyzer(orch=orch))
    answer = tool.execute(
        action="env", tool="java", executable="/usr/lib/jvm/java-11-openjdk-arm64/bin/java"
    )
    assert answer.succeeded
    assert answer.output.endswith(
        "Builds run on Java 17, the JDK SAG chose, until a build on it has failed; the runtime "
        "just activated (Java 11) stays available."
    )


def test_activating_the_held_jdk_through_env_adds_nothing():
    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    tool = ProjectTool(env_tool=_Env(), analyzer_tool=_Analyzer(orch=orch))
    answer = tool.execute(
        action="env", tool="java", executable="/usr/lib/jvm/java-17-openjdk-arm64/bin/java"
    )
    assert "Builds run on" not in answer.output


def test_the_description_says_builds_run_on_the_chosen_jdk():
    description = ProjectTool().description
    assert "Maven builds run on the JDK the java version line names until a build on it has failed" in (
        description
    )


# --- a choice the pre-flight does not hold ------------------------------------------
#
# Past unresolved declarations, a CI choice the resolved range excludes is not
# held (the pre-flight preserves the active JDK), and the survey records that.
# No site may then say builds run on it.

UNHELD_FACTS = {
    **CHOICE_FACTS,
    "java_version": "11",
    "ci_java_versions": ["11"],
    "java_unresolved": ["profile_activation:jdk11"],
    "java_choice_held": False,
}


def test_a_choice_the_pre_flight_does_not_hold_is_not_promised_on_the_java_line():
    line = render_java_choice(UNHELD_FACTS)
    assert line.startswith("java version to use: 11")
    assert "Builds run on" not in line
    assert "did not succeed" not in render_java_choice(UNHELD_FACTS, released="build")


def test_a_choice_the_pre_flight_does_not_hold_is_not_promised_in_the_brief():
    lines = render_survey_brief({"survey_facts": UNHELD_FACTS})
    java = next(line for line in lines if "java version to use" in line)
    assert "Builds run on" not in java


def test_a_pinned_tasks_jdk_is_still_held_when_the_survey_choice_is_not():
    assert render_java_choice(UNHELD_FACTS, task_major="17").endswith(
        "Builds run on Java 17, the JDK the pinned task's steps run on, until a build on it "
        "has failed."
    )


def test_a_clone_answer_does_not_promise_a_choice_the_pre_flight_does_not_hold():
    tool = ProjectTool(setup_tool=_Setup(FRESH()), analyzer_tool=_Analyzer(facts=UNHELD_FACTS))
    answer = tool.execute(action="clone", repo_url="https://github.com/o/proj.git")
    assert answer.succeeded
    lines = _java_lines(answer.output)
    assert lines and "Builds run on" not in lines[0]


def test_provisioning_does_not_promise_a_choice_the_pre_flight_does_not_hold():
    tool = ProjectTool(
        system_tool=_System(FakeJdkContainer()), analyzer_tool=_Analyzer(facts=UNHELD_FACTS)
    )
    answer = tool.execute(action="provision", java_version="17")
    assert answer.succeeded
    assert "Builds run on" not in answer.output


def test_activating_a_jdk_does_not_promise_a_choice_the_pre_flight_does_not_hold():
    orch = FakeJdkContainer(installed=("11", "17"), linked_major="17")
    tool = ProjectTool(env_tool=_Env(), analyzer_tool=_Analyzer(facts=UNHELD_FACTS, orch=orch))
    answer = tool.execute(
        action="env", tool="java", executable="/usr/lib/jvm/java-17-openjdk-arm64/bin/java"
    )
    assert answer.succeeded
    assert "Builds run on" not in answer.output
