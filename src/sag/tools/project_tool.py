"""project(action: clone | provision | analyze | env) — setup-time facade.

Delegates to the existing ProjectSetupTool / ProjectAnalyzerTool /
SystemTool / EnvTool (stage 1: surface consolidation only)."""

from typing import Any, Dict, Mapping, Optional

from loguru import logger

from sag.agent.survey_brief import (
    JAVA_HOLD_SENTENCE_KEY,
    hold_sentence,
    holds_java_choice,
    render_java_choice,
)

from .base import BaseTool, ToolResult
from .internal.java_hold import (
    hold_view,
    majors_differ,
    read_hold_state,
    released,
    task_java_majors,
)
from .internal.java_versions import java_major

# SystemTool routes a provision by which parameter is present, and it has one
# route per toolchain. This is the whole set, each named as the call that
# performs it — so a call that supplies two of them is answered with both of
# the calls it should have been.
PROVISION_ROUTES = {
    "java_version": (
        "project(action='provision', java_version=..., "
        "java_distribution=..., java_capabilities=[...]) for the JDK; "
        "distribution and capabilities are optional"
    ),
    "maven_version": "project(action='provision', maven_version=...) for Apache Maven",
    "packages": "project(action='provision', packages=[...]) for apt packages",
}


class ProjectTool(BaseTool):
    def __init__(self, setup_tool=None, analyzer_tool=None, system_tool=None, env_tool=None):
        super().__init__(
            name="project",
            description=(
                "Project lifecycle: action = clone (repo_url[, ref]) | "
                "provision (one installation route per call: choose exactly one of java_version, "
                "maven_version, packages; use separate calls for multiple installations. "
                "java_version for a JDK; java_distribution selects "
                "openjdk or graalvm (omission keeps the selected family); java_capabilities declares required JVM tools; maven_version for an "
                "Apache Maven distribution, packages for apt) | "
                "analyze (survey the project; persist build facts) | "
                "env (validate, register, and activate a runtime executable; "
                "tool + executable [+ env]). JDK and Maven provisioning registers and activates "
                "the installation; installing another JDK changes the active JVM, but Maven "
                "builds run on the JDK the java version line names until a build on it has "
                "failed. Use env to switch between installed runtimes as required by each task "
                "step."
            ),
        )
        self.setup_tool = setup_tool
        self.analyzer_tool = analyzer_tool
        self.system_tool = system_tool
        self.env_tool = env_tool
        # BaseTool auto-derives the validation schema from execute(action,
        # **kwargs), which hides every delegated parameter and makes
        # safe_execute reject repo_url/java_version/... as UNEXPECTED_PARAMETERS.
        # Validate against the documented facade schema instead.
        self._parameter_schema = self._get_parameters_schema()

    def execute(self, action: str, **kwargs) -> ToolResult:
        verb = (action or "").strip().lower()
        routes = {
            "clone": self.setup_tool,
            "provision": self.system_tool,
            "analyze": self.analyzer_tool,
            "env": self.env_tool,
        }
        if verb not in routes:
            return ToolResult.completed_failure(
                output=f"Unknown project action: {action!r}",
                error="invalid action",
                suggestions=["Use action= clone | provision | analyze | env"],
            )
        delegate = routes[verb]
        if delegate is None:
            return ToolResult.completed_failure(
                output=f"{verb} unavailable",
                error="delegate missing",
            )
        unexpected = self._unaccepted_parameters(delegate, kwargs)
        if unexpected:
            # Live p7b-camel-quarkus: the model passed JAVA_HOME=... to
            # project(action='env') and the run recorded "Tool project crashed:
            # EnvTool.execute() got an unexpected keyword argument". A facade
            # that forwards **kwargs into a typed signature turns every wrong
            # guess into a crash; a wrong parameter is a thing to refuse and
            # name, never a thing to fall over on.
            accepted = self._accepted_parameters(delegate)
            suggestions = [
                f"project(action='{verb}') accepts: "
                + ", ".join(sorted(accepted - {"self", "action"}))
            ]
            if verb == "env" and any(name.isupper() for name in unexpected):
                suggestions.insert(
                    0,
                    "Environment variables go in env={...}, e.g. "
                    "project(action='env', tool='java', executable='/path/to/java', "
                    "env={'JAVA_HOME': '/path/to/jdk'})",
                )
            return ToolResult.completed_failure(
                output="",
                error=f"unexpected parameter(s) for project(action='{verb}'): "
                + ", ".join(sorted(unexpected)),
                error_code="PROJECT_UNEXPECTED_PARAMETERS",
                suggestions=suggestions,
                raw_data={
                    "action": verb,
                    "unexpected": sorted(unexpected),
                    "accepted": sorted(accepted - {"self", "action"}),
                },
                facts={
                    "action": verb,
                    "unexpected_parameters": sorted(unexpected),
                    "accepted_parameters": sorted(accepted - {"self", "action"}),
                },
            )
        if verb == "clone":
            # ProjectSetupTool's real parameter is repository_url; accept the
            # facade's repo_url spelling and translate.
            if "repo_url" in kwargs:
                kwargs.setdefault("repository_url", kwargs.pop("repo_url"))
            kwargs.setdefault("action", "clone")
            result = delegate.execute(**kwargs)
            if isinstance(result, ToolResult) and result.succeeded:
                # Every clone answer, a fresh clone or a checkout already
                # there, carries the same java line, from the survey.
                facts = self._survey_facts()
                if facts:
                    release, task_major = self._hold_view(facts)
                    line = render_java_choice(facts, released=release, task_major=task_major)
                    if line:
                        result.output = (result.output or "").rstrip("\n") + f"\n☕ {line}\n"
            return result
        if verb == "provision":
            # SystemTool's verbs are its own action vocabulary: install_java
            # for JDKs, install_maven for an Apache Maven distribution, install
            # for apt packages. One call routes to exactly one of them, so a
            # call naming two toolchains is refused rather than silently
            # dropping one — a provision that seals a toolchain it never
            # installed is the failure mode this whole path exists to avoid.
            # Every pair the router cannot honour, not just the first one that
            # was noticed: `maven_version` with `packages` routed to
            # install_maven and dropped the apt half in silence — the same seal
            # over an uninstalled toolchain, one parameter over.
            supplied = [name for name in PROVISION_ROUTES if name in kwargs]
            if len(supplied) > 1:
                calls = []
                for name in supplied:
                    arguments = {"action": "provision", name: kwargs[name]}
                    if name == "java_version":
                        arguments.update(
                            {
                                key: kwargs[key]
                                for key in ("java_distribution", "java_capabilities")
                                if key in kwargs
                            }
                        )
                    if name == "maven_version" and "requirement" in kwargs:
                        arguments["requirement"] = kwargs["requirement"]
                    calls.append({"tool": "project", "arguments": arguments})
                return ToolResult.completed_failure(
                    output="",
                    error=(
                        "project(action='provision') installs one toolchain per call: "
                        f"{', '.join(supplied)} were supplied together"
                    ),
                    error_code="PROJECT_PROVISION_AMBIGUOUS",
                    facts={
                        "supplied_routes": supplied,
                        "routes_per_call": 1,
                        "supported_routes": PROVISION_ROUTES,
                        "separate_calls_for_supplied_routes": calls,
                    },
                    suggestions=[f"Call {PROVISION_ROUTES[name]}" for name in supplied],
                    raw_data={
                        "action": "provision",
                        "supplied": supplied,
                        **{name: kwargs.get(name) for name in supplied},
                    },
                )
            # Exactly one route is reachable here, so each branch names its own.
            if any(key in kwargs for key in ("java_distribution", "java_capabilities")) and (
                "java_version" not in kwargs
                or any(name in kwargs for name in ("maven_version", "packages"))
            ):
                return ToolResult.completed_failure(
                    output="",
                    error="JVM distribution/capabilities require the java_version route",
                    error_code="PROJECT_PROVISION_AMBIGUOUS",
                    facts={
                        "java_distribution_applies_to": "java_version",
                        "routes_per_call": 1,
                    },
                )
            ignored_requirement = None
            if "maven_version" in kwargs:
                kwargs.setdefault("action", "install_maven")
            elif "packages" in kwargs:
                kwargs.setdefault("action", "install")
            else:
                kwargs.setdefault("action", "install_java")
                if "java_version" in kwargs and "requirement" in kwargs:
                    # java_version already names the JDK; a requirement on
                    # this route is dropped, and the answer says so.
                    ignored_requirement = kwargs.pop("requirement")
            result = delegate.execute(**kwargs)
            if not isinstance(result, ToolResult):
                return result
            notes = []
            if ignored_requirement is not None:
                notes.append(
                    f"The requirement {str(ignored_requirement)!r} was ignored: it applies only "
                    "to maven_version; java_version already names the JDK."
                )
            if kwargs.get("action") == "install_java" and result.succeeded:
                held = self._held_note(kwargs.get("java_version"))
                if held:
                    notes.append(held)
            if notes:
                result.output = "\n".join([(result.output or "").rstrip("\n"), *notes])
            return result
        if verb == "analyze":
            kwargs.setdefault("action", "analyze")
            result = delegate.execute(**kwargs)
            if isinstance(result, ToolResult) and result.succeeded:
                # The analyzer's output is the JSON fact sheet; the text the
                # model reads is rendered from its metadata at the engine
                # boundary, so the sentence travels there.
                sentence = self._analyze_hold_sentence()
                if sentence:
                    result.metadata[JAVA_HOLD_SENTENCE_KEY] = sentence
            return result
        # env: EnvTool's vocabulary is inspect|register|activate|block|clear;
        # register is its "set env vars/executables" verb (there is no "set").
        # The public facade is the one-step recovery surface taught to the
        # model, so a proven runtime must become active atomically.  Direct
        # EnvTool callers retain its conservative activate=False default; the
        # public facade deliberately has no inactive-registration escape hatch.
        if kwargs.get("activate") is False:
            return ToolResult.completed_failure(
                output="",
                error="project(action='env') requires atomic runtime activation",
                error_code="PROJECT_ENV_ACTIVATION_REQUIRED",
                suggestions=[
                    "Remove activate=false; a successful project env call always activates "
                    "the validated executable."
                ],
                raw_data={"action": "env", "activation_required": True},
            )
        kwargs.setdefault("action", "register")
        kwargs["activate"] = True
        result = delegate.execute(**kwargs)
        if (
            isinstance(result, ToolResult)
            and result.succeeded
            and str(kwargs.get("tool") or "").strip().lower() == "java"
            and kwargs.get("action") in ("register", "activate")
        ):
            note = self._activated_note()
            if note:
                result.output = "\n".join([(result.output or "").rstrip("\n"), note])
        return result

    def _orchestrator(self) -> Any:
        for delegate, name in (
            (self.system_tool, "docker_orchestrator"),
            (self.analyzer_tool, "docker_orchestrator"),
            (self.setup_tool, "orchestrator"),
            (self.env_tool, "orchestrator"),
            (self.env_tool, "docker_orchestrator"),
        ):
            orchestrator = getattr(delegate, name, None)
            if orchestrator is not None:
                return orchestrator
        return None

    def _survey_facts(self) -> Dict[str, Any]:
        """The survey's facts for the checkout under /workspace ({} when none).

        Runs the survey guarantee when needed, as the phase intros do; with no
        checkout it fails quietly and nothing is said.
        """
        analyzer = self.analyzer_tool
        ensure = getattr(analyzer, "ensure_facts", None)
        if not callable(ensure):
            return {}
        try:
            if ensure("/workspace") not in ("created", "present"):
                return {}
            trunk = analyzer.context_manager.load_trunk_context()
            facts = (getattr(trunk, "environment_summary", None) or {}).get("survey_facts")
            return dict(facts) if isinstance(facts, Mapping) else {}
        except Exception as exc:
            logger.debug(f"survey facts unavailable to the project tool: {exc}")
            return {}

    def _hold_view(self, facts: Mapping[str, Any]) -> tuple[Optional[str], Any]:
        return hold_view(self._orchestrator(), facts.get("java_version"))

    def _analyze_hold_sentence(self) -> str:
        """What builds run on now, for the analyze answer's java line ("" when
        nothing is chosen or the survey's facts are unavailable)."""
        facts = self._survey_facts()
        if not facts:
            return ""
        release, task_major = self._hold_view(facts)
        return hold_sentence(facts, released=release, task_major=task_major)

    def _held(self) -> tuple[Optional[str], str]:
        """(the JDK major builds are held on now, which JDK that is in words),
        or (None, "") when nothing is held."""
        orchestrator = self._orchestrator()
        if orchestrator is None:
            return None, ""
        facts = self._survey_facts()
        # Only a Maven survey's requirements are held (the Gradle path forces
        # its build file's major); its facts carry the declared range.
        if not (facts.get("java_declared") or facts.get("java_version_basis")):
            return None, ""
        task_majors = task_java_majors(orchestrator)
        if len(task_majors) > 1:
            return None, ""
        if task_majors:
            held, which = task_majors[0], "the JDK the pinned task's steps run on"
        elif holds_java_choice(facts):
            held, which = str(facts["java_version"]), "the JDK SAG chose"
        else:
            return None, ""
        state = read_hold_state(orchestrator)
        if state is None or released(state, held):
            return None, ""
        return held, which

    def _held_note(self, requested: Any) -> str:
        """What builds run on, when the model installed another major than the held one."""
        held, which = self._held()
        if not held or not majors_differ(requested, held):
            return ""
        return (
            f"Builds run on Java {held}, {which}, until a build on it has failed; "
            f"the JDK just installed (Java {java_major(str(requested)) or requested}) "
            "stays available."
        )

    def _activated_note(self) -> str:
        """What builds run on, when `env` activated another Java major than the held one."""
        held, which = self._held()
        if not held:
            return ""
        from .internal.build_preflight import active_java_runtime

        active = active_java_runtime(self._orchestrator()).get("major")
        if not active or not majors_differ(active, held):
            return ""
        return (
            f"Builds run on Java {held}, {which}, until a build on it has failed; "
            f"the runtime just activated (Java {active}) stays available."
        )

    @staticmethod
    def _accepted_parameters(delegate: Any) -> set:
        """Parameter names the delegate's own signature accepts.

        A delegate that takes **kwargs accepts anything, so nothing is
        refused for it — the facade must not be stricter than the tool it
        forwards to.
        """
        import inspect

        try:
            signature = inspect.signature(delegate.execute)
        except (TypeError, ValueError):
            return set()
        names = set()
        for parameter in signature.parameters.values():
            if parameter.kind is inspect.Parameter.VAR_KEYWORD:
                return set()  # accepts anything
            if parameter.name != "self":
                names.add(parameter.name)
        return names

    def _unaccepted_parameters(self, delegate: Any, kwargs: Dict[str, Any]) -> set:
        """Supplied names the delegate cannot take, after the facade's own
        translations (`repo_url` -> `repository_url`) are accounted for."""
        accepted = self._accepted_parameters(delegate)
        if not accepted:
            return set()
        translated = {"repo_url"} if "repository_url" in accepted else set()
        return {name for name in kwargs if name not in accepted and name not in translated}

    def _get_parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["clone", "provision", "analyze", "env"],
                },
                "repo_url": {"type": "string", "description": "clone: repository URL"},
                "ref": {"type": "string", "description": "clone: git ref (optional)"},
                "project_path": {"type": "string", "description": "analyze: project directory"},
                "java_version": {
                    "type": "string",
                    "description": "provision: JDK version. Use alone or with java_distribution/java_capabilities; do not combine with maven_version or packages.",
                },
                "java_distribution": {
                    "type": "string",
                    "enum": ["openjdk", "graalvm"],
                    "description": "provision/env: select a JVM distribution. Provision acquires OpenJDK via apt or Oracle GraalVM via verified archive. Omission keeps the selected family, or defaults to OpenJDK if none is registered. Both use the same JAVA_HOME/PATH activation.",
                },
                "java_capabilities": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["javac", "native-image"]},
                    "description": "provision/env: required tools of the selected JVM. Provision always checks javac; request native-image only when the task needs it. Independent of distribution.",
                },
                "version": {
                    "type": "string",
                    "description": "env: optional version claim; Java and Maven are measured by the tool.",
                },
                "maven_version": {
                    "type": "string",
                    "description": (
                        "provision: Apache Maven version floor, spelled major[.minor[.patch]] "
                        "— do not combine with java_version or packages. "
                        "(for example '3.9'). Installs the distribution under /opt, activates "
                        "it, and verifies mvn -version in the domain dispatches resolve."
                    ),
                },
                "packages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "provision: apt packages to install. Use in a separate call from java_version or maven_version.",
                },
                "tool": {
                    "type": "string",
                    "description": (
                        "env: runtime being registered; match the executable "
                        "(e.g. 'java' for bin/java, 'maven' for bin/mvn)"
                    ),
                },
                "executable": {
                    "type": "string",
                    "description": (
                        "env: absolute container executable path to validate, canonicalize, "
                        "register, and activate"
                    ),
                },
                "env": {"type": "object", "description": "env: variables to set"},
                "activate": {
                    "type": "boolean",
                    "enum": [True],
                    "description": (
                        "env: must be true; a successful public env call atomically "
                        "activates the validated executable"
                    ),
                },
                "requirement": {
                    "type": "string",
                    "description": (
                        "version requirement the measured executable must satisfy. "
                        "env: for the executable being registered (for example '[21,)'). "
                        "provision: only with maven_version (for example '[3.9,)'); "
                        "java_version already names the JDK."
                    ),
                },
            },
            "required": ["action"],
            # No allOf/if-then here: OpenAI function calling refuses
            # oneOf/anyOf/allOf/enum/const/not at the schema top level (live
            # 2026-08-09). The env branch's activation default is enforced in
            # execute — absent activate is forced True, explicit False refused
            # — so the wire schema does not need to state it.
            # The delegates accept more than the documented surface
            # (target_directory, update_context, version, activate,
            # path_prepend, ...); pass everything through to them.
            "additionalProperties": True,
        }
