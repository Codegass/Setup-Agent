"""The JDK SAG chose is the JDK the build runs on, until a build on it has failed.

The survey chooses one JDK major for a Maven project (`choose_java_major` with
the persisted requirements and no active JDK: the newest LTS the project's CI
builds and tests on, else the version file's, else the newest LTS the declared
range allows). While that choice is HELD, the build pre-flight makes the
chosen major the active JDK before every build it checks, whatever the model
installed or activated meanwhile.

Order of authority, one rule for every configuration:

1. a pinned acceptance task's launcher JDK, when a task is bound and its steps
   name one JDK (steps on different JDKs hold nothing at all: each step runs
   on the JDK the model activates for it);
2. a floor the build tool itself printed (the pre-flight's repair path);
3. the hold on the survey's choice.

A CI or version-file choice is held past declarations SAG cannot resolve,
except when the resolved declarations themselves exclude it (an enforcer
floor above every JDK the CI launches on): then the pre-flight preserves the
active JDK as it did before holds existed.

The hold ends when a build or test that ran on the held major ended without
success (it failed, or the controller ended it), or when installing the held
major failed. After that the pre-flight behaves as it did before holds
existed: an active JDK inside the declared range is kept, so a JDK the model
provisions is honoured.

What ended the hold is stored in the container next to the manifest, in
``/workspace/.setup_agent/java_hold.json``. It belongs to the container, not
to one command: `continue` and `run` start their own evidence run ids in the
same container and see what an earlier command learned there (as they see the
runner floors stored there), and a fresh container starts held. The writers
record only facts ("a build on Java 17 ended without success"); whether that
ends the hold is decided where the hold is read. Reading or writing it never
raises and never blocks a build. A state that cannot be read holds nothing
(the pre-flight then behaves as it did before holds existed).
"""

from __future__ import annotations

import base64
import json
import shlex
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from loguru import logger

from .java_versions import choose_java_major, java_major

JAVA_HOLD_PATH = "/workspace/.setup_agent/java_hold.json"
# v2: the state belongs to the container; v1 carried the run id that wrote it.
JAVA_HOLD_SCHEMA_VERSION = 2

# A choice made from the CI workflow or a version file does not depend on the
# declared range, so declarations SAG cannot resolve do not stop it.
_BASES_PAST_UNRESOLVED = frozenset({"ci-workflow", "version-file"})
TASK_BASIS = "task"


@dataclass(frozen=True)
class HeldJava:
    """The JDK major the hold makes active, and why, in plain words."""

    major: str
    basis: str
    reason: str


def _files_text(files: Any) -> str:
    if not isinstance(files, (list, tuple)):
        return ""
    names = [str(name) for name in files if str(name or "").strip()][:3]
    return f" ({', '.join(names)})" if names else ""


def choice_reason(basis: str, manifest: Optional[Mapping[str, Any]] = None) -> str:
    """Why the held major is the one, as the pre-flight line says it."""
    manifest = manifest or {}
    if basis == TASK_BASIS:
        return "the pinned task's steps run on it"
    if basis == "ci-workflow":
        return "the project's CI builds and tests on it" + _files_text(
            manifest.get("ci_java_version_files")
        )
    if basis == "version-file":
        return "the repository's Java version file names it"
    if basis == "newest-lts-in-range":
        return "it is the newest LTS the build config allows"
    if basis == "lowest-in-range":
        return "no LTS lies inside the declared range, so it is the lowest version the build config allows"
    if basis == "upper-bound":
        return "it is the highest version the build config allows"
    return "the survey chose it"


def survey_choice(requirements: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """The survey's choice from the persisted requirements: (major, basis).

    The survey computes its choice with exactly this call on exactly these
    requirements, so this is the one choice the manifest records.
    """
    choice = choose_java_major(dict(requirements))
    return choice.major, choice.basis


def choice_is_held(major: Any, basis: Any, unresolved: Any) -> bool:
    """Whether the hold applies to a choice: a choice exists, and unresolved
    declarations, if any, do not bear on it."""
    if not str(major or "").strip() or not str(basis or "").strip():
        return False
    return not unresolved or basis in _BASES_PAST_UNRESOLVED


def task_java_majors(orchestrator: Any) -> tuple[str, ...]:
    """The distinct launcher JDKs a bound pinned task's steps name, in order."""
    task = getattr(orchestrator, "acceptance_task", None)
    majors: list[str] = []
    for step in getattr(task, "steps", None) or ():
        major = getattr(step, "java_major", None)
        if major is not None and str(major) not in majors:
            majors.append(str(major))
    return tuple(majors)


def task_java_major(orchestrator: Any) -> Optional[str]:
    """The one launcher JDK a bound pinned task's steps run on, or None (no
    task, no JDK named, or steps on different JDKs)."""
    majors = task_java_majors(orchestrator)
    return majors[0] if len(majors) == 1 else None


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": JAVA_HOLD_SCHEMA_VERSION,
        "builds_without_success": [],
        "failed_installs": [],
    }


def read_hold_state(orchestrator: Any) -> Optional[dict[str, Any]]:
    """What ended the hold in this container; an empty set when nothing has;
    None when the state cannot be read."""
    from sag.runtime.container_io import read_container_text

    try:
        raw = read_container_text(orchestrator, JAVA_HOLD_PATH, exact_bytes=True)
    except Exception as exc:
        logger.debug(f"JDK hold state unreadable: {exc}")
        return None
    if raw is None or not str(raw).strip():
        return _empty_state()
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    state = _empty_state()
    for key in ("builds_without_success", "failed_installs"):
        values = payload.get(key)
        if isinstance(values, list):
            state[key] = [str(value) for value in values if java_major(str(value))]
    return state


def release_reason(state: Optional[Mapping[str, Any]], major: Any) -> Optional[str]:
    """Why the hold on ``major`` has ended: "build" (a build on it did not
    succeed), "install" (installing it failed), or None (it has not)."""
    if not state:
        return None
    wanted = java_major(str(major or ""))
    if wanted is None:
        return None

    def recorded(key: str) -> bool:
        return any(java_major(str(value)) == wanted for value in state.get(key) or ())

    if recorded("builds_without_success"):
        return "build"
    if recorded("failed_installs"):
        return "install"
    return None


def released(state: Optional[Mapping[str, Any]], major: Any) -> bool:
    """Whether the hold on ``major`` has ended."""
    return release_reason(state, major) is not None


def _write(orchestrator: Any, state: Mapping[str, Any]) -> bool:
    from sag.runtime.container_io import resolve_control_execute

    content = json.dumps(state, sort_keys=True)
    try:
        writer = getattr(orchestrator, "write_file", None)
        if callable(writer):
            result = writer(JAVA_HOLD_PATH, content)
            return not (
                isinstance(result, dict)
                and (result.get("success") is False or result.get("exit_code", 0) != 0)
            )
        execute = resolve_control_execute(orchestrator)
        if execute is None:
            return False
        payload = base64.b64encode(content.encode("utf-8")).decode("ascii")
        directory = JAVA_HOLD_PATH.rsplit("/", 1)[0]
        temporary = f"{JAVA_HOLD_PATH}.tmp"
        result = (
            execute(
                f"mkdir -p {shlex.quote(directory)} && "
                f"printf %s {shlex.quote(payload)} | base64 -d > {shlex.quote(temporary)} && "
                f"mv -f {shlex.quote(temporary)} {shlex.quote(JAVA_HOLD_PATH)}"
            )
            or {}
        )
        return result.get("exit_code", 0) == 0 and result.get("success") is not False
    except Exception as exc:
        logger.warning(f"JDK hold state not written: {exc}")
        return False


def _record(orchestrator: Any, key: str, major: Any) -> bool:
    normalized = java_major(str(major or ""))
    if normalized is None:
        return False
    state = read_hold_state(orchestrator)
    if state is None:
        state = _empty_state()
    if normalized in state[key]:
        return True
    state[key] = [*state[key], normalized]
    return _write(orchestrator, state)


def record_build_without_success(orchestrator: Any, major: Any) -> bool:
    """A build or test on Java ``major`` ended without success."""
    return _record(orchestrator, "builds_without_success", major)


# The Maven tool's code for a build Maven's own version contract refused (an
# enforcer `requireMavenVersion` rule, the Maven a plugin requires): the build
# stopped because of the Maven that ran it, before any compiler ran.
MAVEN_VERSION_CONTRACT_ERROR = "MAVEN_VERSION_ERROR"
# Set by the Maven tool on a MAVEN_VERSION_ERROR result: True only when the
# log shows Maven's version contract is what ended the build
# (`maven_version_refusal.maven_version_contract_ended_build`). The handler
# gives the code whenever the enforcer's Maven line is in the log, also when
# the build went on and failed for another reason.
MAVEN_VERSION_REFUSED_KEY = "maven_version_refused"


def refused_by_maven_version(error_code: Any, metadata: Any = None) -> bool:
    """Whether a build that did not succeed was refused for the Maven that ran
    it, not for the JDK it ran on.

    Such a build is not recorded as a build without success: it says nothing
    about the held JDK, so the hold stands. Both must hold: the tool's own
    classification (``MAVEN_VERSION_ERROR``), and its reading of the log that
    the version contract is what ended the build
    (``metadata[MAVEN_VERSION_REFUSED_KEY]`` is True). A build that failed
    before compilation for another reason (an enforcer rule on the Java
    version among them) still ends the hold, and so does a build that went on
    past a non-fatal Maven line and failed there.
    """
    return (
        error_code == MAVEN_VERSION_CONTRACT_ERROR
        and isinstance(metadata, Mapping)
        and metadata.get(MAVEN_VERSION_REFUSED_KEY) is True
    )


def record_failed_install(orchestrator: Any, major: Any) -> bool:
    """Installing or activating Java ``major`` failed."""
    return _record(orchestrator, "failed_installs", major)


def held_java(
    orchestrator: Any,
    requirements: Optional[Mapping[str, Any]],
    *,
    manifest: Optional[Mapping[str, Any]] = None,
    state: Optional[Mapping[str, Any]] = None,
    task_major: Optional[str] = None,
) -> Optional[HeldJava]:
    """The JDK the hold makes active now, or None (no choice, or released).

    ``task_major`` is a bound pinned task's launcher JDK: it is held in place
    of the survey's choice.
    """
    if state is None:
        state = read_hold_state(orchestrator)
        if state is None:
            return None
    if task_major:
        if released(state, task_major):
            return None
        return HeldJava(str(task_major), TASK_BASIS, choice_reason(TASK_BASIS))
    if not choice_applies(requirements):
        return None
    major, basis = survey_choice(requirements)
    if released(state, major):
        return None
    return HeldJava(str(major), str(basis), choice_reason(str(basis), manifest))


def choice_applies(requirements: Optional[Mapping[str, Any]]) -> bool:
    """Whether the pre-flight holds the survey's choice made from these
    requirements, before anything has ended the hold.

    A choice exists, unresolved declarations (if any) do not bear on it, and
    past unresolved declarations the ones SAG did resolve admit it. The survey
    records this answer (`java_choice_held`), so every site that says builds
    run on the choice says it only when the pre-flight holds it.
    """
    if not isinstance(requirements, Mapping):
        return False
    major, basis = survey_choice(requirements)
    if not choice_is_held(major, basis, requirements.get("unresolved")):
        return False
    return not requirements.get("unresolved") or _inside_resolved_range(requirements, major)


def _inside_resolved_range(requirements: Mapping[str, Any], major: Any) -> bool:
    """Whether the declarations SAG did resolve admit ``major`` (True when
    they bound nothing), by the rule that filters the choice itself: an
    install takes the major's newest patch, so a patch-level floor inside the
    major (17.0.5 or newer) admits it."""
    from .java_versions import _range_admits_major, java_requirements_range

    bound = java_requirements_range(dict(requirements))
    if bound is None:
        return True
    if bound.empty:
        return False
    return _range_admits_major(bound, int(str(major)))


def kept_clause(declared: Optional[str] = None) -> str:
    """Which JDK the model provisions is kept once the hold has ended.

    ``declared`` is the declared range in words ("17 or newer"); "" names the
    range without spelling it (the line already does); None: no range bounds
    what is kept (nothing declared, or a declaration SAG cannot resolve, where
    the pre-flight preserves any active JDK).
    """
    if declared is None:
        return "a JDK you provision is kept"
    if not declared:
        return "a JDK you provision inside the declared range is kept"
    return f"a JDK you provision inside the declared range ({declared}) is kept"


def declared_range_text(requirements: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The declared range in words for `kept_clause`, or None when no range
    bounds what is kept."""
    from .java_versions import describe_declared_java, java_requirements_range

    if not isinstance(requirements, Mapping) or requirements.get("unresolved"):
        return None
    bound = java_requirements_range(dict(requirements))
    if bound is None or bound.empty or (bound.lower is None and bound.upper is None):
        return None
    return describe_declared_java(dict(requirements))


def hold_end_sentence(major: str, declared: Optional[str] = None) -> str:
    return f"After a build on Java {major} has failed, {kept_clause(declared)}."


def released_sentence(major: str, reason: Any, declared: Optional[str] = None) -> str:
    """What is true once the hold on ``major`` has ended, by what ended it."""
    if reason == "install":
        return f"Java {major} could not be installed, so {kept_clause(declared)}."
    return f"A build on Java {major} did not succeed, so {kept_clause(declared)}."


def _majors_text(majors: Sequence[str]) -> str:
    return ", ".join(majors[:-1]) + f" and {majors[-1]}" if len(majors) > 1 else majors[0]


def java_line_sentence(
    major: Any,
    *,
    released_now: Any = False,
    task_major: Any = None,
    declared: Optional[str] = None,
) -> str:
    """What the java line says will happen with the choice.

    ``released_now``: False, or why the hold ended ("build", "install"; True
    reads as "build"). ``task_major``: a bound task's JDK, or the several JDKs
    its steps name (then nothing is held).
    """
    if isinstance(task_major, (list, tuple)):
        task_majors = tuple(str(value) for value in task_major if value is not None)
    else:
        task_majors = (str(task_major),) if task_major else ()
    if len(task_majors) > 1:
        return (
            f"The pinned task's steps run on Java {_majors_text(task_majors)}, so builds are "
            "not held on one JDK."
        )
    single = task_majors[0] if task_majors else None
    held = str(single or major or "").strip()
    if not held:
        return ""
    if released_now:
        reason = "build" if released_now is True else released_now
        return released_sentence(held, reason, declared)
    if single and single != str(major or ""):
        return (
            f"Builds run on Java {held}, the JDK the pinned task's steps run on, "
            "until a build on it has failed."
        )
    return f"Builds run on Java {held} until a build on it has failed."


def hold_view(orchestrator: Any, chosen_major: Any) -> tuple[Optional[str], Any]:
    """(why the hold on the JDK builds run on has ended, or None; the bound
    task's JDK, or the several its steps name) for the sites that show it."""
    if orchestrator is None:
        return None, None
    task_majors = task_java_majors(orchestrator)
    if len(task_majors) > 1:
        return None, task_majors
    task_major = task_majors[0] if task_majors else None
    held = task_major or chosen_major
    if not held:
        return None, task_major
    return release_reason(read_hold_state(orchestrator), held), task_major


def majors_differ(requested: Any, held: Any) -> bool:
    return java_major(str(requested or "")) != java_major(str(held or ""))


__all__: Sequence[str] = (
    "JAVA_HOLD_PATH",
    "HeldJava",
    "choice_applies",
    "choice_is_held",
    "choice_reason",
    "declared_range_text",
    "held_java",
    "hold_end_sentence",
    "hold_view",
    "java_line_sentence",
    "kept_clause",
    "read_hold_state",
    "record_build_without_success",
    "record_failed_install",
    "release_reason",
    "released",
    "released_sentence",
    "survey_choice",
    "task_java_major",
    "task_java_majors",
)
