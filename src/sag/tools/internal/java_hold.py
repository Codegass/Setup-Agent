"""The JDK SAG chose is the JDK the build runs on, until a build on it has failed.

The survey chooses one JDK major for a Maven project (`choose_java_major` with
the persisted requirements and no active JDK: the newest LTS the project's CI
builds and tests on, else the version file's, else the newest LTS the declared
range allows). While that choice is HELD, the build pre-flight makes the
chosen major the active JDK before every build it checks, whatever the model
installed or activated meanwhile.

Order of authority, one rule for every configuration:

1. a pinned acceptance task's launcher JDK, when a task is bound;
2. a floor the build tool itself printed (the pre-flight's repair path);
3. the hold on the survey's choice.

The hold ends for the rest of the run when a build or test of this run that
ran on the held major ended without success (it failed, or the controller
ended it), or when installing the held major failed. After that the
pre-flight behaves as it did before holds existed: an active JDK inside the
declared range is kept, so a JDK the model provisions is honoured.

What ended the hold is stored in the container next to the manifest, in
``/workspace/.setup_agent/java_hold.json``, tied to the run that wrote it: a
new engine in the same run reads it, a new run starts held. The writers record
only facts ("a build on Java 17 ended without success"); whether that ends the
hold is decided where the hold is read. Reading or writing it never raises and
never blocks a build. A state that cannot be read holds nothing (the
pre-flight then behaves as it did before holds existed).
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
JAVA_HOLD_SCHEMA_VERSION = 1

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


def task_java_major(orchestrator: Any) -> Optional[str]:
    """The launcher JDK of a bound pinned task's first step that names one."""
    task = getattr(orchestrator, "acceptance_task", None)
    for step in getattr(task, "steps", None) or ():
        major = getattr(step, "java_major", None)
        if major is not None:
            return str(major)
    return None


def _empty_state(run_id: str) -> dict[str, Any]:
    return {
        "schema_version": JAVA_HOLD_SCHEMA_VERSION,
        "run_id": run_id,
        "builds_without_success": [],
        "failed_installs": [],
    }


def _current_run_id() -> str:
    from sag.agent.invocation_receipts import active_receipt_run_id

    return active_receipt_run_id()


def read_hold_state(orchestrator: Any) -> Optional[dict[str, Any]]:
    """This run's hold facts; an empty set for a new run; None when unreadable."""
    from sag.runtime.container_io import read_container_text

    run_id = _current_run_id()
    try:
        raw = read_container_text(orchestrator, JAVA_HOLD_PATH, exact_bytes=True)
    except Exception as exc:
        logger.debug(f"JDK hold state unreadable: {exc}")
        return None
    if raw is None or not str(raw).strip():
        return _empty_state(run_id)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("run_id") != run_id:
        # Another run wrote it: this run starts held.
        return _empty_state(run_id)
    state = _empty_state(run_id)
    for key in ("builds_without_success", "failed_installs"):
        values = payload.get(key)
        if isinstance(values, list):
            state[key] = [str(value) for value in values if java_major(str(value))]
    return state


def released(state: Optional[Mapping[str, Any]], major: Any) -> bool:
    """Whether the hold on ``major`` has ended in this run."""
    if not state:
        return False
    wanted = java_major(str(major or ""))
    if wanted is None:
        return False
    return any(
        java_major(str(value)) == wanted
        for key in ("builds_without_success", "failed_installs")
        for value in state.get(key) or ()
    )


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
        state = _empty_state(_current_run_id())
    if normalized in state[key]:
        return True
    state[key] = [*state[key], normalized]
    return _write(orchestrator, state)


def record_build_without_success(orchestrator: Any, major: Any) -> bool:
    """A build or test of this run on Java ``major`` ended without success."""
    return _record(orchestrator, "builds_without_success", major)


def record_failed_install(orchestrator: Any, major: Any) -> bool:
    """Installing or activating Java ``major`` failed in this run."""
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
    if not isinstance(requirements, Mapping):
        return None
    major, basis = survey_choice(requirements)
    if not choice_is_held(major, basis, requirements.get("unresolved")):
        return None
    if released(state, major):
        return None
    return HeldJava(str(major), str(basis), choice_reason(str(basis), manifest))


def hold_end_sentence(major: str) -> str:
    return f"After a build on Java {major} has failed, a JDK you provision is kept."


def java_line_sentence(
    major: Any, *, released_now: bool = False, task_major: Optional[str] = None
) -> str:
    """What the java line says will happen with the choice."""
    held = str(task_major or major or "").strip()
    if not held:
        return ""
    if released_now:
        return (
            f"A build on Java {held} did not succeed in this run, so a JDK you provision is kept."
        )
    if task_major and str(task_major) != str(major or ""):
        return (
            f"Builds run on Java {held}, the JDK the pinned task's steps run on, "
            "until a build on it has failed."
        )
    return f"Builds run on Java {held} until a build on it has failed."


def majors_differ(requested: Any, held: Any) -> bool:
    return java_major(str(requested or "")) != java_major(str(held or ""))


__all__: Sequence[str] = (
    "JAVA_HOLD_PATH",
    "HeldJava",
    "choice_is_held",
    "choice_reason",
    "held_java",
    "hold_end_sentence",
    "java_line_sentence",
    "read_hold_state",
    "record_build_without_success",
    "record_failed_install",
    "released",
    "survey_choice",
    "task_java_major",
)
