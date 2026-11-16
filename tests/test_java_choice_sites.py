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
from sag.project_fact_sheet import project_fact_sheet_metadata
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


class DockerLikeOrch(HostShellOrch):
    """Returns output the way `DockerOrchestrator.execute_command` does.

    The real orchestrator strips stdout (`orch.py`: `.decode(...).strip()`), and
    its default read is cut to about 100 lines / 10,000 characters unless the
    caller passes `truncate_output=False`.
    """

    def execute_command(self, command, **kwargs):
        result = super().execute_command(command, **kwargs)
        output = result["output"].strip()
        if kwargs.get("truncate_output", True) is not False:
            output = "\n".join(output.splitlines()[:100])[:10_000]
        return {**result, "output": output}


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


def test_survey_reads_the_first_ci_file_through_an_orchestrator_that_strips_output(tmp_path):
    # A repository with one workflow: the first file read is the only one.
    root = _checkout(tmp_path, pom=POM_RELEASE_8, workflows=False)
    target = root / ".github" / "workflows"
    target.mkdir(parents=True)
    (target / "maven.yml").write_text((CV_WORKFLOW / "workflows" / "maven.yml").read_text())
    config = analyze_build_configuration(DockerLikeOrch(), str(root), "Java")
    assert config["ci_java_versions"] == ["8", "11", "17", "21", "25", "26"]
    assert config["java_version_basis"] == "ci-workflow"


def test_survey_reads_every_ci_file_untruncated_through_a_docker_like_orchestrator(tmp_path):
    # The three commons-validator files are about 200 lines together, past
    # the default read's 100-line cut; the last one sorted is maven.yml.
    root = _checkout(tmp_path, pom=POM_RELEASE_8)
    from sag.agent.physical_survey import read_ci_java_versions_from_checkout

    ci = read_ci_java_versions_from_checkout(DockerLikeOrch(), str(root))
    assert sorted(ci.files_read) == sorted(
        f".github/workflows/{path.name}" for path in (CV_WORKFLOW / "workflows").iterdir()
    )
    assert ci.majors == (8, 11, 17, 21, 25, 26)
    assert not any("could not be read" in reason for reason in ci.skipped)


def test_survey_reads_the_ci_at_the_repository_root_when_the_project_is_a_subdirectory(tmp_path):
    repo = tmp_path / "repo"
    project = repo / "java"
    project.mkdir(parents=True)
    (project / "pom.xml").write_text(POM_RELEASE_8)
    target = repo / ".github" / "workflows"
    target.mkdir(parents=True)
    (target / "maven.yml").write_text((CV_WORKFLOW / "workflows" / "maven.yml").read_text())
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    config = analyze_build_configuration(DockerLikeOrch(), str(project), "Java")
    assert config["ci_java_versions"] == ["8", "11", "17", "21", "25", "26"]
    assert config["java_version"] == "25"
    assert config["java_version_basis"] == "ci-workflow"


def _subdirectory_checkout(tmp_path, *, root_workflows=False):
    repo = tmp_path / "repo"
    project = repo / "java"
    project.mkdir(parents=True)
    (project / "pom.xml").write_text(POM_RELEASE_8)
    if root_workflows:
        target = repo / ".github" / "workflows"
        target.mkdir(parents=True)
        (target / "maven.yml").write_text((CV_WORKFLOW / "workflows" / "maven.yml").read_text())
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    return repo, project


def test_survey_reads_the_project_subdirectory_version_file_below_the_repository_root(tmp_path):
    repo, project = _subdirectory_checkout(tmp_path)
    (project / ".java-version").write_text("17\n")
    config = analyze_build_configuration(DockerLikeOrch(), str(project), "Java")
    assert config["java_version"] == "17"
    assert config["java_version_basis"] == "version-file"
    assert config["java_version_file"] == "java/.java-version"
    assert config["java_requirements"]["java_version_file_major"] == "17"


def test_the_project_version_file_comes_before_the_repository_root_one(tmp_path):
    repo, project = _subdirectory_checkout(tmp_path)
    (project / ".sdkmanrc").write_text("java=17.0.2-tem\n")
    (repo / ".java-version").write_text("21\n")
    from sag.agent.physical_survey import read_ci_java_versions_from_checkout

    ci = read_ci_java_versions_from_checkout(DockerLikeOrch(), str(project))
    assert ci.version_file_major == 17
    assert ci.version_file == "java/.sdkmanrc"
    # Without the project's own file, the repository root's is read.
    (project / ".sdkmanrc").unlink()
    ci = read_ci_java_versions_from_checkout(DockerLikeOrch(), str(project))
    assert ci.version_file_major == 21
    assert ci.version_file == ".java-version"


def test_the_config_fingerprint_sees_a_project_subdirectory_version_file(tmp_path):
    from sag.agent.physical_survey import config_fingerprint

    repo, project = _subdirectory_checkout(tmp_path, root_workflows=True)
    orch = HostShellOrch()
    before = config_fingerprint(orch, str(project))
    assert before
    (project / ".java-version").write_text("17\n")
    after = config_fingerprint(orch, str(project))
    assert after != before


def test_the_config_fingerprint_changes_when_a_workflow_or_a_version_file_changes(tmp_path):
    from sag.agent.physical_survey import config_fingerprint

    root = _checkout(tmp_path, pom=POM_RELEASE_8)
    orch = HostShellOrch()
    before = config_fingerprint(orch, str(root))
    assert before
    workflow = root / ".github" / "workflows" / "maven.yml"
    workflow.write_text(workflow.read_text().replace("java: [ 8, 11, 17, 21, 25, 26 ]", "java: [ 17 ]"))
    after_workflow = config_fingerprint(orch, str(root))
    assert after_workflow != before
    (root / ".java-version").write_text("21\n")
    after_version_file = config_fingerprint(orch, str(root))
    assert after_version_file != after_workflow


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


# With a choice the line also says what happens with it (2026-11-15): builds
# run on the chosen JDK until a build on it has failed.
HELD_25 = ". Builds run on Java 25 until a build on it has failed."


def _brief_java_line(facts):
    lines = render_survey_brief({"survey_facts": facts})
    return next(line for line in lines if "java version" in line)


def test_brief_line_when_the_ci_names_majors():
    assert _brief_java_line(_CI_FACTS) == "Survey: " + CI_LINE + HELD_25


def test_brief_line_when_the_ci_names_nothing():
    assert _brief_java_line(NO_CI_FACTS) == "Survey: " + NO_CI_LINE + HELD_25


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
    assert _brief_java_line(facts) == (
        "Survey: " + CI_LINE + "; documented requirement: Java 8" + HELD_25
    )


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


def _analyze_java_line(analysis):
    # The real path: the analyzer's state goes through the fact sheet's key
    # whitelist before it is rendered.
    metadata = project_fact_sheet_metadata({"project_path": "/workspace/p", **analysis})
    text = render_project_fact_sheet(metadata)
    return next(line for line in text.splitlines() if "ava version" in line)


# The fact sheet states the facts; the `project` facade adds what builds run
# on, from the hold's state (tests/test_java_choice_seen.py).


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
    assert outcome.narration.startswith(
        "[pre-flight] This build runs on Java 21: the project's CI builds and tests on it. "
        "No JDK was active; Java 21 is now active."
    )


def test_preflight_replaces_an_active_jdk_inside_the_range_with_the_choice():
    # Until 2026-11-15 an active JDK inside the range was kept; the build now
    # runs on the choice until a build on it has failed.
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=("17",), linked_major="17")
    outcome = JdkPreflight(orch).run(None, source="maven-compiler", requirements=_requirements())
    assert outcome.provisioned is True
    assert orch.resolved_major() == "21"


def test_preflight_installs_a_ci_choice_when_a_declaration_is_unresolved():
    # A CI choice does not depend on the declared range, so an unresolved
    # declaration no longer stops it (until 2026-11-15 nothing was installed).
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=())
    outcome = JdkPreflight(orch).run(
        None,
        source="maven-compiler",
        requirements=_requirements(unresolved=["profile_activation:java9-compile"]),
    )
    assert outcome.unknown is False
    assert outcome.provisioned is True
    assert orch.resolved_major() == "21"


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


def test_a_bare_enforcer_floor_without_requirements_is_read_as_that_version_or_newer(monkeypatch):
    # The legacy branch (`run(version, source="maven-enforcer")` with no
    # requirements dict) reads a bare value as an enforcer minimum, so the
    # static choice is the newest LTS at or above it. When that JDK cannot be
    # installed, nothing falls back to an older in-range LTS: the requirement
    # is reported unmet and the active JDK is left as it was.
    from test_java_provision_activation_domain import FakeJdkContainer

    monkeypatch.setattr(JdkPreflight, "_provision", lambda self, version: None)
    orch = FakeJdkContainer(installed=("11",), linked_major="11")
    outcome = JdkPreflight(orch).run("17", source="maven-enforcer")
    assert outcome.provisioned is False
    assert outcome.mismatch is True
    assert "[pre-flight] Required: Java 25" in outcome.narration
    assert "could not provision JDK 25" in outcome.narration
    assert outcome.active_version == "11"


def test_a_tool_preflight_with_the_manifest_requirements_holds_the_choice():
    # A survey manifest holds the CHOICE in java_version (25) and the declared
    # range in java_requirements ([17,)). Passed with its requirements, the
    # pre-flight holds 25 (until 2026-11-15 an active 21 inside the range was
    # kept). This container has no JDK 25 to install: the failed install ends
    # the hold, and the active 21, inside the range, is kept for this build.
    from test_java_provision_activation_domain import FakeJdkContainer

    orch = FakeJdkContainer(installed=("21",), linked_major="21")
    requirements = _requirements(
        runtime=[{"constraint": "[17,)", "source": "pom.xml:requireJavaVersion"}],
        compiler_release=None,
        compiler_source=None,
        ci_java_majors=[],
    )
    outcome = JdkPreflight(orch).run("25", source="maven-enforcer", requirements=requirements)
    assert outcome.held_major == "25"
    assert "This build should run on Java 25" in outcome.narration
    assert outcome.matched is True
    assert outcome.provisioned is False


def test_setup_routes_a_ci_only_choice_through_the_preflight_not_apt(monkeypatch):
    from sag.tools.internal import project_setup_tool as setup_module
    from sag.tools.internal.build_preflight import PreflightOutcome

    calls = []

    class RecordingPreflight:
        def __init__(self, orchestrator):
            pass

        def run(self, required, source="unknown", **kwargs):
            calls.append((required, kwargs.get("requirements")))
            return PreflightOutcome(True, "24", "24", provisioned=True, narration="[pre-flight] ok")

    class Orch:
        def __init__(self):
            self.commands = []

        def execute_command(self, command, **kwargs):
            self.commands.append(command)
            return {"success": True, "output": "", "exit_code": 0}

    monkeypatch.setattr(setup_module, "JdkPreflight", RecordingPreflight)
    orch = Orch()
    tool = ProjectSetupTool(orch)
    monkeypatch.setattr(tool, "_register_maven_runtime_overlay", lambda: None)
    monkeypatch.setattr(tool, "_provision_required_maven_if_needed", lambda directory: None)
    requirements = {
        "runtime": [],
        "compiler_release": None,
        "compiler_source": None,
        "compiler_toolchain": False,
        "unresolved": [],
        "ci_java_majors": ["24"],
        "java_version_file_major": None,
    }
    tool._detected_java_requirements = ("/workspace/demo", requirements)
    result = tool._install_dependencies_for_project_type({"type": "maven"}, "/workspace/demo", "24")
    assert calls and calls[0][1] is requirements
    assert result["success"]
    assert not any("openjdk-24" in command or "default-jdk" in command for command in orch.commands)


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


# --- the invocation reader ---------------------------------------------------

PROFILE_POM = """<project><properties><maven.compiler.release>8</maven.compiler.release></properties>
<build><plugins><plugin><artifactId>maven-enforcer-plugin</artifactId><configuration>
<rules><requireJavaVersion><version>[17,)</version></requireJavaVersion></rules>
</configuration></plugin></plugins></build><profiles><profile><id>toolchain</id>
<activation><property><name>!manual.compiler</name></property></activation>
<build><plugins><plugin><artifactId>maven-toolchains-plugin</artifactId></plugin>
</plugins></build></profile></profiles></project>"""


def test_resolving_disabled_profiles_keeps_the_ci_facts(monkeypatch):
    from sag.tools.internal.java_versions import (
        maven_java_requirements,
        resolve_maven_java_requirements,
    )

    root = "/workspace/proj"
    requirements = maven_java_requirements([(PROFILE_POM, root + "/pom.xml")])
    assert requirements["unresolved"]
    requirements["ci_java_majors"] = ["17", "21"]
    requirements["java_version_file_major"] = None
    manifest = {
        "java_requirements": requirements,
        "survey": {"project_path": root, "config_fingerprint": "cfg-1", "target_sha": "abc"},
    }
    monkeypatch.setattr("sag.agent.physical_survey.config_fingerprint", lambda *a: "cfg-1")
    monkeypatch.setattr(
        "sag.runtime.container_io.read_container_text", lambda *a, **k: PROFILE_POM
    )
    resolved = resolve_maven_java_requirements(
        object(), manifest, disabled_profiles=frozenset({"toolchain"})
    )
    assert resolved is not requirements
    assert resolved["unresolved"] == []
    assert resolved["compiler_toolchain"] is False
    assert resolved["ci_java_majors"] == ["17", "21"]
    assert resolved["java_version_file_major"] is None
