"""_recommend_test_approach — a Maven reactor is tested at its root, not a leaf.

httpcomponents-client has 5 sibling modules each with one src/test dir, so the
dominant-cluster heuristic tied them all at 1 and picked an arbitrary leaf
(httpclient5-fluent) -> `mvn test` ran 16 of 1856 tests. When the build is already
the reactor root and the tests are the same build system, tests must run at the
root. The Bigtop case (tests in a foreign Gradle subtree beside a leaf Maven build)
must still target that cluster.
"""

import re

import pytest

from sag.agent.physical_survey import build_system_at

from sag.tools.internal.project_analyzer import ProjectAnalyzerTool


class FakeOrch:
    def __init__(self, test_dirs, existing_paths):
        self.test_dirs = list(test_dirs)
        self.existing = set(existing_paths)

    def execute_command(self, command, **kwargs):
        if command.startswith("find ") and "src/test" in command:
            return {"success": True, "output": "\n".join(self.test_dirs), "exit_code": 0}
        m = re.search(r"test -e (\S+)", command)
        if m:
            return {"success": True, "output": "yes" if m.group(1) in self.existing else "no", "exit_code": 0}
        return {"success": True, "output": "", "exit_code": 0}


def _test_rec(project_path, build_rec, test_dirs, existing):
    analyzer = ProjectAnalyzerTool(docker_orchestrator=FakeOrch(test_dirs, existing))
    analyzer._recommend_test_approach(project_path, build_rec)
    return build_rec


def test_maven_reactor_tests_at_root_not_leaf():
    p = "/workspace/p"
    mods = ["httpclient5", "httpclient5-observation", "httpclient5-fluent", "httpclient5-cache"]
    rec = _test_rec(
        p,
        {"build_system": "maven", "build_root": p},
        test_dirs=[f"{p}/{m}/src/test/java" for m in mods],
        existing={f"{p}/{m}/pom.xml" for m in mods},  # each module maven, no gradle
    )
    assert rec["test_root"] == p
    assert rec["test_system"] == "maven"


def test_gradle_reactor_tests_at_root():
    # Generality across build systems: a Gradle multi-project built at its root is
    # also tested at the root (build_system == test_system == gradle).
    p = "/workspace/g"
    rec = _test_rec(
        p,
        {"build_system": "gradle", "build_root": p},
        test_dirs=[f"{p}/{m}/src/test/java" for m in ["core", "web", "cli"]],
        existing={f"{p}/{m}/build.gradle" for m in ["core", "web", "cli"]},
    )
    assert rec["test_root"] == p
    assert rec["test_system"] == "gradle"


def test_foreign_gradle_cluster_still_wins_when_build_is_a_leaf():
    p = "/workspace/bigtop"
    rec = _test_rec(
        p,
        {"build_system": "maven", "build_root": f"{p}/bigtop-test-framework"},  # leaf != root
        test_dirs=[
            f"{p}/bigtop-data-generators/g1/src/test/groovy",
            f"{p}/bigtop-data-generators/g2/src/test/groovy",
        ],
        existing={f"{p}/bigtop-data-generators/build.gradle"},
    )
    assert rec["test_root"] == f"{p}/bigtop-data-generators"
    assert rec["test_system"] == "gradle"


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_mixed_root_tests_inherit_the_build_system(system):
    p = "/workspace/p"
    rec = _test_rec(
        p,
        {"build_system": system, "build_root": p, "test_system_basis": "ci-workflow"},
        test_dirs=[f"{p}/src/test/java"],
        existing={f"{p}/pom.xml", f"{p}/build.gradle"},
    )
    assert (rec["test_root"], rec["test_system"]) == (p, system)


@pytest.mark.parametrize("marker", ["build.gradle.kts", "settings.gradle.kts"])
def test_build_system_at_prefers_only_a_present_family(marker):
    p = "/workspace/p"
    mixed = FakeOrch([], {f"{p}/pom.xml", f"{p}/{marker}"})
    gradle = FakeOrch([], {f"{p}/{marker}"})
    assert build_system_at(mixed, p) == "maven"
    assert build_system_at(gradle, p) is None
    assert build_system_at(mixed, p, prefer="maven") == "maven"
    assert build_system_at(mixed, p, prefer="gradle") == "gradle"
    assert build_system_at(gradle, p, prefer="maven") == "gradle"


def test_mixed_test_cluster_does_not_inherit_its_parent_build_system():
    p = "/workspace/p"
    rec = _test_rec(
        p,
        {"build_system": "maven", "build_root": p},
        test_dirs=[f"{p}/{module}/src/test/java" for module in ("a", "b")],
        existing={f"{p}/pom.xml"}
        | {
            f"{p}/{module}/{marker}"
            for module in ("a", "b")
            for marker in ("pom.xml", "build.gradle")
        },
    )
    assert (rec["test_root"], rec["test_system"]) == (f"{p}/a", "gradle")


def test_mixed_build_island_uses_its_markers_for_colocated_tests():
    p = "/workspace/p"
    leaf = f"{p}/core"
    rec = _test_rec(
        p,
        {"build_system": "maven", "build_root": leaf, "build_islands": [{"root": leaf}]},
        test_dirs=[f"{leaf}/src/test/java"],
        existing={f"{leaf}/pom.xml", f"{leaf}/settings.gradle"},
    )
    assert (rec["test_root"], rec["test_system"]) == (leaf, "gradle")


def test_the_ci_basis_is_dropped_when_the_root_tie_break_did_not_decide_the_tests():
    # A profile-gated dual-marker root: the build went to the core leaf (island
    # path), the tests sit at the root and are decided by the historical marker
    # order, not by the root's CI tie-break. The basis must not claim CI chose them.
    p = "/workspace/p"
    rec = _test_rec(
        p,
        {
            "build_system": "maven",
            "build_root": f"{p}/core",
            "build_islands": [{"root": f"{p}/core", "system": "maven"}],
            "test_system_basis": "ci-workflow",
        },
        test_dirs=[f"{p}/src/test/java"],
        existing={f"{p}/pom.xml", f"{p}/build.gradle", f"{p}/core/pom.xml"},
    )
    assert rec["test_root"] == p
    assert rec["test_system"] == "gradle"
    assert "test_system_basis" not in rec
