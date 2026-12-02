"""The JDK majors a repository's own CI configuration builds and tests on.

A pure reader: it takes repository-relative file paths and their text and
returns facts. It runs nothing and reads nothing itself; the survey fetches
the files from the checkout and hands them over.

What it reads:

- GitHub Actions workflows, ``.github/workflows/*.yml`` and ``*.yaml``, and the
  repository's local composite actions, ``.github/actions/*/action.yml|yaml``.
- Only when the workflows name no released JDK: the version files
  ``.java-version``, ``.sdkmanrc`` and ``.tool-versions``. For a project below
  the repository root, its own version files (``java/.java-version``) are read
  before the root's.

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

Which JDK a build step is launched on: the job's steps are read in order.
After `actions/setup-java` runs, `JAVA_HOME` and the front of `PATH` are those
of the JDK it set up last; earlier JDKs stay installed and reachable only
through `JAVA_HOME_<major>_<ARCH>` (a Maven toolchain, for example). So a
setup step without `if:` replaces the JDKs a later step can be launched on, a
setup step with `if:` (or inside a local action called under `if:`) adds to
them, since it may not have run, and an unconditional setup step whose version
cannot be read leaves the launcher unknown. Each test-running build step
counts the JDKs it can be launched on; JDKs the job sets up but launches no
such step on go to ``other_majors``. A build step that runs with a `JAVA_HOME`
the YAML sets (`env: JAVA_HOME:` on the step, the job or the workflow;
`JAVA_HOME=... mvn`; `export JAVA_HOME`) is listed under ``skipped`` and counts
nothing. A step that writes `JAVA_HOME` to `$GITHUB_ENV` leaves the launcher
unknown for the steps after it, until the next unconditional setup step. A
reusable workflow's `java-version` input counts as the JDK its tested build
runs on.

How a `run:` script is read:

- The command word may follow shell keywords and grouping (`then`, `do`,
  `else`, `if`, `!`, `(`, `{`), variable assignments, and launchers with their
  options (`sudo`, `env`, `xvfb-run -a`, `timeout 60m`, `nice`). A
  `bash -c '...'` or `sh -c "..."` string is read one level deep.
- A version or help request (`mvn -v`, `mvn --version`, `./mvnw --help`,
  `gradle --version`, `./gradlew -h`) is not a build. Maven's `-V` (show the
  version, then build) is.
- Tests are off with `-DskipTests`, `-Dmaven.test.skip` or
  `-Dmaven.test.skip.exec` (`=false` keeps them on), also when the flag sits
  in `MAVEN_ARGS` / `MAVEN_OPTS` (a leading assignment, or the step's, job's
  or workflow's `env:`), and with Gradle's `-x test|check` or
  `--exclude-task[=]test|check`.
- Not recognised: commands built at run time (`$(...)`, `eval`), shell
  functions and scripts the step calls (`./build.sh`), and `.mvn/maven.config`.

Bounds: at most 60 files, each at most 200,000 bytes and 2,000,000 bytes
together, and 20,000 steps evaluated in all (YAML aliases can repeat one step
many times); what is past a bound is listed under ``skipped``. A value that is
not a scalar is never walked or printed.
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
# All the CI files together: far above any real repository's .github folder
# (the largest of the 32 development projects holds about 143 KB).
MAX_CI_TOTAL_BYTES = 2_000_000
# Bounds inside one file, so an aliased or generated workflow cannot blow up.
_MAX_JOBS = 500
_MAX_STEPS = 500
_MAX_AXIS_VALUES = 256
# Steps evaluated across all files of one read (the largest development
# project evaluates a few hundred); aliases cannot multiply past this.
_MAX_STEP_EVALUATIONS = 20_000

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
    # The CI's tested-build commands (``ci_test_commands.read_ci_test_commands``),
    # read from the same files by the survey; None when not read.
    test_commands: Optional[Dict[str, Any]] = None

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


# Shell words that start a command without being it (`then mvn verify`).
_SHELL_KEYWORDS = frozenset(
    {"then", "do", "else", "elif", "if", "while", "until", "!", "(", "{", "time", "exec"}
)
# Launchers that run the command after their own options, and the options of
# each that take a value (`xvfb-run -s '-screen 0 ...' mvn verify`).
_COMMAND_PREFIXES = {
    "sudo": frozenset({"-u", "-g", "-C", "-h", "-p", "-U", "-r", "-t", "-D"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "xvfb-run": frozenset(
        {
            "-n",
            "--server-num",
            "-s",
            "--server-args",
            "-e",
            "--error-file",
            "-f",
            "--auth-file",
            "-p",
            "--xauth-protocol",
            "-w",
            "--wait",
        }
    ),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "stdbuf": frozenset(),
    "command": frozenset(),
}
# `timeout DURATION cmd`: one positional word before the command.
_PREFIXES_WITH_ONE_ARGUMENT = frozenset({"timeout"})
_SHELLS = frozenset({"bash", "sh", "dash", "zsh"})
# A version or help request prints and exits; it is not a build.
_MAVEN_INFO_OPTIONS = frozenset({"-v", "--version", "-version", "-h", "--help"})
_GRADLE_INFO_OPTIONS = frozenset({"-v", "--version", "-h", "--help", "-?"})
# Spellings that switch Maven's tests off beyond the shared reader's names.
_EXTRA_MAVEN_SKIP_PROPERTIES = frozenset({"maven.test.skip.exec"})
# Environment variables whose words Maven reads as its own arguments or JVM
# options; a `-DskipTests` in them switches the tests off too.
_MAVEN_ENV_ARGUMENTS = ("MAVEN_ARGS", "MAVEN_OPTS")
_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
# At most this many characters of one value appear in a skip reason.
_MAX_REASON_VALUE = 80


def _short(value: Any) -> str:
    """A bounded repr for a skip reason; only scalars are ever shown."""
    if not isinstance(value, (str, int, float, bool)) and value is not None:
        return f"<{type(value).__name__}>"
    text = repr(value)
    return text if len(text) <= _MAX_REASON_VALUE else text[: _MAX_REASON_VALUE - 3] + "..."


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
            # Grouping marks stuck to a word: `(cd`, `verify)`, `}`.
            cleaned: List[str] = []
            for word in words:
                if word and word[0] in "({" and len(word) > 1 and not word.startswith("${"):
                    cleaned.append(word[0])
                    word = word[1:]
                word = word.rstrip(")}") if not word.startswith("${") else word
                if word:
                    cleaned.append(word)
            if cleaned:
                segments.append(cleaned)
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


def _env_words(env: Mapping[Any, Any]) -> List[str]:
    """The words of MAVEN_ARGS / MAVEN_OPTS, from the assignments and env blocks."""
    words: List[str] = []
    for name in _MAVEN_ENV_ARGUMENTS:
        value = env.get(name)
        if isinstance(value, str):
            try:
                words.extend(shlex.split(value))
            except ValueError:
                words.extend(value.split())
    return words


def _maven_runs_tests(args: Sequence[str], env_words: Sequence[str] = ()) -> bool:
    # Reuse the one reader SAG already has for "this -D switches tests off".
    from sag.tools.internal.build_utils import _MAVEN_TRUTHY, _maven_skips_tests

    every = [*env_words, *args]
    if any(word in _MAVEN_INFO_OPTIONS for word in args):
        return False
    if _maven_skips_tests(every):
        return False
    for word in every:
        if word.startswith("-D"):
            name, sep, value = word[2:].partition("=")
            if name in _EXTRA_MAVEN_SKIP_PROPERTIES and (
                not sep or value.strip().lower() in _MAVEN_TRUTHY
            ):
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
    if any(word in _GRADLE_INFO_OPTIONS for word in args):
        return False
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
        if word.startswith("--exclude-task="):
            excluded.add(word.partition("=")[2].lstrip(":"))
            continue
        if _not_a_goal(word):
            continue
        tasks.append(word.rsplit(":", 1)[-1])
    if excluded & _GRADLE_TESTS_OFF:
        return False
    if not tasks:
        return True
    return any(task in _GRADLE_TEST_TASKS or task.endswith(("test", "Test")) for task in tasks)


def _command_start(words: Sequence[str]) -> Tuple[int, Dict[str, str]]:
    """Where the command word is, past keywords, assignments and launchers."""
    assignments: Dict[str, str] = {}
    index = 0
    while index < len(words):
        word = words[index]
        assignment = _ASSIGNMENT_RE.match(word)
        if word in _SHELL_KEYWORDS:
            index += 1
        elif assignment:
            assignments[assignment.group(1)] = assignment.group(2)
            index += 1
        elif word in _COMMAND_PREFIXES:
            with_value = _COMMAND_PREFIXES[word]
            index += 1
            while index < len(words) and words[index].startswith("-"):
                option = words[index]
                index += 2 if option in with_value else 1
            if word == "env":
                while index < len(words) and _ASSIGNMENT_RE.match(words[index]):
                    found = _ASSIGNMENT_RE.match(words[index])
                    assignments[found.group(1)] = found.group(2)
                    index += 1
            if word in _PREFIXES_WITH_ONE_ARGUMENT and index < len(words):
                index += 1
        else:
            break
    return index, assignments


def runs_tested_build(
    script: Any, env: Optional[Mapping[Any, Any]] = None, *, _depth: int = 0
) -> bool:
    """True when a `run:` script calls Maven or Gradle in a way that runs the tests.

    ``env`` is the step's environment (the step's, the job's and the
    workflow's `env:` merged): `MAVEN_ARGS` / `MAVEN_OPTS` there can switch
    the tests off too. A `bash -c '...'` string is read one level deep.
    """
    if not isinstance(script, str):
        return False
    base_env = dict(env or {})
    for words in _command_segments(script):
        index, assignments = _command_start(words)
        if index >= len(words):
            continue
        word = words[index]
        args = words[index + 1 :]
        base = word.rsplit("/", 1)[-1]
        if base in _SHELLS and _depth == 0 and "-c" in args:
            position = args.index("-c")
            if position + 1 < len(args) and runs_tested_build(
                args[position + 1], {**base_env, **assignments}, _depth=1
            ):
                return True
            continue
        tool = _launcher(word)
        if tool == "maven" and _maven_runs_tests(args, _env_words({**base_env, **assignments})):
            return True
        if tool == "gradle" and _gradle_runs_tests(args):
            return True
    return False


def _mapping(value: Any) -> Dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any, cap: int) -> List[Any]:
    return list(value[:cap]) if isinstance(value, list) else []


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float)) and not isinstance(value, bool)


def _axis_values(matrix: Any, axis: str) -> Tuple[Optional[List[Any]], Optional[str]]:
    """Every value of one matrix axis: the list, plus include, minus exclude."""
    if not isinstance(matrix, dict):
        return None, "matrix is not a literal mapping"
    base = matrix.get(axis)
    values: List[Any] = []
    if isinstance(base, list):
        # Only scalars: an aliased structure is never compared or printed.
        values.extend(value for value in base[:_MAX_AXIS_VALUES] if _is_scalar(value))
    elif base is not None:
        return None, f"matrix axis {axis} is not a literal list"
    include = matrix.get("include")
    for entry in _list(include, _MAX_AXIS_VALUES):
        if isinstance(entry, dict) and axis in entry and _is_scalar(entry[axis]):
            if entry.get("experimental") is True:
                continue  # An experimental entry names nothing.
            if entry[axis] not in values:
                values.append(entry[axis])
    for entry in _list(matrix.get("exclude"), _MAX_AXIS_VALUES):
        if isinstance(entry, dict) and set(entry) == {axis} and _is_scalar(entry[axis]):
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
    lines = [line.strip() for line in raw.splitlines()[-_MAX_AXIS_VALUES:] if line.strip()]
    if not lines:
        return [], "java-version is empty"
    text = lines[-1]  # setup-java puts the LAST listed version on JAVA_HOME.
    if "${{" not in text:
        return [text], None
    match = _EXPRESSION_RE.fullmatch(text)
    if not match:
        return [], f"java-version expression {_short(text)} cannot be resolved"
    scope, name = match.groups()
    if scope == "matrix":
        values, why = _axis_values(context.matrix, name)
        if values is None:
            return [], f"java-version {_short(text)}: {why}"
        literals: List[Any] = []
        for value in values:
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                literals.append(value)
        return literals, None
    if scope == "env":
        for layer in context.env_layers:
            if name in layer:
                value = layer[name]
                if not _is_scalar(value):
                    # Never walked or printed: an aliased list can be huge.
                    return [], f"java-version {_short(text)}: env value is not a literal"
                if isinstance(value, str) and "${{" in value:
                    return [], f"java-version {_short(text)}: env value is an expression"
                return [value], None
        return [], f"java-version {_short(text)}: no such env entry"
    return [], f"java-version {_short(text)} cannot be resolved"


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
        # Steps evaluated in all files: aliases can repeat one step many times.
        self.steps_left = _MAX_STEP_EVALUATIONS
        self.budget_spent = False
        self._tested_build: Dict[Tuple[str, Tuple[str, ...]], bool] = {}

    def spend_step(self, path: str, job_id: str) -> bool:
        """False once the work budget is spent; the first refusal is recorded."""
        if self.steps_left <= 0:
            if not self.budget_spent:
                self.budget_spent = True
                self.skip(
                    path,
                    job_id,
                    f"work budget of {_MAX_STEP_EVALUATIONS} steps spent; the rest is not read",
                )
            return False
        self.steps_left -= 1
        return True

    def runs_tested_build(self, script: Any, env: Mapping[Any, Any]) -> bool:
        """`runs_tested_build`, read once per distinct script and environment."""
        if not isinstance(script, str):
            return False
        words = tuple(
            f"{name}={env[name]}" for name in _MAVEN_ENV_ARGUMENTS if isinstance(env.get(name), str)
        )
        key = (script, words)
        if key not in self._tested_build:
            self._tested_build[key] = runs_tested_build(script, env)
        return self._tested_build[key]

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
) -> List[Tuple[Dict[Any, Any], Mapping[Any, Any], bool]]:
    """The job's steps with each local composite action's steps written in (one level).

    Each step comes with its environment and whether it may not have run: a
    step with its own `if:`, or a step of a local action called under `if:`.
    """
    expanded: List[Tuple[Dict[Any, Any], Mapping[Any, Any], bool]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        conditional = "if" in step
        local = _local_action_name(step.get("uses"))
        if local is None:
            expanded.append((step, _mapping(step.get("env")), conditional))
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
                expanded.append(
                    (
                        inner,
                        {**_mapping(step.get("env")), **_mapping(inner.get("env"))},
                        conditional or "if" in inner,
                    )
                )
    return expanded


# A build step that points JAVA_HOME somewhere itself: which JDK it runs on
# cannot be read from the YAML. Only an assignment counts: one at the start of
# a command (after `;`, `&&`, `|`, `(`, `then`, `do`, `else` or `env`, and
# after other assignments or a command wrapper such as `sudo -E` or
# `xvfb-run -a`), or a name `export` sets. `echo JAVA_HOME=...` and
# `grep JAVA_HOME= ...` only print or search it, and `TOOLCHAIN_JAVA_HOME=` is
# another variable.
_ASSIGNMENT = r"[A-Za-z_][A-Za-z0-9_]*=\S*\s+"
# A wrapper word and its options; an option may take one value (`sudo -u runner`).
_WRAPPER = r"(?:sudo|time|nice|nohup|xvfb-run|env)(?:\s+-[^\s=]*(?:\s+[^\s=-][^\s=]*)?)*\s+"
_SETS_JAVA_HOME_RE = re.compile(
    r"(?:^|[;&|(]|\b(?:then|do|else|env)\b)\s*"
    rf"(?:{_WRAPPER}|{_ASSIGNMENT})*JAVA_HOME="
    r"|\bexport\s+(?:[A-Za-z_][A-Za-z0-9_]*(?:=\S*)?\s+)*JAVA_HOME(?![A-Za-z0-9_])",
    re.MULTILINE,
)
# A step that hands JAVA_HOME to every later step: `echo "JAVA_HOME=..." >>
# $GITHUB_ENV` (any quoting of the file name). `TOOLCHAIN_JAVA_HOME=` is
# another variable.
_JAVA_HOME_TO_GITHUB_ENV_RE = re.compile(
    r"(?<![A-Za-z0-9_])JAVA_HOME=[^\n]*>>\s*[\"']?\$\{?GITHUB_ENV\b", re.MULTILINE
)


def _sets_java_home(script: Any, env: Mapping[Any, Any]) -> bool:
    """Whether a build step runs with a JAVA_HOME the YAML sets for it: in the
    step's, the job's or the workflow's `env:`, or in its own script."""
    if "JAVA_HOME" in env:
        return True
    return isinstance(script, str) and bool(_SETS_JAVA_HOME_RE.search(script))


def _writes_java_home_to_github_env(script: Any) -> bool:
    return isinstance(script, str) and bool(_JAVA_HOME_TO_GITHUB_ENV_RE.search(script))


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
        if collector.budget_spent:
            break
        job_id = str(job_id)
        context = _JobContext(
            path=path,
            job_id=job_id,
            matrix=_mapping(job.get("strategy")).get("matrix"),
            env_layers=(_mapping(job.get("env")), workflow_env),
        )
        # The JDKs a tested build step was launched on, and every JDK the job
        # set up; the second minus the first goes to `other`.
        launched: List[Any] = []
        setup_values: List[Any] = []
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
                launched.extend(values)
        else:
            raw_steps = job.get("steps")
            steps = _list(raw_steps, _MAX_STEPS)
            # The JDKs JAVA_HOME may point at when the next step starts. An
            # unconditional setup step replaces them (setup-java puts the JDK
            # it set up last on JAVA_HOME and PATH); one under `if:` may not
            # have run, so it adds to them.
            launcher: List[Any] = []
            for step, step_env, conditional in _job_steps(steps, actions, collector, path, job_id):
                if not collector.spend_step(path, job_id):
                    break
                uses = step.get("uses")
                if isinstance(uses, str) and uses.strip().lower().startswith(
                    _CODE_SCANNING_ACTIONS
                ):
                    scanning = True
                if _setup_uses(uses):
                    with_block = _mapping(step.get("with"))
                    values: List[Any] = []
                    if "java-version" in with_block:
                        step_context = _JobContext(
                            path, job_id, context.matrix, (step_env, *context.env_layers)
                        )
                        values, why = _resolve_value(with_block["java-version"], step_context)
                        if why:
                            collector.skip(path, job_id, why)
                    elif "java-version-file" in with_block:
                        collector.skip(path, job_id, "java-version-file is not read")
                    else:
                        collector.skip(path, job_id, "setup step names no java-version")
                    setup_values.extend(values)
                    if conditional:
                        launcher.extend(value for value in values if value not in launcher)
                    else:
                        # A JDK that cannot be named still takes JAVA_HOME:
                        # the launcher is then unknown, and names nothing.
                        launcher = list(values)
                script = step.get("run")
                step_scope_env = {**workflow_env, **context.env_layers[0], **step_env}
                if collector.runs_tested_build(script, step_scope_env):
                    if _sets_java_home(script, step_scope_env):
                        collector.skip(
                            path,
                            job_id,
                            "a build step sets JAVA_HOME itself; its JDK is not read",
                        )
                    else:
                        launched.extend(value for value in launcher if value not in launched)
                if _writes_java_home_to_github_env(script):
                    # Later steps run on whatever that JAVA_HOME names, which
                    # the YAML does not say: the launcher is unknown until the
                    # next unconditional setup step.
                    collector.skip(
                        path,
                        job_id,
                        "a step writes JAVA_HOME to $GITHUB_ENV; the JDK later steps run on "
                        "is not read",
                    )
                    launcher = []
        # A code-scanning job builds to analyse, not to test.
        tested = launched if not scanning else []
        for value in setup_values:
            major = java_major_from_ci_value(value)
            if major is None:
                collector.skip(path, job_id, f"java-version {_short(value)} is not a released JDK")
                continue
            target = (
                collector.tested
                if any(java_major_from_ci_value(other) == major for other in tested)
                else collector.other
            )
            collector._add(target, major, (path, job_id))


# The C parser when PyYAML was built with it: the same safe loader, faster.
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _load(
    path: str, text: Any, collector: _Collector, budget: List[int]
) -> Tuple[bool, Any]:
    if not isinstance(text, str):
        collector.skip(path, None, "could not be read")
        return False, None
    size = len(text.encode("utf-8", errors="replace"))
    if size > MAX_CI_FILE_BYTES:
        collector.skip(path, None, f"larger than {MAX_CI_FILE_BYTES} bytes")
        return False, None
    if size > budget[0]:
        collector.skip(path, None, f"past the {MAX_CI_TOTAL_BYTES}-byte total for all CI files")
        return False, None
    budget[0] -= size
    try:
        return True, yaml.load(text, Loader=_SAFE_LOADER)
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
        budget = [MAX_CI_TOTAL_BYTES]
        for path in ci_paths:
            loaded, document = _load(path, files[path], collector, budget)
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
            for name in _version_file_paths(files):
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


def _is_version_file(path: str) -> bool:
    """A `.java-version`, `.sdkmanrc` or `.tool-versions` outside `.github`."""
    return path.rsplit("/", 1)[-1] in VERSION_FILES and not path.startswith(".github/")


def _version_file_paths(files: Mapping[str, Any]) -> List[str]:
    """The version files in the order they are read.

    A project below the repository root has its own version files at its
    relative path (``java/.java-version``); those come before the root's, and
    within one directory the order is that of ``VERSION_FILES``.
    """
    paths = [str(path) for path in files if _is_version_file(str(path))]
    return sorted(
        paths,
        key=lambda path: (-path.count("/"), VERSION_FILES.index(path.rsplit("/", 1)[-1]), path),
    )


def ci_candidate_paths(listing: Iterable[Tuple[str, int]]) -> Tuple[List[str], List[str]]:
    """Which listed files to read: (paths, skipped reasons), within the bounds."""
    chosen: List[str] = []
    skipped: List[str] = []
    ci = sorted(
        (path, size) for path, size in listing if _WORKFLOW_RE.match(path) or _ACTION_RE.match(path)
    )
    total = 0
    for position, (path, size) in enumerate(ci):
        if position >= MAX_CI_FILES:
            skipped.append(f"{path}: more than {MAX_CI_FILES} CI files")
        elif size > MAX_CI_FILE_BYTES:
            skipped.append(f"{path}: larger than {MAX_CI_FILE_BYTES} bytes")
        elif total + size > MAX_CI_TOTAL_BYTES:
            skipped.append(f"{path}: past the {MAX_CI_TOTAL_BYTES}-byte total for all CI files")
        else:
            total += size
            chosen.append(path)
    for path, size in listing:
        if _is_version_file(path):
            if size > 4096:
                skipped.append(f"{path}: larger than 4096 bytes")
            else:
                chosen.append(path)
    return chosen, skipped
