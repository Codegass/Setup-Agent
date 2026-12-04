"""ProjectAnalyzer._recommend_build_approach — survey the real build target.

Bigtop's root pom is packaging=pom aggregating Groovy/Gradle modules, and its
modules are declared inside a profile (so the parsed <modules> list is empty).
The analyzer must still find the Groovy source module instead of reporting the
empty root as the build coordinate.
"""

import re

import pytest

from sag.tools.internal.project_analyzer import ProjectAnalyzerTool


class FakeOrchestrator:
    """Answers `test -e` existence probes, the packaging grep, and the source-dir
    `find` used to locate compilable modules."""

    def __init__(self, paths, packaging="jar", source_dirs=(), test_dirs=()):
        self.paths = set(paths)
        self.packaging = packaging
        self.source_dirs = list(source_dirs)
        self.test_dirs = list(test_dirs)

    def execute_command(self, command, **kwargs):
        if command.startswith("find ") and "src/test" in command:
            return {"success": True, "output": "\n".join(self.test_dirs), "exit_code": 0}
        if command.startswith("find ") and "src/main" in command:
            return {"success": True, "output": "\n".join(self.source_dirs), "exit_code": 0}
        m = re.search(r"test -e (\S+)", command)
        if m:
            return {
                "success": True,
                "output": "yes" if m.group(1) in self.paths else "no",
                "exit_code": 0,
            }
        if command.startswith("grep -m1 '<packaging>'"):
            return {
                "success": True,
                "output": f"<packaging>{self.packaging}</packaging>",
                "exit_code": 0,
            }
        return {"success": True, "output": "", "exit_code": 0}


def _rec(paths, analysis, packaging="jar", source_dirs=(), path="/workspace/p"):
    orch = FakeOrchestrator(paths, packaging, source_dirs)
    analyzer = ProjectAnalyzerTool(docker_orchestrator=orch)
    return analyzer._recommend_build_approach(path, analysis)


def test_plain_maven_module_has_root_build_coordinates():
    rec = _rec(
        {"/workspace/p/pom.xml", "/workspace/p/src/main/java"},
        {"build_system": "maven"},
        packaging="jar",
    )
    assert rec["build_system"] == "maven"
    assert rec["build_root"] == "/workspace/p"
    assert rec["is_aggregator_only"] is False
    assert "goal" not in rec
    assert "rationale" not in rec


def test_aggregator_with_declared_modules_builds_reactor_at_root():
    rec = _rec(
        {"/workspace/bigtop/pom.xml"},
        {"build_system": "maven", "maven_modules": ["bigtop-test-framework", "bigtop-tests"]},
        packaging="pom",
        source_dirs=["/workspace/bigtop/bigtop-test-framework/src/main/groovy"],
        path="/workspace/bigtop",
    )
    assert rec["build_system"] == "maven"
    assert rec["build_root"] == "/workspace/bigtop"  # reactor declares the modules
    assert any(m["lang"] == "groovy" for m in rec["source_modules"])
    assert "goal" not in rec


def test_aggregator_with_profile_gated_modules_targets_source_module_directly():
    # The real Bigtop shape: root <modules> is empty (profile-gated), but a Groovy
    # source module exists. Building the root compiles nothing, so target the module.
    rec = _rec(
        {"/workspace/bigtop/pom.xml"},
        {"build_system": "maven"},  # no maven_modules parsed
        packaging="pom",
        source_dirs=["/workspace/bigtop/bigtop-test-framework/src/main/groovy"],
        path="/workspace/bigtop",
    )
    assert rec["build_system"] == "maven"
    assert rec["build_root"] == "/workspace/bigtop/bigtop-test-framework"
    assert rec["is_aggregator_only"] is False
    assert "goal" not in rec
    assert "rationale" not in rec


def test_aggregator_with_no_source_modules_but_gradle_detects_gradle():
    rec = _rec(
        {"/workspace/p/pom.xml", "/workspace/p/gradlew", "/workspace/p/build.gradle"},
        {"build_system": "maven", "maven_modules": ["docs"]},
        packaging="pom",
        source_dirs=[],
    )
    assert rec["build_system"] == "gradle"
    assert rec["has_gradle"] is True
    assert rec["is_aggregator_only"] is False
    assert "goal" not in rec


def test_empty_mixed_aggregator_uses_gradle_without_ci():
    p = "/workspace/p"
    analyzer = ProjectAnalyzerTool(
        docker_orchestrator=FakeOrchestrator({f"{p}/pom.xml", f"{p}/build.gradle"}, packaging="pom")
    )
    rec = analyzer._recommend_build_approach(p, {"build_system": "maven"})
    analyzer._recommend_test_approach(p, rec)

    assert (rec["build_root"], rec["build_system"]) == (p, "gradle")
    assert (rec["test_root"], rec["test_system"]) == (p, "gradle")
    assert rec["test_system_basis"] == "marker-priority"


def test_empty_mixed_aggregator_uses_maven_when_ci_only_runs_maven():
    from sag.tools.internal.ci_test_commands import read_ci_test_commands

    p = "/workspace/p"
    ci_commands = read_ci_test_commands(
        {".github/workflows/check.yml": "jobs: {test: {steps: [{run: mvn test}]}}"}
    )
    rec = _rec(
        {f"{p}/pom.xml", f"{p}/build.gradle"},
        {"build_system": "maven", "ci_test_commands": ci_commands},
        packaging="pom",
    )
    assert (rec["build_root"], rec["build_system"]) == (p, "maven")
    assert rec["test_system_basis"] == "ci-workflow"


def test_pure_aggregator_meta_project_is_flagged_blocked():
    rec = _rec(
        {"/workspace/p/pom.xml"},
        {"build_system": "maven", "maven_modules": ["bom"]},
        packaging="pom",
        source_dirs=[],
    )
    assert rec["is_aggregator_only"] is True
    assert "rationale" not in rec


def test_gradle_only_project_has_gradle_build_coordinates():
    rec = _rec(
        {"/workspace/p/gradlew", "/workspace/p/build.gradle"},
        {"build_system": "gradle"},
    )
    assert rec["build_system"] == "gradle"
    assert rec["build_root"] == "/workspace/p"
    assert "goal" not in rec


def test_settings_kts_only_root_keeps_the_detected_gradle_label():
    p = "/workspace/p"
    orch = FakeOrchestrator({f"{p}/settings.gradle.kts"}, test_dirs=[f"{p}/src/test/java"])
    analyzer = ProjectAnalyzerTool(docker_orchestrator=orch)
    rec = analyzer._recommend_build_approach(p, {"build_system": "Gradle"})
    analyzer._recommend_test_approach(p, rec)

    assert (rec["build_root"], rec["build_system"]) == (p, "Gradle")
    assert (rec["test_root"], rec["test_system"]) == (p, "Gradle")


def _test_rec(build_rec, test_dirs, paths, path="/workspace/bigtop"):
    orch = FakeOrchestrator(paths, test_dirs=test_dirs)
    analyzer = ProjectAnalyzerTool(docker_orchestrator=orch)
    analyzer._recommend_test_approach(path, build_rec)
    return build_rec


def test_test_approach_targets_gradle_test_cluster_not_the_build_module():
    # Bigtop: build module is Maven bigtop-test-framework, but the tests cluster in
    # the Gradle bigtop-data-generators modules -> `mvn test` in the build module
    # ran zero tests.
    rec = _test_rec(
        build_rec={
            "build_root": "/workspace/bigtop/bigtop-test-framework",
            "build_system": "maven",
        },
        test_dirs=[
            "/workspace/bigtop/bigtop-data-generators/bigpetstore-data-generator/src/test/java",
            "/workspace/bigtop/bigtop-data-generators/bigtop-samplers/src/test/java",
            "/workspace/bigtop/bigtop-test-framework/src/test/groovy",
        ],
        paths={"/workspace/bigtop/bigtop-data-generators/build.gradle"},
    )
    assert rec["test_root"] == "/workspace/bigtop/bigtop-data-generators"
    assert rec["test_system"] == "gradle"
    assert len(rec["test_modules"]) == 3


def test_test_approach_keeps_build_target_when_tests_are_co_located():
    rec = _test_rec(
        build_rec={"build_root": "/workspace/p", "build_system": "maven"},
        test_dirs=["/workspace/p/src/test/java"],
        paths={"/workspace/p/pom.xml"},
        path="/workspace/p",
    )
    assert rec["test_root"] == "/workspace/p"
    assert rec["test_system"] == "maven"


def test_test_approach_no_tests_falls_back_to_build_target():
    rec = _test_rec(
        build_rec={"build_root": "/workspace/p/mod", "build_system": "maven"},
        test_dirs=[],
        paths=set(),
        path="/workspace/p",
    )
    assert rec["test_root"] == "/workspace/p/mod"
    assert rec["test_system"] == "maven"


@pytest.mark.parametrize("marker", ["build.gradle", "build.gradle.kts", "settings.gradle.kts"])
@pytest.mark.parametrize(
    ("commands", "system", "basis"),
    [
        (("./gradlew test",), "gradle", "ci-workflow"),
        (("mvn test",), "maven", "ci-workflow"),
        (("./mvnw test",), "maven", "ci-workflow"),
        ((), "maven", "marker-priority"),
        (("mvn test", "gradle test"), "maven", "marker-priority"),
    ],
)
def test_mixed_root_uses_unambiguous_root_ci_launcher(marker, commands, system, basis):
    p = "/workspace/p"
    steps = [{"commands": [{"command": command}]} for command in commands]
    steps.append({"commands": [{"command": "gradle test", "in": "sub"}]})
    analysis = {
        "build_system": "Maven",
        "ci_test_commands": {
            "workflows": [{"state": "recorded", "jobs": [{"steps": steps}]}]
        },
    }
    orch = FakeOrchestrator(
        {f"{p}/pom.xml", f"{p}/{marker}", f"{p}/src/main/java"},
        test_dirs=[f"{p}/src/test/java"],
    )
    analyzer = ProjectAnalyzerTool(docker_orchestrator=orch)
    rec = analyzer._recommend_build_approach(p, analysis)
    analyzer._recommend_test_approach(p, rec)
    assert rec["build_system"] == rec["test_system"] == system
    assert rec["test_root"] == rec["build_root"] == p
    assert rec["test_system_basis"] == basis


def test_mixed_root_normalizes_the_ci_project_directory_before_lookup():
    from sag.tools.internal.ci_test_commands import read_ci_test_commands

    p = "/workspace/p/sub"
    ci_commands = read_ci_test_commands(
        {
            ".github/workflows/check.yml": (
                "jobs: {test: {steps: [{run: gradle test, working-directory: sub}]}}"
            )
        }
    )
    ci_commands["project_directory"] = "./sub/."
    rec = _rec(
        {f"{p}/pom.xml", f"{p}/build.gradle", f"{p}/src/main/java"},
        {"build_system": "maven", "ci_test_commands": ci_commands},
        path=p,
    )
    assert rec["build_system"] == "gradle"
    assert rec["test_system_basis"] == "ci-workflow"
