import json
import shlex

import pytest
from build_requirements_fakes import complete_build_requirements_v1
from container_evidence_fakes import ContainerFS, add_published_mutable_json

from sag.agent.evidence_publications import (
    BUILD_REQUIREMENTS_LOGICAL_ARTIFACT_ID,
    ENV_OVERLAY_LOGICAL_ARTIFACT_ID,
    evidence_publication_authority_for,
)
from sag.runtime.env_overlay import DEFAULT_OVERLAY_JSON, EnvOverlayStore
from sag.tools.internal.build_preflight import REQUIREMENTS_PATH
from sag.tools.internal.toolchain_manager import (
    ToolchainManager,
    ToolchainSpec,
    ToolExecutableCandidate,
    ToolVersionRequirement,
)


class FakeToolchainOrchestrator:
    def __init__(
        self,
        executables=None,
        path_executable=None,
        *,
        realpaths=None,
        regular_files=None,
    ):
        self.executables = executables or {}
        self.path_executable = path_executable
        self.realpaths = realpaths or {}
        self.regular_files = set(regular_files or ())
        self.files = {}
        self.commands = []
        self.reads = []
        self.requirements_store = None

    def publish_overlay(self, payload):
        store = EnvOverlayStore(self)
        normalized = store._normalize_overlay(dict(payload))
        raw = store._canonical_overlay_json(normalized)
        self.files[DEFAULT_OVERLAY_JSON] = raw
        authority = evidence_publication_authority_for(self)
        prior = authority.latest_head(ENV_OVERLAY_LOGICAL_ARTIFACT_ID)
        authority.publish_revision(
            record_kind="env_overlay",
            record_id=ENV_OVERLAY_LOGICAL_ARTIFACT_ID,
            logical_artifact_id=ENV_OVERLAY_LOGICAL_ARTIFACT_ID,
            raw=raw.encode("utf-8"),
            expected_previous_raw_sha256=(prior.raw_sha256 if prior else "0" * 64),
        )

    def publish_manifest(self, payload):
        self.requirements_store = ContainerFS()
        add_published_mutable_json(
            self,
            self.requirements_store,
            path=REQUIREMENTS_PATH,
            record_kind="build_requirements",
            record_id=BUILD_REQUIREMENTS_LOGICAL_ARTIFACT_ID,
            logical_artifact_id=BUILD_REQUIREMENTS_LOGICAL_ARTIFACT_ID,
            payload=payload,
        )
        self.files[REQUIREMENTS_PATH] = json.dumps(payload)

    def read_file(self, path):
        self.reads.append(path)
        if path not in self.files:
            # §3.9 absence protocol: absence is STATED (None), never implied
            # by an ordinary failure — a failed read now raises on the exact
            # path, because "could not look" is not "looked and found nothing".
            return None
        return {"success": True, "content": self.files[path], "exit_code": 0}

    def read_count(self, path):
        return sum(1 for read_path in self.reads if read_path == path)

    def execute_command(self, command, workdir=None, timeout=None):
        self.commands.append((command, workdir, timeout))

        if REQUIREMENTS_PATH in command and "SAG_NAMED_JSON_RECORD_V1" in command:
            if self.requirements_store is not None:
                return self.requirements_store(command)
            return {"success": True, "output": "", "exit_code": 0}

        if command.startswith("realpath -e -- "):
            path = shlex.split(command)[3]
            resolved = self.realpaths.get(path)
            if resolved:
                return {"success": True, "output": resolved, "exit_code": 0}
            return {"success": False, "output": "", "exit_code": 1}

        if command.startswith("test -x "):
            path = command.split("test -x ", 1)[1].split(" && ", 1)[0].strip("'")
            exists = path in self.executables
            return {
                "success": True,
                "output": "EXISTS" if exists else "MISSING",
                "exit_code": 0,
            }

        if command.startswith("test -f "):
            path = command.split("test -f ", 1)[1].split(" && ", 1)[0].strip("'")
            exists = path in self.regular_files or path in self.files
            return {
                "success": True,
                "output": "EXISTS" if exists else "MISSING",
                "exit_code": 0,
            }

        if command.endswith(" -version"):
            path = command[: -len(" -version")].strip("'")
            output = self.executables.get(path)
            if output:
                return {"success": True, "output": output, "exit_code": 0}
            return {"success": False, "output": "", "exit_code": 1}

        if "apache-maven-*/bin/mvn" in command:
            paths = [
                path
                for path in self.executables
                if "/apache-maven-" in path and path.endswith("/bin/mvn")
            ]
            return {"success": True, "output": "\n".join(paths), "exit_code": 0}

        if command in ("command -v mvn", "command -v gradle"):
            if self.path_executable:
                return {"success": True, "output": self.path_executable, "exit_code": 0}
            return {"success": False, "output": "", "exit_code": 1}

        if command.startswith("cat /workspace/.setup_agent/toolchains.json"):
            output = self.files.get("/workspace/.setup_agent/toolchains.json", "{}")
            return {"success": True, "output": output, "exit_code": 0}

        if command.startswith("mkdir -p /workspace/.setup_agent"):
            return {"success": True, "output": "", "exit_code": 0}

        if command.startswith("cat > /workspace/.setup_agent/toolchains.json"):
            content = command.split("\n", 1)[1].rsplit("\nSAG_TOOLCHAINS_EOF", 1)[0]
            self.files["/workspace/.setup_agent/toolchains.json"] = content
            return {"success": True, "output": "", "exit_code": 0}

        return {"success": True, "output": "", "exit_code": 0}


def test_nested_gradle_island_prefers_checkout_ancestor_wrapper():
    root = "/workspace/repo"
    island = f"{root}/islands/data"
    wrapper = f"{root}/gradlew"
    orchestrator = FakeToolchainOrchestrator(
        {
            wrapper: "Gradle 8.7",
            "/usr/bin/gradle": "Gradle 4.4.1",
        },
        path_executable="/usr/bin/gradle",
        realpaths={
            root: root,
            island: island,
            f"{root}/islands": f"{root}/islands",
            wrapper: wrapper,
        },
        regular_files={wrapper},
    )
    # Wrapper discovery consumes the LIVE manifest; only a complete published
    # v1 revision states the survey root the ancestor walk may stop at.
    orchestrator.publish_manifest(
        complete_build_requirements_v1(project_root=root, build_system="gradle")
    )

    resolved = ToolchainManager(orchestrator).resolve(
        ToolchainSpec(name="gradle", executable="gradle"),
        working_directory=island,
    )

    assert resolved is not None
    assert resolved.candidate.path == wrapper
    assert resolved.candidate.source == "wrapper"


@pytest.mark.parametrize(
    "case",
    (
        # The working directory itself resolves outside the surveyed checkout.
        {
            "realpaths": {
                "/workspace/repo": "/workspace/repo",
                "/workspace/repo/island": "/outside/island",
                "/outside/island": "/outside/island",
            },
            "wrappers": {"/outside/gradlew"},
        },
        # The wrapper is a symlink whose target escapes the checkout.
        {
            "realpaths": {
                "/workspace/repo": "/workspace/repo",
                "/workspace/repo/island": "/workspace/repo/island",
                "/workspace/repo/gradlew": "/outside/gradlew",
            },
            "wrappers": {"/workspace/repo/gradlew"},
        },
        # A wrapper above the surveyed checkout must never be considered.
        {
            "realpaths": {
                "/workspace/repo": "/workspace/repo",
                "/workspace/repo/island": "/workspace/repo/island",
                "/workspace/gradlew": "/workspace/gradlew",
            },
            "wrappers": {"/workspace/gradlew"},
        },
    ),
)
def test_gradle_wrapper_discovery_rejects_escape_and_stops_at_survey_root(case):
    root = "/workspace/repo"
    island = f"{root}/island"
    system_gradle = "/usr/bin/gradle"
    executables = {
        system_gradle: "Gradle 8.5",
        **{path: "Gradle 8.7" for path in case["wrappers"]},
    }
    orchestrator = FakeToolchainOrchestrator(
        executables,
        path_executable=system_gradle,
        realpaths=case["realpaths"],
        regular_files=case["wrappers"],
    )
    # A complete live manifest keeps this a genuine escape-rejection case:
    # with an unpublishable manifest, discovery would be skipped entirely and
    # the assertion would pass for the wrong reason.
    orchestrator.publish_manifest(
        complete_build_requirements_v1(project_root=root, build_system="gradle")
    )

    resolved = ToolchainManager(orchestrator).resolve(
        ToolchainSpec(name="gradle", executable="gradle"),
        working_directory=island,
    )

    assert resolved is not None
    assert resolved.candidate.path == system_gradle
    assert resolved.candidate.source == "system"


def test_resolve_exact_requirement_does_not_upgrade_to_newer_version():
    manager = ToolchainManager(
        FakeToolchainOrchestrator(
            {
                "/tmp/apache-maven-3.8.8/bin/mvn": "Apache Maven 3.8.8",
                "/tmp/apache-maven-3.9.6/bin/mvn": "Apache Maven 3.9.6",
            }
        )
    )

    resolved = manager.resolve(
        ToolchainSpec(
            name="maven",
            executable="mvn",
            version_requirement=ToolVersionRequirement(
                raw="3.8.8",
                source="tool_parameter",
                kind="exact",
            ),
        )
    )

    assert resolved is not None
    assert resolved.candidate.version == "3.8.8"
    assert resolved.candidate.path == "/tmp/apache-maven-3.8.8/bin/mvn"


def test_resolve_range_requirement_excludes_newer_major_version():
    manager = ToolchainManager(
        FakeToolchainOrchestrator(
            {
                "/tmp/apache-maven-3.9.6/bin/mvn": "Apache Maven 3.9.6",
                "/tmp/apache-maven-4.0.0/bin/mvn": "Apache Maven 4.0.0",
            }
        )
    )

    resolved = manager.resolve(
        ToolchainSpec(
            name="maven",
            executable="mvn",
            version_requirement=ToolVersionRequirement(
                raw="[3.9,4.0)",
                source="tool_parameter",
                kind="range",
            ),
        )
    )

    assert resolved is not None
    assert resolved.candidate.version == "3.9.6"


def test_resolve_compound_requirement_respects_upper_bound():
    manager = ToolchainManager(
        FakeToolchainOrchestrator(
            {
                "/tmp/apache-maven-3.9.6/bin/mvn": "Apache Maven 3.9.6",
                "/tmp/apache-maven-4.0.0/bin/mvn": "Apache Maven 4.0.0",
            }
        )
    )

    requirement = ToolVersionRequirement.from_raw(
        ">=3.9,<4.0",
        source="tool_parameter",
    )

    resolved = manager.resolve(
        ToolchainSpec(
            name="maven",
            executable="mvn",
            version_requirement=requirement,
        )
    )

    assert requirement is not None
    assert requirement.kind == "range"
    assert resolved is not None
    assert resolved.candidate.version == "3.9.6"


def test_public_requirement_matcher_uses_same_range_semantics_as_resolution():
    manager = ToolchainManager(FakeToolchainOrchestrator())
    requirement = ToolVersionRequirement.from_raw("[3.9,4.0)")

    assert manager.matches_requirement("3.9.9", requirement) is True
    assert manager.matches_requirement("4.0.0", requirement) is False


@pytest.mark.parametrize(("constraint", "accepted"), [("[8,9)", True), ("<=7", False)])
def test_java_resolution_and_registration_share_legacy_version_semantics(constraint, accepted):
    path = "/opt/jdk8/bin/java"
    orchestrator = FakeToolchainOrchestrator({path: 'openjdk version "1.8.0_504"'})
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "java": {
                    "active": path,
                    "candidates": {path: {"executable": path, "version": "1.8.0_504"}},
                }
            },
        }
    )
    requirement = ToolVersionRequirement.from_raw(constraint)
    manager = ToolchainManager(orchestrator)
    resolved = manager.resolve(
        ToolchainSpec(name="java", executable="java", version_requirement=requirement)
    )
    assert (resolved is not None) is accepted
    assert manager.matches_requirement("1.8.0_504", requirement, tool="java") is accepted


def test_java_version_normalization_does_not_change_other_tool_versions():
    manager = ToolchainManager(FakeToolchainOrchestrator())
    requirement = ToolVersionRequirement.from_raw("[8,9)")
    assert manager.matches_requirement("1.8.0_504", requirement, tool="maven") is False
    assert manager.matches_requirement("1.8.0_504", requirement) is False
    assert manager.matches_requirement("unknown", requirement, tool="java") is False


def test_probed_java_version_keeps_all_five_parts():
    # Ubuntu 24.04's openjdk-17-jdk prints a JEP 322 version with five parts.
    path = "/usr/lib/jvm/java-17-openjdk-amd64/bin/java"
    orchestrator = FakeToolchainOrchestrator(
        {
            path: 'openjdk version "17.0.21.0.3" 2026-10-24\n'
            "OpenJDK Runtime Environment (build 17.0.21.0.3+1-1-24.04.1-Ubuntu)\n"
            "OpenJDK 64-Bit Server VM (build 17.0.21.0.3+1-1-24.04.1-Ubuntu, mixed mode)"
        }
    )
    orchestrator.publish_overlay(
        {"version": 1, "tools": {"java": {"active": path, "candidates": {path: {}}}}}
    )
    requirement = ToolVersionRequirement.from_raw("[17.0.21.0.3]")

    resolved = ToolchainManager(orchestrator).resolve(
        ToolchainSpec(name="java", executable="java", version_requirement=requirement)
    )

    assert resolved is not None
    assert resolved.candidate.version == "17.0.21.0.3"


@pytest.mark.parametrize(
    ("lower", "higher"),
    [("17.0.21.0.3", "17.0.21.0.4"), ("17.0.21", "17.0.21.0.3"), ("17", "17.0.1")],
)
def test_highest_registered_version_compares_every_part_and_any_length(lower, higher):
    # The lower version sits on the path that wins a tie, so only a real
    # version comparison selects the higher one.
    lower_path, higher_path = "/opt/a-jdk/bin/java", "/opt/b-jdk/bin/java"
    orchestrator = FakeToolchainOrchestrator(
        {
            lower_path: f'openjdk version "{lower}"',
            higher_path: f'openjdk version "{higher}"',
        }
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "java": {
                    "candidates": {
                        lower_path: {"version": lower},
                        higher_path: {"version": higher},
                    }
                }
            },
        }
    )

    resolved = ToolchainManager(orchestrator).resolve(
        ToolchainSpec(name="java", executable="java")
    )

    assert resolved is not None
    assert resolved.candidate.path == higher_path


@pytest.mark.parametrize(
    ("version", "raw", "accepted"),
    [
        ("3.9.6.0.1", "3.9.6.0.2", False),
        ("3.9.6.0.2", "3.9.6.0.2", True),
        ("3.9.6.0.1", "[3.9.6.0.2,)", False),
        ("3.9.6.0.3", "[3.9.6.0.2,)", True),
        ("3.9.0", "3.9", True),
        ("3.9", "3.9.0", True),
    ],
)
def test_exact_and_range_requirements_compare_versions_the_same_way(version, raw, accepted):
    requirement = ToolVersionRequirement.from_raw(raw)

    assert ToolchainManager(None).matches_requirement(version, requirement) is accepted


def test_bare_resolution_inherits_observed_overlay_requirement():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
            "/usr/bin/mvn": "Apache Maven 3.8.7",
        },
        path_executable="/usr/bin/mvn",
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "requirements": [
                        {
                            "raw": "[3.9,)",
                            "source": "build_error",
                            "working_directory": "/workspace/project",
                        }
                    ],
                    "candidates": {},
                    "blocked": [],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)

    resolved = manager.resolve(ToolchainSpec(name="maven", executable="mvn"))

    assert resolved is not None
    assert resolved.candidate.path == "/opt/apache-maven-3.9.9/bin/mvn"
    assert manager.observed_requirement("maven").raw == "[3.9,)"


def test_bare_resolution_intersects_same_root_history_without_polluting_sibling():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.8.8/bin/mvn": "Apache Maven 3.8.8",
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
        }
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "requirements": [
                        {
                            "raw": ">=3.9",
                            "source": "build_error",
                            "working_directory": "/workspace/project/island-a",
                        },
                        {
                            "raw": ">=3.8",
                            "source": "build_error",
                            "working_directory": "/workspace/project/island-a",
                        },
                        {
                            "raw": "[3.8,3.9)",
                            "source": "build_error",
                            "working_directory": "/workspace/project/island-b",
                        },
                    ],
                    "candidates": {},
                    "blocked": [],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)
    spec = ToolchainSpec(name="maven", executable="mvn")

    island_a = manager.resolve(spec, working_directory="/workspace/project/island-a")
    island_b = manager.resolve(spec, working_directory="/workspace/project/island-b")

    assert island_a is not None
    assert island_a.candidate.version == "3.9.9"
    assert island_b is not None
    assert island_b.candidate.version == "3.8.8"


def test_parent_reactor_inherits_constraint_observed_in_child_module():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.8.8/bin/mvn": "Apache Maven 3.8.8",
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
        }
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "requirements": [
                        {
                            "raw": ">=3.9",
                            "source": "build_error",
                            "working_directory": "/workspace/project/module",
                        }
                    ],
                    "candidates": {},
                    "blocked": [],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)

    resolved = manager.resolve(
        ToolchainSpec(name="maven", executable="mvn"),
        working_directory="/workspace/project",
    )

    assert resolved is not None
    assert resolved.candidate.version == "3.9.9"
    assert [
        item.raw
        for item in manager.observed_requirements(
            "maven",
            working_directory="/workspace/project",
        )
    ] == [">=3.9"]


def test_resolve_without_requirement_prefers_path_over_unregistered_standalone():
    manager = ToolchainManager(
        FakeToolchainOrchestrator(
            {
                "/tmp/apache-maven-3.9.6/bin/mvn": "Apache Maven 3.9.6",
                "/usr/local/bin/mvn": "Apache Maven 3.6.3",
            },
            path_executable="/usr/local/bin/mvn",
        )
    )

    resolved = manager.resolve(ToolchainSpec(name="maven", executable="mvn"))

    assert resolved is not None
    assert resolved.candidate.path == "/usr/local/bin/mvn"


def test_env_overlay_candidate_wins_over_system_path():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
            "/usr/bin/mvn": "Apache Maven 3.6.3",
        },
        path_executable="/usr/bin/mvn",
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "active": "/opt/apache-maven-3.9.9/bin/mvn",
                    "candidates": {
                        "/opt/apache-maven-3.9.9/bin/mvn": {
                            "version": "3.9.9",
                            "source": "agent_registered",
                        }
                    },
                    "blocked": [],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)

    resolved = manager.resolve(
        ToolchainSpec(
            name="maven",
            executable="mvn",
            version_requirement=ToolVersionRequirement(
                raw="[3.9,)",
                source="tool_parameter",
                kind="range",
            ),
        )
    )

    assert resolved is not None
    assert resolved.candidate.path == "/opt/apache-maven-3.9.9/bin/mvn"
    assert resolved.candidate.version == "3.9.9"
    assert resolved.candidate.source == "env_overlay"


@pytest.mark.parametrize(
    "tool, executable, wrapper_name, versions",
    [
        ("maven", "mvn", "mvnw", ("3.9.4", "3.9.9")),
        ("gradle", "gradle", "gradlew", ("8.7", "8.8")),
    ],
)
@pytest.mark.parametrize("selection", ["default", "compatible", "disabled", "exact", "preferred"])
def test_usable_project_wrapper_preference_survives_an_active_overlay(
    tool, executable, wrapper_name, versions, selection
):
    root = "/workspace/project"
    wrapper = f"{root}/{wrapper_name}"
    active = f"/opt/{tool}-{versions[1]}/bin/{executable}"
    prefix = "Apache Maven" if tool == "maven" else "Gradle"
    orchestrator = FakeToolchainOrchestrator(
        {wrapper: f"{prefix} {versions[0]}", active: f"{prefix} {versions[1]}"},
        path_executable=active,
        realpaths={root: root, wrapper: wrapper},
        regular_files={wrapper},
    )
    orchestrator.publish_manifest(
        complete_build_requirements_v1(project_root=root, build_system=tool)
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                tool: {
                    "active": active,
                    "candidates": {active: {"version": versions[1], "source": "agent_registered"}},
                    "blocked": [],
                }
            },
        }
    )
    requirement = None
    if selection in {"exact", "preferred", "compatible"}:
        requirement = ToolVersionRequirement(
            raw=f">={versions[0]}" if selection == "compatible" else versions[1],
            source="tool_parameter",
            kind="minimum" if selection == "compatible" else selection,
        )
    resolved = ToolchainManager(orchestrator).resolve(
        ToolchainSpec(
            name=tool,
            executable=executable,
            prefer_wrapper=selection != "disabled",
            version_requirement=requirement,
        ),
        working_directory=root,
    )
    assert resolved is not None
    prefer_project = selection in {"default", "compatible"}
    assert resolved.candidate.path == (wrapper if prefer_project else active)
    assert resolved.candidate.version == (versions[0] if prefer_project else versions[1])
    assert resolved.candidate.source == ("wrapper" if prefer_project else "env_overlay")


def test_env_overlay_blocker_excludes_exact_path_only():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
            "/usr/bin/mvn": "Apache Maven 3.6.3",
        },
        path_executable="/usr/bin/mvn",
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "active": "/opt/apache-maven-3.9.9/bin/mvn",
                    "candidates": {
                        "/opt/apache-maven-3.9.9/bin/mvn": {
                            "version": "3.9.9",
                            "source": "agent_registered",
                        }
                    },
                    "blocked": [
                        {
                            "executable": "/usr/bin/mvn",
                            "version": "3.6.3",
                            "requirement": "[3.9,)",
                            "reason": "Project requires Maven 3.9+",
                            "source": "build_error",
                        }
                    ],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)
    spec = ToolchainSpec(name="maven", executable="mvn")

    discovered_paths = [candidate.path for candidate in manager.discover(spec)]
    resolved = manager.resolve(spec)

    assert "/usr/bin/mvn" not in discovered_paths
    assert "/opt/apache-maven-3.9.9/bin/mvn" in discovered_paths
    assert resolved is not None
    assert resolved.candidate.path == "/opt/apache-maven-3.9.9/bin/mvn"


def test_env_overlay_resolution_reads_overlay_json_once_for_multiple_candidates():
    orchestrator = FakeToolchainOrchestrator(
        {
            "/opt/apache-maven-3.9.9/bin/mvn": "Apache Maven 3.9.9",
            "/tmp/apache-maven-3.8.8/bin/mvn": "Apache Maven 3.8.8",
            "/tmp/apache-maven-3.9.6/bin/mvn": "Apache Maven 3.9.6",
            "/usr/bin/mvn": "Apache Maven 3.6.3",
        },
        path_executable="/usr/bin/mvn",
    )
    orchestrator.publish_overlay(
        {
            "version": 1,
            "tools": {
                "maven": {
                    "active": "/opt/apache-maven-3.9.9/bin/mvn",
                    "candidates": {
                        "/opt/apache-maven-3.9.9/bin/mvn": {
                            "version": "3.9.9",
                            "source": "agent_registered",
                        }
                    },
                    "blocked": [
                        {
                            "executable": "/tmp/apache-maven-3.8.8/bin/mvn",
                            "version": "3.8.8",
                            "requirement": None,
                            "reason": "Prefer Maven 3.9+",
                            "source": "build_error",
                        },
                        {
                            "executable": "/usr/bin/mvn",
                            "version": "3.6.3",
                            "requirement": None,
                            "reason": "System Maven is too old",
                            "source": "build_error",
                        },
                    ],
                }
            },
        }
    )
    manager = ToolchainManager(orchestrator)

    resolved = manager.resolve(ToolchainSpec(name="maven", executable="mvn"))

    assert resolved is not None
    assert resolved.candidate.path == "/opt/apache-maven-3.9.9/bin/mvn"
    assert orchestrator.read_count(DEFAULT_OVERLAY_JSON) <= 1


def test_registered_candidate_persists_but_is_not_live_resolution_authority():
    orchestrator = FakeToolchainOrchestrator({"/private/toolchains/mvn": "Apache Maven 3.9.6"})
    manager = ToolchainManager(orchestrator)
    manager.register(
        ToolExecutableCandidate(
            name="maven",
            executable="mvn",
            path="/private/toolchains/mvn",
            version="3.9.6",
            source="registered",
        )
    )

    stored = json.loads(orchestrator.files["/workspace/.setup_agent/toolchains.json"])
    assert stored["maven"]["mvn"][0]["path"] == "/private/toolchains/mvn"

    reloaded = ToolchainManager(orchestrator)
    reads_before = len(
        [
            command
            for command in orchestrator.commands
            if command[0].startswith("cat /workspace/.setup_agent/toolchains.json")
        ]
    )
    resolved = reloaded.resolve(ToolchainSpec(name="maven", executable="mvn"))

    assert resolved is None
    reads_after = len(
        [
            command
            for command in orchestrator.commands
            if command[0].startswith("cat /workspace/.setup_agent/toolchains.json")
        ]
    )
    assert reads_after == reads_before


@pytest.mark.parametrize(
    "raw, accepted, refused",
    [
        # Maven's exact pin: one version in brackets.
        ("[3.9.9]", ["3.9.9", "3.9.9.0"], ["3.9.8", "3.9.11", "3.8.8"]),
        # More than one set: a version inside any of them is inside the range.
        ("[3.8.1,3.9.0),(3.9.0,)", ["3.8.1", "3.8.8", "3.9.9", "4.0"], ["3.8.0", "3.9.0"]),
        ("(,3.9.9),(3.9.9,)", ["3.8.8", "3.9.11"], ["3.9.9"]),
        ("[3.6.3],[3.9.9]", ["3.6.3", "3.9.9"], ["3.8.8"]),
    ],
)
def test_maven_exact_pins_and_ranges_of_several_sets_are_read(raw, accepted, refused):
    manager = ToolchainManager(None)
    requirement = ToolVersionRequirement.from_raw(raw, source="project_metadata")

    assert manager.reads_requirement(requirement) is True
    for version in accepted:
        assert manager.matches_requirement(version, requirement) is True, version
    for version in refused:
        assert manager.matches_requirement(version, requirement) is False, version


@pytest.mark.parametrize(
    "raw, readable",
    [
        ("[3.9,)", True),
        ("[3.9.9]", True),
        ("[3.8.1,3.9.0),(3.9.0,)", True),
        ("3.9.9", True),
        (">=3.9", True),
        ("[${a},${b})", False),
        ("[${maven.min.version},)", False),
        ("[3.9", False),
        ("[3.9.9),(", False),
        ("[a,b)", False),
    ],
)
def test_the_matcher_says_whether_it_can_read_a_requirement(raw, readable):
    requirement = ToolVersionRequirement.from_raw(raw, source="project_metadata")

    assert ToolchainManager(None).reads_requirement(requirement) is readable
