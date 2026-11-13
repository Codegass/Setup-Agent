"""The JDK majors a repository's own CI configuration builds and tests on.

A pure reader: it takes repository-relative file paths and their text and
returns facts. It runs nothing and reads nothing itself; the survey fetches
the files from the checkout and hands them over.

What it reads:

- GitHub Actions workflows, ``.github/workflows/*.yml`` and ``*.yaml``, and the
  repository's local composite actions, ``.github/actions/*/action.yml|yaml``.
- Only when the workflows name no released JDK: the version files
  ``.java-version``, ``.sdkmanrc`` and ``.tool-versions``.

What it does NOT read: Jenkinsfile, ``.travis.yml``, Azure Pipelines, CircleCI,
GitLab CI or any other CI system. A repository whose CI lives there names no
JDK to this reader.

A JDK counts only when a job that builds AND runs the tests sets it up: a job
with a ``run:`` step that calls Maven or Gradle (``mvn``, ``mvnw``, ``gradle``,
``gradlew``) with a goal or task that runs the tests, and without switching
them off (``-DskipTests``, ``-Dmaven.test.skip``, ``-x test``, ``-x check``).
JDKs that only analysis, release, publishing or documentation jobs set up are
returned apart (``other_majors``) and are not candidates. Early-access and
other not-yet-released versions name nothing.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import yaml

# Bounds on the work: never more files, nor larger ones, than these.
MAX_CI_FILES = 60
MAX_CI_FILE_BYTES = 200_000
# Bounds inside one file, so an aliased or generated workflow cannot blow up.
_MAX_JOBS = 500
_MAX_STEPS = 500
_MAX_AXIS_VALUES = 256

VERSION_FILES = (".java-version", ".sdkmanrc", ".tool-versions")

_SETUP_ACTIONS = ("actions/setup-java", "oracle-actions/setup-java", "graalvm/setup-graalvm")
_CODE_SCANNING_ACTIONS = ("github/codeql-action/",)
_WORKFLOW_RE = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
_ACTION_RE = re.compile(r"^\.github/actions/([^/]+)/action\.ya?ml$")
_EXPRESSION_RE = re.compile(r"^\$\{\{\s*([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)\s*\}\}$")
_ACTIONS_EXPRESSION_RE = re.compile(r"\$\{\{.*?\}\}")
_EXPRESSION_WORD = "SAG_ACTIONS_EXPRESSION"
_GA_VERSION_RE = re.compile(r"^(?:1\.)?(\d+)(?:\.(?:\d+|x))*(?:\+\d+)?$")
_NOT_RELEASED_WORDS = ("ea", "beta", "rc", "latest", "lts")

# Maven lifecycle phases that run the unit tests (the `test` phase and every
# phase after it). A plugin goal alone (`help:evaluate`, `release:prepare`,
# `versions:set`) is not a build that runs the tests.
_MAVEN_TEST_PHASES = frozenset(
    {
        "test",
        "prepare-package",
        "package",
        "pre-integration-test",
        "integration-test",
        "post-integration-test",
        "verify",
        "install",
        "deploy",
    }
)
_MAVEN_OPTIONS_WITH_VALUE = frozenset(
    {
        "-f",
        "--file",
        "-s",
        "--settings",
        "-gs",
        "--global-settings",
        "-t",
        "--toolchains",
        "-pl",
        "--projects",
        "-P",
        "--activate-profiles",
        "-T",
        "--threads",
        "-rf",
        "--resume-from",
        "-l",
        "--log-file",
        "-b",
        "--builder",
    }
)
_GRADLE_TEST_TASKS = frozenset({"test", "check", "build"})
_GRADLE_TESTS_OFF = frozenset({"test", "check"})
_MAVEN_LAUNCHERS = frozenset({"mvn", "mvnw", "mvn.cmd", "mvnw.cmd"})
_GRADLE_LAUNCHERS = frozenset({"gradle", "gradlew", "gradle.bat", "gradlew.bat"})
_COMMAND_PREFIXES = frozenset({"sudo", "time", "exec", "xvfb-run", "env"})


@dataclass(frozen=True)
class CiJavaVersions:
    """What the CI configuration names, and where each major was read."""

    majors: Tuple[int, ...] = ()
    sources: Dict[int, Tuple[Tuple[str, str], ...]] = field(default_factory=dict)
    other_majors: Tuple[int, ...] = ()
    other_sources: Dict[int, Tuple[Tuple[str, str], ...]] = field(default_factory=dict)
    skipped: Tuple[str, ...] = ()
    files_read: Tuple[str, ...] = ()
    version_file_major: Optional[int] = None
    version_file: Optional[str] = None

    @property
    def files(self) -> Tuple[str, ...]:
        """The workflow files the test-running build jobs' majors came from."""
        seen: List[str] = []
        for major in self.majors:
            for path, _job in self.sources.get(major, ()):
                if path not in seen:
                    seen.append(path)
        return tuple(sorted(seen))


def java_major_from_ci_value(value: Any) -> Optional[int]:
    """The major a released-JDK literal names, or None.

    `17`, `'17'`, `17.0.x`, `1.8` (8) and `8.0.452` (8) are released versions.
    Anything early-access or otherwise not a release (`21-ea`, `EA`, `latest`,
    `lts`, `25-beta`, `rc`) names nothing.
    """
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip().strip("'\"").strip()
    lowered = text.lower()
    if not text or "-" in text or any(word in lowered for word in _NOT_RELEASED_WORDS):
        return None
    match = _GA_VERSION_RE.fullmatch(text)
    if not match:
        return None
    major = int(match.group(1))
    if text.startswith("1.") and major < 5:
        return None
    if major < 5 or major > 99:
        return None
    return major


def _version_file_major(path: str, text: str) -> Optional[int]:
    """One major from `.java-version`, `.sdkmanrc` or `.tool-versions`."""
    name = path.rsplit("/", 1)[-1]
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if name == ".sdkmanrc":
            key, sep, value = line.partition("=")
            if not sep or key.strip() != "java":
                continue
        elif name == ".tool-versions":
            parts = line.split()
            if len(parts) < 2 or parts[0] != "java":
                continue
            value = parts[1]
        else:
            value = line
        value = value.strip()
        if re.search(r"(?i)(?:^|[^a-z])(?:ea|early)(?:[^a-z]|$)", value):
            return None
        match = re.match(r"^(?:[A-Za-z][A-Za-z0-9_]*-)?(?:1\.)?(\d+)(?:[.+_-]|$)", value)
        if not match:
            return None
        major = int(match.group(1))
        return major if 5 <= major <= 99 else None
    return None


def _command_segments(script: str) -> List[List[str]]:
    """Shell commands of a `run:` script, each as its words."""
    text = re.sub(r"\\\r?\n", " ", str(script or ""))
    # A `${{ ... }}` expression is one opaque word, never goals or tasks.
    text = _ACTIONS_EXPRESSION_RE.sub(_EXPRESSION_WORD, text)
    segments: List[List[str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for piece in re.split(r"&&|\|\||;|\|", line):
            piece = piece.strip()
            if not piece:
                continue
            try:
                words = shlex.split(piece, comments=True)
            except ValueError:
                words = piece.split()
            if words:
                segments.append(words)
    return segments


def _launcher(word: str) -> Optional[str]:
    base = word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if base in _MAVEN_LAUNCHERS:
        return "maven"
    if base in _GRADLE_LAUNCHERS:
        return "gradle"
    return None


def _not_a_goal(word: str) -> bool:
    """Options, `${{ }}` expressions and shell variables are not goals or tasks."""
    return word.startswith(("-", "$")) or _EXPRESSION_WORD in word


def _maven_runs_tests(args: Sequence[str]) -> bool:
    # Reuse the one reader SAG already has for "this -D switches tests off".
    from sag.tools.internal.build_utils import _maven_skips_tests

    if _maven_skips_tests(args):
        return False
    goals: List[str] = []
    skip_next = False
    for word in args:
        if skip_next:
            skip_next = False
            continue
        if word in _MAVEN_OPTIONS_WITH_VALUE:
            skip_next = True
            continue
        if _not_a_goal(word):
            continue
        goals.append(word)
    if not goals:
        return True  # The project's default goal.
    return any(goal in _MAVEN_TEST_PHASES for goal in goals)


def _gradle_runs_tests(args: Sequence[str]) -> bool:
    tasks: List[str] = []
    excluded: set[str] = set()
    skip_next = False
    for word in args:
        if skip_next:
            excluded.add(word.lstrip(":"))
            skip_next = False
            continue
        if word in ("-x", "--exclude-task"):
            skip_next = True
            continue
        if _not_a_goal(word):
            continue
        tasks.append(word.rsplit(":", 1)[-1])
    if excluded & _GRADLE_TESTS_OFF:
        return False
    if not tasks:
        return True
    return any(task in _GRADLE_TEST_TASKS or task.endswith(("test", "Test")) for task in tasks)


def runs_tested_build(script: Any) -> bool:
    """True when a `run:` script calls Maven or Gradle in a way that runs the tests."""
    if not isinstance(script, str):
        return False
    for words in _command_segments(script):
        index = 0
        while index < len(words) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[index]) or words[index] in _COMMAND_PREFIXES
        ):
            index += 1
        if index >= len(words):
            continue
        tool = _launcher(words[index])
        args = words[index + 1 :]
        if tool == "maven" and _maven_runs_tests(args):
            return True
        if tool == "gradle" and _gradle_runs_tests(args):
            return True
    return False


def _mapping(value: Any) -> Dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any, cap: int) -> List[Any]:
    return list(value[:cap]) if isinstance(value, list) else []


def _axis_values(matrix: Any, axis: str) -> Tuple[Optional[List[Any]], Optional[str]]:
    """Every value of one matrix axis: the list, plus include, minus exclude."""
    if not isinstance(matrix, dict):
        return None, "matrix is not a literal mapping"
    base = matrix.get(axis)
    values: List[Any] = []
    if isinstance(base, list):
        values.extend(base[:_MAX_AXIS_VALUES])
    elif base is not None:
        return None, f"matrix axis {axis} is not a literal list"
    include = matrix.get("include")
    for entry in _list(include, _MAX_AXIS_VALUES):
        if isinstance(entry, dict) and axis in entry:
            if entry.get("experimental") is True:
                continue  # An experimental entry names nothing.
            if entry[axis] not in values:
                values.append(entry[axis])
    for entry in _list(matrix.get("exclude"), _MAX_AXIS_VALUES):
        if isinstance(entry, dict) and set(entry) == {axis}:
            values = [value for value in values if value != entry[axis]]
    if not values:
        return None, f"matrix has no values for axis {axis}"
    return values, None


@dataclass
class _JobContext:
    path: str
    job_id: str
    matrix: Any
    env_layers: Tuple[Mapping[Any, Any], ...]


def _resolve_value(raw: Any, context: _JobContext) -> Tuple[List[Any], Optional[str]]:
    """The literal values one `java-version` stands for, or why it names none."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return [raw], None
    if not isinstance(raw, str):
        return [], "java-version is not a literal"
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return [], "java-version is empty"
    text = lines[-1]  # setup-java puts the LAST listed version on JAVA_HOME.
    if "${{" not in text:
        return [text], None
    match = _EXPRESSION_RE.fullmatch(text)
    if not match:
        return [], f"java-version expression {text!r} cannot be resolved"
    scope, name = match.groups()
    if scope == "matrix":
        values, why = _axis_values(context.matrix, name)
        if values is None:
            return [], f"java-version {text!r}: {why}"
        literals: List[Any] = []
        for value in values:
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                literals.append(value)
        return literals, None
    if scope == "env":
        for layer in context.env_layers:
            if name in layer:
                value = layer[name]
                if isinstance(value, str) and "${{" in value:
                    return [], f"java-version {text!r}: env value is an expression"
                return [value], None
        return [], f"java-version {text!r}: no such env entry"
    return [], f"java-version {text!r} cannot be resolved"


def _setup_uses(uses: Any) -> bool:
    if not isinstance(uses, str):
        return False
    name = uses.strip().lower().split("@", 1)[0].rstrip("/")
    return name in _SETUP_ACTIONS


def _local_action_name(uses: Any) -> Optional[str]:
    if not isinstance(uses, str):
        return None
    match = re.fullmatch(r"\./\.github/actions/([^/@]+)/?", uses.strip())
    return match.group(1) if match else None


class _Collector:
    def __init__(self) -> None:
        self.tested: Dict[int, List[Tuple[str, str]]] = {}
        self.other: Dict[int, List[Tuple[str, str]]] = {}
        self.skipped: List[str] = []

    def skip(self, path: str, job_id: Optional[str], reason: str) -> None:
        where = f"{path} job {job_id}" if job_id else path
        self.skipped.append(f"{where}: {reason}")

    @staticmethod
    def _add(target: Dict[int, List[Tuple[str, str]]], major: int, origin: Tuple[str, str]):
        origins = target.setdefault(major, [])
        if origin not in origins:
            origins.append(origin)


def _job_steps(
    steps: Sequence[Any], actions: Mapping[str, Any], collector: _Collector, path: str, job_id: str
) -> List[Tuple[Dict[Any, Any], Mapping[Any, Any]]]:
    """The job's steps with each local composite action's steps written in (one level)."""
    expanded: List[Tuple[Dict[Any, Any], Mapping[Any, Any]]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        local = _local_action_name(step.get("uses"))
        if local is None:
            expanded.append((step, _mapping(step.get("env"))))
            continue
        if local not in actions:
            collector.skip(path, job_id, f"local action {local} was not read")
            continue
        action = actions[local]
        runs = _mapping(_mapping(action).get("runs"))
        for inner in _list(runs.get("steps"), _MAX_STEPS):
            if isinstance(inner, dict):
                # One level only: a local action called from inside an action is not read.
                if _local_action_name(inner.get("uses")) is not None:
                    collector.skip(path, job_id, f"nested local action inside {local} not read")
                    continue
                expanded.append((inner, _mapping(step.get("env"))))
    return expanded


def _read_workflow(
    path: str, document: Any, actions: Mapping[str, Any], collector: _Collector
) -> None:
    if not isinstance(document, dict):
        collector.skip(path, None, "not a workflow mapping")
        return
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        collector.skip(path, None, "no jobs")
        return
    workflow_env = _mapping(document.get("env"))
    for index, (job_id, job) in enumerate(jobs.items()):
        if index >= _MAX_JOBS:
            collector.skip(path, None, f"more than {_MAX_JOBS} jobs")
            break
        if not isinstance(job, dict):
            continue
        job_id = str(job_id)
        context = _JobContext(
            path=path,
            job_id=job_id,
            matrix=_mapping(job.get("strategy")).get("matrix"),
            env_layers=(_mapping(job.get("env")), workflow_env),
        )
        setup_values: List[Any] = []
        tested = False
        scanning = False
        if isinstance(job.get("uses"), str):
            # A reusable workflow: its steps cannot be seen, so a java-version
            # input is read as its setup step and the job as a tested build.
            with_block = _mapping(job.get("with"))
            if "java-version" in with_block:
                values, why = _resolve_value(with_block["java-version"], context)
                if why:
                    collector.skip(path, job_id, why)
                setup_values.extend(values)
                tested = True
        else:
            raw_steps = job.get("steps")
            steps = _list(raw_steps, _MAX_STEPS)
            for step, step_env in _job_steps(steps, actions, collector, path, job_id):
                uses = step.get("uses")
                if isinstance(uses, str) and uses.strip().lower().startswith(
                    _CODE_SCANNING_ACTIONS
                ):
                    scanning = True
                if _setup_uses(uses):
                    with_block = _mapping(step.get("with"))
                    if "java-version" in with_block:
                        step_context = _JobContext(
                            path, job_id, context.matrix, (step_env, *context.env_layers)
                        )
                        values, why = _resolve_value(with_block["java-version"], step_context)
                        if why:
                            collector.skip(path, job_id, why)
                        setup_values.extend(values)
                    elif "java-version-file" in with_block:
                        collector.skip(path, job_id, "java-version-file is not read")
                    else:
                        collector.skip(path, job_id, "setup step names no java-version")
                if runs_tested_build(step.get("run")):
                    tested = True
        # A code-scanning job builds to analyse, not to test.
        target = collector.tested if tested and not scanning else collector.other
        for value in setup_values:
            major = java_major_from_ci_value(value)
            if major is None:
                collector.skip(path, job_id, f"java-version {value!r} is not a released JDK")
                continue
            collector._add(target, major, (path, job_id))


def _load(path: str, text: Any, collector: _Collector) -> Tuple[bool, Any]:
    if not isinstance(text, str):
        collector.skip(path, None, "could not be read")
        return False, None
    if len(text.encode("utf-8", errors="replace")) > MAX_CI_FILE_BYTES:
        collector.skip(path, None, f"larger than {MAX_CI_FILE_BYTES} bytes")
        return False, None
    try:
        return True, yaml.safe_load(text)
    except Exception as exc:  # unparseable YAML names nothing
        collector.skip(path, None, f"YAML could not be parsed ({type(exc).__name__})")
        return False, None


def read_ci_java_versions(files: Mapping[str, Optional[str]]) -> CiJavaVersions:
    """The JDK majors the repository's test-running CI build jobs set up.

    ``files`` maps repository-relative paths to their text (None when a file
    could not be read). Never raises.
    """
    collector = _Collector()
    files_read: List[str] = []
    try:
        ci_paths = sorted(
            str(path)
            for path in files
            if _WORKFLOW_RE.match(str(path)) or _ACTION_RE.match(str(path))
        )
        for path in ci_paths[MAX_CI_FILES:]:
            collector.skip(path, None, f"more than {MAX_CI_FILES} CI files")
        ci_paths = ci_paths[:MAX_CI_FILES]
        actions: Dict[str, Any] = {}
        workflows: List[Tuple[str, Any]] = []
        for path in ci_paths:
            loaded, document = _load(path, files[path], collector)
            if not loaded:
                continue
            files_read.append(path)
            action = _ACTION_RE.match(path)
            if action:
                actions.setdefault(action.group(1), document)
            else:
                workflows.append((path, document))
        for path, document in workflows:
            try:
                _read_workflow(path, document, actions, collector)
            except Exception as exc:  # one odd file never hides the others
                collector.skip(
                    path, None, f"could not be read as a workflow ({type(exc).__name__})"
                )
        version_file_major: Optional[int] = None
        version_file: Optional[str] = None
        if not collector.tested:
            for name in VERSION_FILES:
                text = files.get(name)
                if text is None:
                    continue
                if not isinstance(text, str) or len(text) > 4096:
                    collector.skip(name, None, "could not be read")
                    continue
                files_read.append(name)
                major = _version_file_major(name, text)
                if major is not None:
                    version_file_major, version_file = major, name
                    break
        other = {major: origins for major, origins in collector.other.items()}
        return CiJavaVersions(
            majors=tuple(sorted(collector.tested)),
            sources={major: tuple(origins) for major, origins in sorted(collector.tested.items())},
            other_majors=tuple(sorted(major for major in other if major not in collector.tested)),
            other_sources={major: tuple(origins) for major, origins in sorted(other.items())},
            skipped=tuple(collector.skipped),
            files_read=tuple(files_read),
            version_file_major=version_file_major,
            version_file=version_file,
        )
    except Exception as exc:  # pragma: no cover - the reader never raises
        return CiJavaVersions(
            skipped=(
                *collector.skipped,
                f"CI configuration could not be read ({type(exc).__name__})",
            ),
            files_read=tuple(files_read),
        )


def ci_candidate_paths(listing: Iterable[Tuple[str, int]]) -> Tuple[List[str], List[str]]:
    """Which listed files to read: (paths, skipped reasons), within the bounds."""
    chosen: List[str] = []
    skipped: List[str] = []
    ci = sorted(
        (path, size) for path, size in listing if _WORKFLOW_RE.match(path) or _ACTION_RE.match(path)
    )
    for position, (path, size) in enumerate(ci):
        if position >= MAX_CI_FILES:
            skipped.append(f"{path}: more than {MAX_CI_FILES} CI files")
        elif size > MAX_CI_FILE_BYTES:
            skipped.append(f"{path}: larger than {MAX_CI_FILE_BYTES} bytes")
        else:
            chosen.append(path)
    for path, size in listing:
        if path in VERSION_FILES:
            if size > 4096:
                skipped.append(f"{path}: larger than 4096 bytes")
            else:
                chosen.append(path)
    return chosen, skipped
