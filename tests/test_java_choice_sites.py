"""Where the JDK choice applies: survey, pre-flight, clone narration, the lines the model reads.

The survey reads the repository's CI files from the checkout and records the
CI's majors next to the build files' declarations, so every later caller that
holds the persisted requirements makes the same choice.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from sag.agent.physical_survey import analyze_build_configuration
from sag.agent.project_fact_projection import render_project_fact_sheet
from sag.agent.survey_brief import render_survey_brief
from sag.tools.internal.build_preflight import JdkPreflight, validate_build_requirements_v1
from sag.tools.internal.project_analyzer import compact_survey_facts
from sag.tools.internal.project_setup_tool import ProjectSetupTool

CV_WORKFLOW = Path(__file__).parent / "fixtures" / "ci_java" / "commons-validator" / ".github"

POM_RELEASE_8 = (
    "<project><properties><maven.compiler.target>1.8</maven.compiler.target>"
    "<maven.compiler.source>1.8</maven.compiler.source></properties></project>"
)


class HostShellOrch:
    """Runs the survey's shell commands on the host against a directory.

    The same commands the survey sends to the container run here unchanged,
    so the listing and the single read of the CI files are exercised as written.
    """

    def __init__(self):
        self.commands = []

    def execute_command(self, command, **kwargs):
        self.commands.append(command)
        done = subprocess.run(
            ["/bin/bash", "-c", command], capture_output=True, text=True, timeout=30
        )
        return {
            "success": done.returncode == 0,
            "output": done.stdout,
            "exit_code": done.returncode,
        }


def _checkout(tmp_path: Path, *, pom=None, gradle=None, workflows=True) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    if pom is not None:
        (root / "pom.xml").write_text(pom)
    if gradle is not None:
        (root / "build.gradle").write_text(gradle)
    if workflows:
        target = root / ".github" / "workflows"
        target.mkdir(parents=True)
        for path in (CV_WORKFLOW / "workflows").iterdir():
            (target / path.name).write_text(path.read_text())
    return root


# --- survey ------------------------------------------------------------------


def test_survey_records_the_ci_majors_and_chooses_the_newest_lts_they_build_on(tmp_path):
    root = _checkout(tmp_path, pom=POM_RELEASE_8)
    orch = HostShellOrch()
    config = analyze_build_configuration(orch, str(root), "Java")

    assert config["java_version"] == "25"
    assert config["java_version_basis"] == "ci-workflow"
    # java_version_source still says what the build files declare.
    assert config["java_version_source"] == "maven-compiler"
    assert config["ci_java_versions"] == ["8", "11", "17", "21", "25", "26"]
    assert ".github/workflows/maven.yml" in config["ci_java_version_files"]
    assert config["java_declared"] == "8 or newer"
    # The CI majors travel inside the persisted requirements.
    assert config["java_requirements"]["ci_java_majors"] == ["8", "11", "17", "21", "25", "26"]
    # One listing plus one read of all CI files.
    ci_execs = [command for command in orch.commands if ".github" in command]
    assert len(ci_execs) == 2


def test_survey_without_ci_takes_the_newest_lts_in_the_declared_range(tmp_path):
    root = _checkout(tmp_path, pom=POM_RELEASE_8, workflows=False)
    config = analyze_build_configuration(HostShellOrch(), str(root), "Java")
    assert config["java_version"] == "25"
    assert config["java_version_basis"] == "newest-lts-in-range"
    assert config["ci_java_versions"] == []


def test_survey_reads_a_version_file_when_the_ci_names_nothing(tmp_path):
    root = _checkout(tmp_path, pom=POM_RELEASE_8, workflows=False)
    (root / ".sdkmanrc").write_text("java=21.0.2-tem\n")
    config = analyze_build_configuration(HostShellOrch(), str(root), "Java")
    assert config["java_version"] == "21"
    assert config["java_version_basis"] == "version-file"
    assert config["java_version_file"] == ".sdkmanrc"
    assert config["java_requirements"]["java_version_file_major"] == "21"


def test_gradle_project_gets_the_ci_facts_and_an_unchanged_java_version(tmp_path):
    root = _checkout(tmp_path, gradle="java {\n  sourceCompatibility = JavaVersion.VERSION_17\n}\n")
    config = analyze_build_configuration(HostShellOrch(), str(root), "Java")
    assert config["build_system"] == "Gradle"
    assert config["java_version"] == "17"
    assert config["ci_java_versions"] == ["8", "11", "17", "21", "25", "26"]
    assert ".github/workflows/maven.yml" in config["ci_java_version_files"]
    assert "java_version_basis" not in config


def test_survey_never_fails_when_the_ci_read_fails():
    class Broken:
        def execute_command(self, command, **kwargs):
            if command.startswith("cat ") and command.endswith("/pom.xml"):
                return {"success": True, "output": POM_RELEASE_8, "exit_code": 0}
            if ".github" in command:
                raise RuntimeError("exec failed")
            return {"success": True, "output": "exists", "exit_code": 0}

    config = {}
    from sag.agent.physical_survey import analyze_maven_configuration

    analyze_maven_configuration(Broken(), "/workspace/p", config)
    assert config["java_version"] == "25"
    assert config["ci_java_versions"] == []


def test_the_manifest_accepts_the_new_facts():
    from build_requirements_fakes import complete_build_requirements_v1

    manifest = complete_build_requirements_v1(
        project_root="/workspace/proj",
        java_version="25",
        java_version_source="maven-compiler",
        java_version_basis="ci-workflow",
        ci_java_versions=["8", "11", "17", "21", "25", "26"],
        ci_java_version_files=[".github/workflows/maven.yml"],
        java_requirements={
            "runtime": [],
            "compiler_release": "8",
            "compiler_source": "pom.xml:maven.compiler.target",
            "compiler_toolchain": False,
            "unresolved": [],
            "ci_java_majors": ["8", "11", "17", "21", "25", "26"],
            "java_version_file_major": None,
        },
    )
    validate_build_requirements_v1(manifest)


def test_compact_survey_facts_carry_the_choice_and_the_ci_facts():
    facts = compact_survey_facts(
        {
            "java_version": "25",
            "java_version_source": "maven-compiler",
            "java_version_enforced": False,
            "java_version_basis": "ci-workflow",
            "java_declared": "8 or newer",
            "ci_java_versions": ["8", "11", "17", "21", "25", "26"],
            "ci_java_version_files": [".github/workflows/maven.yml"],
        }
    )
    assert facts["java_version_basis"] == "ci-workflow"
    assert facts["java_declared"] == "8 or newer"
    assert facts["ci_java_versions"] == ["8", "11", "17", "21", "25", "26"]
    assert facts["ci_java_version_files"] == [".github/workflows/maven.yml"]


def test_compact_survey_facts_keep_the_declared_range_when_there_is_no_choice():
    facts = compact_survey_facts(
        {
            "java_version": None,
            "java_version_source": "maven-compiler",
            "java_version_enforced": False,
            "java_declared": "8 or newer",
            "java_unresolved": ["profile_activation:java9-compile"],
        }
    )
    assert facts["java_declared"] == "8 or newer"
    assert facts["java_unresolved"] == ["profile_activation:java9-compile"]


# --- the lines the model reads ----------------------------------------------

_CI_FACTS = {
    "project_type": "Java",
    "java_version": "25",
    "java_version_source": "maven-compiler",
    "java_version_enforced": False,
    "java_version_basis": "ci-workflow",
    "java_declared": "8 or newer",
    "ci_java_versions": ["8", "11", "17", "21", "25", "26"],
    "ci_java_version_files": [".github/workflows/maven.yml"],
}
CI_LINE = (
    "java version to use: 25 (the newest LTS the project's CI builds and tests on; "
    "CI builds on 8, 11, 17, 21, 25, 26 in .github/workflows/maven.yml; "
    "build config declares 8 or newer (source maven-compiler), enforced: no)"
)
NO_CI_FACTS = {
    "project_type": "Java",
    "java_version": "25",
    "java_version_source": "maven-compiler",
    "java_version_enforced": False,
    "java_version_basis": "newest-lts-in-range",
    "java_declared": "8 or newer",
}
NO_CI_LINE = (
    "java version to use: 25 (newest LTS in the declared range; "
    "build config declares 8 or newer (source maven-compiler), enforced: no; "
    "the CI configuration names no JDK)"
)
NO_CHOICE_FACTS = {
    "project_type": "Java",
    "java_version_source": "maven-compiler",
    "java_version_enforced": False,
    "java_declared": "8 or newer",
    "java_unresolved": ["profile_activation:java9-compile"],
}
NO_CHOICE_LINE = (
    "java version to use: none chosen (build config declares 8 or newer (source maven-compiler), "
    "enforced: no; unresolved declarations: profile_activation:java9-compile; "
    "the CI configuration names no JDK)"
)


def _brief_java_line(facts):
    lines = render_survey_brief({"survey_facts": facts})
    return next(line for line in lines if "java version" in line)


def test_brief_line_when_the_ci_names_majors():
    assert _brief_java_line(_CI_FACTS) == "Survey: " + CI_LINE


def test_brief_line_when_the_ci_names_nothing():
    assert _brief_java_line(NO_CI_FACTS) == "Survey: " + NO_CI_LINE


def test_brief_line_when_there_is_no_choice_invents_no_number():
    assert _brief_java_line(NO_CHOICE_FACTS) == "Survey: " + NO_CHOICE_LINE


def test_brief_line_when_nothing_is_declared():
    facts = {"project_type": "Java", "java_declared": "no Java version"}
    assert _brief_java_line(facts) == (
        "Survey: java version to use: none chosen (the build config declares no Java version; "
        "the CI configuration names no JDK)"
    )


def test_brief_keeps_the_documented_requirement():
    facts = {**_CI_FACTS, "documentation": {"java_version_requirement": "8"}}
    assert _brief_java_line(facts) == ("Survey: " + CI_LINE + "; documented requirement: Java 8")


def test_gradle_brief_line_keeps_its_build_config_number_and_shows_the_ci():
    facts = {
        "project_type": "Java",
        "java_version": "17",
        "ci_java_versions": ["17", "21"],
        "ci_java_version_files": [".github/workflows/ci.yml"],
    }
    assert _brief_java_line(facts) == (
        "Survey: java version in build config: 17; "
        "CI builds on 17, 21 in .github/workflows/ci.yml"
    )


def _analyze_java_line(metadata):
    text = render_project_fact_sheet({"project_path": "/workspace/p", **metadata})
    return next(line for line in text.splitlines() if "ava version" in line)


def test_analyze_line_when_the_ci_names_majors():
    assert _analyze_java_line(_CI_FACTS) == "☕ " + CI_LINE


def test_analyze_line_when_the_ci_names_nothing():
    assert _analyze_java_line(NO_CI_FACTS) == "☕ " + NO_CI_LINE


def test_analyze_line_when_there_is_no_choice():
    assert _analyze_java_line(NO_CHOICE_FACTS) == "☕ " + NO_CHOICE_LINE


# --- pre-flight --------------------------------------------------------------


def _requirements(**overrides):
    requirements = {
        "runtime": [],
        "compiler_release": "8",
        "compiler_source": "pom.xml:maven.compiler.target",
        "compiler_toolchain": False,
        "unresolved": [],
        "ci_java_majors": ["11", "17", "21"],
    }
    requirements.update(overrides)
    return requirements


def test_preflight_installs_the_ci_choice_when_no_jdk_is_active():
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=())
    outcome = JdkPreflight(orch).run(None, source="maven-compiler", requirements=_requirements())
    assert outcome.provisioned is True
    assert "[pre-flight] Required: Java 21" in outcome.narration


def test_preflight_keeps_an_active_jdk_inside_the_range():
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    outcome = JdkPreflight(orch).run(None, source="maven-compiler", requirements=_requirements())
    assert outcome.matched is True
    assert outcome.provisioned is False


def test_preflight_still_installs_nothing_when_a_declaration_is_unresolved():
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=())
    outcome = JdkPreflight(orch).run(
        None,
        source="maven-compiler",
        requirements=_requirements(unresolved=["profile_activation:java9-compile"]),
    )
    assert outcome.unknown is True
    assert outcome.provisioned is False


def test_the_repair_path_keeps_the_lowest_step_even_with_ci_majors():
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run(
        "17",
        source="runner_observed:build-1",
        requirements=_requirements(),
        runtime_constraints=["[17,)"],
    )
    assert outcome.provisioned is True
    assert "[pre-flight] Required: Java 17" in outcome.narration


# --- clone narration ---------------------------------------------------------


def test_clone_narration_shows_the_same_choice(tmp_path):
    root = _checkout(tmp_path, pom=POM_RELEASE_8)
    tool = ProjectSetupTool(HostShellOrch())
    assert tool._detect_maven_java_version(str(root)) == "25"
    assert tool._detected_java_requirements[1]["ci_java_majors"] == [
        "8",
        "11",
        "17",
        "21",
        "25",
        "26",
    ]
    assert tool._detected_java_basis == "ci-workflow"
