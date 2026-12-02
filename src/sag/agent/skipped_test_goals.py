"""Which modules' tests a test command switched off, read from the run itself.

A test command can carry an option that a module's POM reads to skip that
module's tests (``-Dsome.project.skip=true`` behind ``<skipTests>``), or one of
Maven's own switches. Maven then prints ``Tests are skipped.`` under the
module's surefire or failsafe goal, the reactor summary still says the module
succeeded, and the run's test reports simply have nothing from it. A test
phase that closes on such a run has not run those tests, and nothing else in
the record says so.

Three steps, each from the run's own evidence:

1. When SAG makes the receipt of a Maven run, it reads the job's log with one
   bounded command (``goal_scan_command``) and records, per surefire/failsafe
   goal execution, whether Maven printed ``Tests are skipped.`` for it: the
   module (the artifactId of the goal header, and the module's directory from
   the ``from <path>/pom.xml`` line Maven 3.9 prints), the plugin, the goal and
   the execution id. ``No tests to run.`` is not a skip. The record has three
   states, kept apart everywhere downstream: goals skipped (listed), none
   skipped (the log was read to Maven's own end line), and not known (the log
   could not be read, ends before Maven's BUILD line, holds no goal lines
   because the build ran quietly or wrote its log elsewhere, or the build ran
   modules in parallel). Not known never reads as none.
2. For each skipped goal the cause is decided where it can be, from the skip
   settings that govern that goal execution: the plugin's configuration and
   the configuration of the execution with the recorded id, in the module's
   POM and its ancestors inside the project (the nearer POM wins, the
   execution's own setting wins over the plugin's, and nothing inside a
   ``<profile>`` counts, since whether a profile was active is not known), or
   the plugin's default when no POM sets the setting (``skipTests``,
   ``maven.test.skip``, ``maven.test.skip.exec``; ``skipITs`` for failsafe).
   A setting that reads ``${name}`` takes the command's ``-Dname`` when there
   is one, else the nearest POM's definition of ``name``, followed a fixed
   number of steps. A setting that comes out ``true`` without any option of
   the command means the project skips the goal by itself: cause not known,
   whatever the command says. Only a setting that comes out ``true`` through a
   ``-D`` option of the command names that option as the cause. When the POMs
   cannot be read, or nothing outside a profile explains the skip, one of
   Maven's own switches on the command line still names itself (it may act
   through a profile it activates). No property, profile or module is
   recognised by name.
3. ``switched_off_modules`` puts the run's test receipts beside the survey's
   test catalog: a module counts when its test goal was recorded as skipped in
   a test receipt, the catalog counts declared tests in it, and no test receipt
   has test rows or reports from it (a later run that ran them clears it,
   wherever it ran from). A run whose command switched every test off through
   one of Maven's own switches and that left no test result is a build, not a
   test command, and is not read. A module that cannot be matched to the
   catalog is listed as unmatched, never treated as covered or as switched off.
   In a run bound to a pinned task, an option that the pinned task's own
   Maven command carries is part of what the task asks for: the modules it
   switches off are listed apart (``by_pinned_task``), as a data note, and are
   not a shortfall of the run.

The sentences the model, the gate, the verdict and the report read are made
here too, from the same decision, so they cannot describe it differently.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

STATE_SKIPPED = "skipped"
STATE_NONE = "none"
STATE_UNKNOWN = "unknown"

#: Why a record is "not known", in a closed vocabulary.
UNKNOWN_REASONS = frozenset(
    {
        "log_unreadable",
        "log_cut",
        "parallel_build",
        "scan_too_large",
        "no_log",
        "quiet_log",
        "log_redirected",
    }
)
#: Why a decision could not read a receipt's record.
DECISION_UNKNOWN_REASONS = UNKNOWN_REASONS | {"not_recorded", "not_maven", "goals_cut"}
CAUSE_REASONS = frozenset(
    {
        "no_option_of_the_command",
        "project_setting",
        "pom_unreadable",
        "module_location_unknown",
        "pom_reads_exhausted",
    }
)
UNMATCHED_REASONS = frozenset(
    {
        "module_location_unknown",
        "catalog_name_shared",
        "catalog_unavailable",
        "catalog_root_uncounted",
    }
)
TEST_ACTIONS = frozenset({"test", "verify"})

#: Maven's own switches, per plugin, by user property.
MAVEN_TEST_SWITCHES: Dict[str, Tuple[str, ...]] = {
    "surefire": ("skipTests", "maven.test.skip", "maven.test.skip.exec"),
    "failsafe": ("skipTests", "maven.test.skip", "maven.test.skip.exec", "skipITs"),
}
#: Maven's switches that turn off every test goal, surefire's and failsafe's.
_ALL_TEST_SWITCHES = ("skipTests", "maven.test.skip", "maven.test.skip.exec")
#: The plugins' own skip parameters, with the user property each reads by default.
_SKIP_SETTINGS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "surefire": (
        ("skip", "maven.test.skip"),
        ("skipTests", "skipTests"),
        ("skipExec", "maven.test.skip.exec"),
    ),
    "failsafe": (
        ("skip", "maven.test.skip"),
        ("skipTests", "skipTests"),
        ("skipITs", "skipITs"),
        ("skipExec", "maven.test.skip.exec"),
    ),
}
_PLUGIN_ARTIFACTS = {
    "surefire": "maven-surefire-plugin",
    "failsafe": "maven-failsafe-plugin",
}
_TEST_GOALS = {"surefire": {"test"}, "failsafe": {"integration-test", "verify"}}

#: How many property definitions are followed from a skip setting.
PROPERTY_STEPS = 3
#: How many container commands one receipt may spend reading POMs, how many
#: POMs one command reads, and how far up a module's ancestors are followed.
MAX_POM_COMMANDS = 40
POM_BATCH = 25
MAX_ANCESTORS = 8
POM_MAX_BYTES = 1024 * 1024
#: The scan's output bound; a larger answer is not known, not cut.
SCAN_MAX_BYTES = 4 * 1024 * 1024
SCAN_TIMEOUT_SECONDS = 120
#: Bounds of what a record and a decision carry.
MAX_GOALS = 200
MAX_REACTOR_MODULES = 1000
MAX_LISTED = 50
#: How many modules a sentence names before it says how many more.
SENTENCE_MODULES = 5

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_GOAL = re.compile(
    r"^\[INFO\]\s+---\s+(\S+?):([^:\s]+):([^\s:]+)\s+\(([^)]*)\)\s+@\s+(\S+)\s+---"
)
_PROJECT = re.compile(r"^\[INFO\]\s+-+<\s+([^\s:<>]+):([^\s:<>]+)\s+>-+\s*$")
_FROM = re.compile(r"^\[INFO\]\s+from\s+(\S+)\s*$")
_SKIP = re.compile(r"^\[INFO\]\s+Tests are skipped\.\s*$")
_END = re.compile(r"^\[INFO\]\s+BUILD (?:SUCCESS|FAILURE)\s*$")
_PARALLEL = "MultiThreadedBuilder"
# What the in-container scan keeps: goal and project headers, the module's
# POM line, the skip line, Maven's end line and the parallel builder's banner.
# A loose match on purpose (colours may sit inside `[INFO]`); the parser
# decides what each line is.
SCAN_PATTERN = (
    r"--- .* @ |-< .*:.* >-|   from |Tests are skipped\.|BUILD (SUCCESS|FAILURE)|"
    + _PARALLEL
)
# Markers of a text that is not the whole log: the orchestrator's in-band
# truncation and the job-log reader's head-and-tail read.
_CUT_MARKERS = ("[TRUNCATED:", "SAG_JOB_LOG_MIDDLE_NOT_READ", "[SAG: this log is ")
_WHOLE_REFERENCE = re.compile(r"^\$\{([^}]+)\}$")
_POM_MARK = re.compile(r"\n@@SAG-POM (\d+)@@\n")
_SIGPIPE_EXIT = 141


# --- 1. the run's own output -------------------------------------------------


def goal_scan_command(log_path: str) -> str:
    """One bounded pass over the job log that keeps only the lines read here.

    ``grep`` finding no line exits 1, which is an answer, and so is ``grep``
    ending on a closed pipe (141) once ``head`` has the bound: the output then
    has one byte more than the bound and reads as too large. Any other failure
    is not an answer.
    """

    quoted = shlex.quote(log_path)
    return (
        "set -o pipefail; { LC_ALL=C grep -a -E -e "
        f"{shlex.quote(SCAN_PATTERN)} -- {quoted}; rc=$?; "
        f'[ "$rc" -le 1 ] || [ "$rc" -eq {_SIGPIPE_EXIT} ] || exit "$rc"; }} | head -c '
        f"{SCAN_MAX_BYTES + 1}"
    )


def _plugin(name: str) -> Optional[str]:
    tail = name.rsplit(":", 1)[-1]
    for plugin, artifact in _PLUGIN_ARTIFACTS.items():
        if tail in (plugin, artifact):
            return plugin
    return None


def scan_test_goals(text: str) -> Dict[str, Any]:
    """Read the scan's lines (or a whole log) into test goal executions.

    Returns ``complete`` (Maven's BUILD line was seen), ``parallel``, the
    number of surefire/failsafe goal executions, the ones followed by
    ``Tests are skipped.`` before the next goal header, and each module's
    POM path as Maven printed it (None when two modules share an artifactId).
    """

    modules: Dict[str, Optional[str]] = {}
    skipped: List[Dict[str, Any]] = []
    executions = 0
    complete = parallel = False
    artifact: Optional[str] = None
    current: Optional[Dict[str, Any]] = None
    for raw in str(text or "").split("\n"):
        line = _ANSI.sub("", raw).rstrip("\r")
        if _PARALLEL in line:
            parallel = True
        project = _PROJECT.match(line)
        if project:
            artifact, current = project.group(2), None
            continue
        origin = _FROM.match(line)
        if origin and artifact is not None:
            path = origin.group(1)
            if artifact in modules and modules[artifact] not in (None, path):
                modules[artifact] = None
            elif artifact not in modules:
                modules[artifact] = path
            continue
        goal = _GOAL.match(line)
        if goal:
            plugin = _plugin(goal.group(1))
            name = goal.group(3)
            current = None
            if plugin is not None and name in _TEST_GOALS[plugin]:
                executions += 1
                current = {
                    "artifact": goal.group(5),
                    "plugin": plugin,
                    "goal": name,
                    "execution": goal.group(4),
                    "skipped": False,
                }
            continue
        if _SKIP.match(line):
            if current is not None and not current["skipped"]:
                current["skipped"] = True
                skipped.append({key: value for key, value in current.items() if key != "skipped"})
            continue
        if _END.match(line):
            complete = True
    return {
        "complete": complete,
        "parallel": parallel,
        "executions": executions,
        "skipped": skipped,
        "modules": modules,
    }


def _tokens(argv: str) -> Optional[List[str]]:
    try:
        return shlex.split(str(argv or ""))
    except ValueError:
        return None


def _option_value(tokens: Sequence[str], short: str, long: str) -> Optional[str]:
    """The value of ``-x value`` / ``--long value`` / ``--long=value``, else None."""

    for index, token in enumerate(tokens):
        if token in {short, long} and index + 1 < len(tokens):
            return tokens[index + 1]
        if token.startswith(long + "="):
            return token.split("=", 1)[1]
    return None


def _parallel_argv(tokens: Sequence[str]) -> bool:
    if any(
        token in {"-T", "--threads"} or token.startswith(("-T", "--threads="))
        for token in tokens
    ):
        return True
    # A builder other than Maven's sequential one (`-b smart`, Maven 4's
    # `-b concurrent`) builds modules side by side without the banner.
    builder = _option_value(tokens, "-b", "--builder")
    return builder is not None and builder.strip().lower() != "singlethreaded"


def _log_elsewhere_reason(tokens: Sequence[str]) -> Optional[str]:
    """Why the job's log holds no goal lines although the run printed them."""

    if any(token in {"-q", "--quiet"} for token in tokens):
        return "quiet_log"
    if any(
        token in {"-l", "--log-file"} or token.startswith("--log-file=") for token in tokens
    ):
        return "log_redirected"
    return None


def _reactor_root(argv: str, working_directory: str) -> str:
    """Where Maven's ``from`` paths start: the cwd, or the directory ``-f`` names.

    Read with SAG's one Maven argument parser, which knows that ``-ff``,
    ``-fn`` and ``-fae`` are flags and only ``-f``/``--file`` names a POM.
    """

    from sag.metrics.build_scope import parse_ci_command

    root = posixpath.normpath(working_directory)
    try:
        value = parse_ci_command(str(argv or "")).build_file
    except Exception:
        value = None
    if not value:
        return root
    target = posixpath.normpath(posixpath.join(root, str(value)))
    return posixpath.dirname(target) if target.endswith(".xml") else target


def _relative(path: str, parent: str) -> Optional[str]:
    path, parent = posixpath.normpath(path), posixpath.normpath(parent)
    if not path.startswith("/") or not parent.startswith("/"):
        return None
    relative = posixpath.relpath(path, parent)
    if relative == ".." or relative.startswith("../"):
        return None
    return relative


def _run(execute: Callable[..., Any], command: str, *, timeout: int) -> Optional[Mapping[str, Any]]:
    try:
        try:
            result = execute(command, workdir=None, timeout=timeout, truncate_output=False)
        except TypeError:
            result = execute(command)
    except Exception:
        return None
    return result if isinstance(result, Mapping) else None


def _succeeded(result: Optional[Mapping[str, Any]]) -> bool:
    return bool(
        isinstance(result, Mapping)
        and result.get("exit_code") == 0
        and result.get("success") is not False
    )


def _switch_cause(plugin: str, properties: Optional[Mapping[str, str]]) -> Optional[Dict[str, Any]]:
    """One of Maven's own switches on the command line, as a cause, else None."""

    for name in MAVEN_TEST_SWITCHES.get(plugin, ()) if properties is not None else ():
        if name in properties and _true(properties[name]):
            return {"cause": "option", "option": f"-D{name}={properties[name]}", "property": name}
    return None


def _command_properties(argv: str) -> Optional[Dict[str, str]]:
    from sag.tools.internal.maven_profile_activation import maven_command_properties

    tokens = _tokens(argv)
    return maven_command_properties(tokens) if tokens is not None else None


def read_test_goal_skips(
    execute: Callable[..., Any],
    *,
    tool: str,
    argv: str,
    working_directory: str,
    domain_id: Optional[str] = None,
    log_path: Optional[str] = None,
    output: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """The receipt's record of skipped test goals; None for a runner other than Maven.

    ``log_path`` is the job's log in the container (read with one bounded
    command); without one, ``output`` is the text the dispatch returned in
    band, read only when nothing marks it as cut.
    """

    if str(tool or "").strip().lower() != "maven":
        return None
    tokens = _tokens(argv)
    if tokens is not None and _parallel_argv(tokens):
        return {"state": STATE_UNKNOWN, "reason": "parallel_build"}
    elsewhere = _log_elsewhere_reason(tokens) if tokens is not None else None
    if elsewhere is not None:
        return {"state": STATE_UNKNOWN, "reason": elsewhere}
    if log_path:
        result = _run(execute, goal_scan_command(log_path), timeout=SCAN_TIMEOUT_SECONDS)
        if not _succeeded(result):
            return {"state": STATE_UNKNOWN, "reason": "log_unreadable"}
        text = str(result.get("output") or "")
        if len(text.encode("utf-8", "replace")) > SCAN_MAX_BYTES:
            return {"state": STATE_UNKNOWN, "reason": "scan_too_large"}
    elif isinstance(output, str) and output:
        if any(marker in output for marker in _CUT_MARKERS):
            return {"state": STATE_UNKNOWN, "reason": "log_cut"}
        text = output
    else:
        return {"state": STATE_UNKNOWN, "reason": "no_log"}
    scan = scan_test_goals(text)
    if scan["parallel"]:
        return {"state": STATE_UNKNOWN, "reason": "parallel_build"}
    if not scan["complete"]:
        return {"state": STATE_UNKNOWN, "reason": "log_cut"}
    if not scan["skipped"]:
        return {"state": STATE_NONE, "test_goal_executions": scan["executions"]}

    root = _reactor_root(argv, working_directory)
    domain = posixpath.normpath(domain_id or working_directory)
    directories: Dict[str, Optional[str]] = {
        artifact: (
            posixpath.dirname(posixpath.normpath(posixpath.join(root, path))) if path else None
        )
        for artifact, path in scan["modules"].items()
    }
    properties = _command_properties(argv)
    poms = _PomReader(execute, domain)
    module_poms = sorted(
        {
            posixpath.join(directories[entry["artifact"]], "pom.xml")
            for entry in scan["skipped"]
            if directories.get(entry["artifact"])
        }
    )
    chains = poms.chains(module_poms)
    goals: List[Dict[str, Any]] = []
    for entry in scan["skipped"]:
        directory = directories.get(entry["artifact"])
        coordinate = _relative(directory, domain) if directory else None
        goal = {
            "module": entry["artifact"],
            **({"module_coordinate": coordinate} if coordinate else {}),
            "plugin": entry["plugin"],
            "goal": entry["goal"],
            "execution": entry["execution"],
        }
        # Without the module's POMs, Maven's own switch on the command line
        # still names itself; a project property cannot be tied to anything.
        fallback = _switch_cause(entry["plugin"], properties)
        if directory is None:
            cause = fallback or {"cause": "unknown", "cause_reason": "module_location_unknown"}
        else:
            chain = chains.get(posixpath.join(directory, "pom.xml"))
            if chain is None:
                cause = fallback or {"cause": "unknown", "cause_reason": "pom_reads_exhausted"}
            else:
                cause = skip_cause(
                    plugin=entry["plugin"],
                    execution=entry["execution"],
                    argv=argv,
                    poms=chain,
                )
        goals.append({**goal, **cause})
    reactor = sorted(
        {
            coordinate
            for directory in directories.values()
            if directory and (coordinate := _relative(directory, domain))
        }
    )
    record: Dict[str, Any] = {
        "state": STATE_SKIPPED,
        "test_goal_executions": scan["executions"],
        "goals": goals[:MAX_GOALS],
        "reactor_modules": reactor[:MAX_REACTOR_MODULES],
    }
    if len(goals) > MAX_GOALS:
        record["goals_total"] = len(goals)
    return record


# --- 2. the cause --------------------------------------------------------------


def _true(value: Any) -> bool:
    return str(value).strip().lower() == "true"


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _child(element: Optional[ET.Element], name: str) -> Optional[ET.Element]:
    if element is None:
        return None
    return next((child for child in element if _local(child) == name), None)


def _children(element: Optional[ET.Element], name: str) -> List[ET.Element]:
    return [child for child in element if _local(child) == name] if element is not None else []


def _parse(text: str) -> Optional[ET.Element]:
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


def _plugin_elements(root: ET.Element, plugin: str) -> List[ET.Element]:
    """The plugin's declarations in the POM's own build, never in a profile.

    ``<pluginManagement>`` first, then ``<plugins>``, which Maven lets win.
    """

    build = _child(root, "build")
    found: List[ET.Element] = []
    for plugins in (_child(_child(build, "pluginManagement"), "plugins"), _child(build, "plugins")):
        for element in _children(plugins, "plugin"):
            artifact = (_child(element, "artifactId").text or "").strip() if _child(
                element, "artifactId"
            ) is not None else ""
            if artifact == _PLUGIN_ARTIFACTS[plugin]:
                found.append(element)
    return found


def _effective_settings(
    roots: Sequence[ET.Element], plugin: str, execution: Optional[str]
) -> Dict[str, str]:
    """The skip settings that govern one goal execution: setting -> its text.

    ``roots`` is the module's POM first, then its ancestors. A nearer POM's
    setting wins over an ancestor's, and the execution's own configuration
    wins over the plugin's.
    """

    names = {setting for setting, _ in _SKIP_SETTINGS[plugin]}
    plugin_level: List[ET.Element] = []
    execution_level: List[ET.Element] = []
    for root in reversed(list(roots)):
        for element in _plugin_elements(root, plugin):
            configuration = _child(element, "configuration")
            if configuration is not None:
                plugin_level.append(configuration)
            for item in _children(_child(element, "executions"), "execution"):
                identity = _child(item, "id")
                name = (identity.text or "").strip() if identity is not None else "default"
                configuration = _child(item, "configuration")
                if execution is not None and name == execution and configuration is not None:
                    execution_level.append(configuration)
    settings: Dict[str, str] = {}
    for configuration in (*plugin_level, *execution_level):
        for setting in configuration:
            if _local(setting) in names:
                settings[_local(setting)] = setting.text or ""
    return settings


def _pom_properties(roots: Sequence[ET.Element]) -> Dict[str, str]:
    """name -> its definition, the nearest POM's, outside any profile."""

    definitions: Dict[str, str] = {}
    for root in roots:
        block = _child(root, "properties")
        for definition in list(block) if block is not None else ():
            name = _local(definition)
            if name:
                definitions.setdefault(name, definition.text or "")
    return definitions


def _resolve(
    text: str,
    command: Mapping[str, str],
    pom: Mapping[str, str],
    steps: int = 0,
) -> Tuple[Optional[str], Optional[str]]:
    """(the value, the command's property it came from or None)."""

    value = str(text or "").strip()
    reference = _WHOLE_REFERENCE.match(value)
    if reference is None:
        return value, None
    name = reference.group(1).strip()
    if name in command:
        return command[name], name
    if name in pom and steps < PROPERTY_STEPS:
        return _resolve(pom[name], command, pom, steps + 1)
    return None, None


def skip_cause(
    *,
    plugin: str,
    argv: str,
    poms: Sequence[str],
    execution: Optional[str] = None,
) -> Dict[str, Any]:
    """Whether an option of the command switched off this goal execution, and which.

    ``poms`` is the module's POM followed by its ancestors inside the project;
    ``execution`` the execution id Maven printed (None reads the plugin's own
    configuration only).
    """

    properties = _command_properties(argv)
    if properties is None:
        return {"cause": "unknown", "cause_reason": "no_option_of_the_command"}
    roots = [root for root in (_parse(text) for text in poms) if root is not None]
    if not roots:
        return _switch_cause(plugin, properties) or {
            "cause": "unknown",
            "cause_reason": "pom_unreadable",
        }
    configured = _effective_settings(roots, plugin, execution)
    pom = _pom_properties(roots)
    by_option: Optional[Dict[str, Any]] = None
    for setting, default in _SKIP_SETTINGS[plugin]:
        text = configured.get(setting, "${" + default + "}")
        value, source = _resolve(text, properties, pom)
        if value is None or not _true(value):
            continue
        if source is None:
            # The project skips this goal by itself: no option is needed.
            return {"cause": "unknown", "cause_reason": "project_setting"}
        if by_option is None:
            by_option = {
                "cause": "option",
                "option": f"-D{source}={properties[source]}",
                "property": source,
                **({"setting": setting} if setting in configured else {}),
            }
    if by_option is not None:
        return by_option
    # Nothing outside a profile explains the skip. Maven's own switch on the
    # command line still does (it may act through a profile it activates);
    # a project property cannot be tied to anything here.
    return _switch_cause(plugin, properties) or {
        "cause": "unknown",
        "cause_reason": "no_option_of_the_command",
    }


def pom_batch_command(paths: Sequence[str]) -> str:
    """One container command that prints several POMs, each behind its index."""

    quoted = " ".join(shlex.quote(path) for path in paths)
    return (
        f"i=0; for p in {quoted}; do if [ -f \"$p\" ] && [ -r \"$p\" ]; then "
        "printf '\\n@@SAG-POM %s@@\\n' \"$i\"; "
        f"head -c {POM_MAX_BYTES} -- \"$p\"; fi; i=$((i+1)); done"
    )


def _batch_texts(output: str, count: int) -> Dict[int, str]:
    parts = _POM_MARK.split("\n" + str(output or ""))
    texts: Dict[int, str] = {}
    for index in range(1, len(parts) - 1, 2):
        try:
            number = int(parts[index])
        except ValueError:
            continue
        if 0 <= number < count:
            texts[number] = parts[index + 1]
    return texts


class _PomReader:
    """Modules' POMs and their ancestors inside the project, each read once.

    POMs are read in batches, a whole wave of modules (or of their parents)
    per command, so a large reactor costs a few commands, not one per POM.
    """

    def __init__(self, execute: Callable[..., Any], domain: str) -> None:
        self.execute = execute
        self.domain = posixpath.normpath(domain)
        self.cache: Dict[str, Optional[str]] = {}
        self.commands = 0

    def _inside(self, path: str) -> bool:
        return path == self.domain or path.startswith(self.domain.rstrip("/") + "/")

    def read_many(self, paths: Iterable[str]) -> None:
        wanted = [
            path for path in dict.fromkeys(paths) if path not in self.cache and self._inside(path)
        ]
        for start in range(0, len(wanted), POM_BATCH):
            batch = wanted[start : start + POM_BATCH]
            if self.commands >= MAX_POM_COMMANDS:
                raise _Exhausted()
            self.commands += 1
            result = _run(self.execute, pom_batch_command(batch), timeout=60)
            texts = (
                _batch_texts(str(result.get("output") or ""), len(batch))
                if _succeeded(result)
                else {}
            )
            for index, path in enumerate(batch):
                self.cache[path] = texts.get(index) or None

    def chains(self, paths: Sequence[str]) -> Dict[str, Optional[List[str]]]:
        """Each module POM's texts, module first; None when the read budget ran out."""

        chains: Dict[str, List[str]] = {path: [] for path in paths}
        current = {path: posixpath.normpath(path) for path in paths}
        open_paths = [path for path in paths if self._inside(current[path])]
        try:
            for _ in range(MAX_ANCESTORS):
                if not open_paths:
                    break
                self.read_many(current[path] for path in open_paths)
                parents: Dict[str, Tuple[str, str]] = {}
                for path in open_paths:
                    text = self.cache.get(current[path])
                    root = _parse(text) if text else None
                    if root is None:
                        continue
                    chains[path].append(text)
                    parent = _child(root, "parent")
                    if parent is None:
                        continue
                    fields = {_local(child): (child.text or "").strip() for child in parent}
                    relative = fields.get("relativePath")
                    if relative is None:
                        relative = "../pom.xml"
                    if not relative:
                        continue
                    target = posixpath.normpath(
                        posixpath.join(posixpath.dirname(current[path]), relative)
                    )
                    if not target.endswith(".xml"):
                        target = posixpath.join(target, "pom.xml")
                    if self._inside(target):
                        parents[path] = (target, fields.get("artifactId") or "")
                self.read_many(target for target, _ in parents.values())
                open_paths = []
                for path, (target, artifact) in parents.items():
                    text = self.cache.get(target)
                    root = _parse(text) if text else None
                    own = _child(root, "artifactId")
                    if own is None or not artifact or (own.text or "").strip() != artifact:
                        continue
                    current[path] = target
                    open_paths.append(path)
        except _Exhausted:
            return {
                path: (chains[path] if path not in open_paths and chains[path] else None)
                for path in paths
            }
        return dict(chains)


class _Exhausted(Exception):
    pass


# --- the record's shape ------------------------------------------------------


def _text(value: Any, field: str, *, maximum: int = 512) -> str:
    if type(value) is not str or not value.strip() or len(value) > maximum:
        raise ValueError(f"test_goal_skips {field} is invalid")
    return value


def _count(value: Any, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"test_goal_skips {field} must be a non-negative integer")
    return value


def validate_test_goal_skips(value: Any) -> None:
    """Refuse a record the receipt cannot carry (``ValueError``)."""

    if not isinstance(value, Mapping):
        raise ValueError("test_goal_skips must be an object")
    state = value.get("state")
    if state == STATE_UNKNOWN:
        if set(value) != {"state", "reason"} or value.get("reason") not in UNKNOWN_REASONS:
            raise ValueError("an unknown test_goal_skips record names one known reason")
        return
    if state == STATE_NONE:
        if set(value) != {"state", "test_goal_executions"}:
            raise ValueError("a none test_goal_skips record carries only its count")
        _count(value.get("test_goal_executions"), "test_goal_executions")
        return
    if state != STATE_SKIPPED:
        raise ValueError("test_goal_skips state is invalid")
    if set(value) - {"state", "test_goal_executions", "goals", "reactor_modules", "goals_total"}:
        raise ValueError("test_goal_skips has unknown fields")
    executions = _count(value.get("test_goal_executions"), "test_goal_executions")
    goals = value.get("goals")
    if not isinstance(goals, list) or not goals or len(goals) > MAX_GOALS:
        raise ValueError("a skipped test_goal_skips record lists its goals")
    if len(goals) > executions:
        raise ValueError("more goals skipped than goal executions seen")
    if "goals_total" in value and _count(value["goals_total"], "goals_total") <= len(goals):
        raise ValueError("goals_total states a cut list")
    reactor = value.get("reactor_modules")
    if not isinstance(reactor, list) or len(reactor) > MAX_REACTOR_MODULES:
        raise ValueError("test_goal_skips reactor_modules is invalid")
    for coordinate in reactor:
        _text(coordinate, "reactor_modules")
    allowed = {
        "module", "module_coordinate", "plugin", "goal", "execution",
        "cause", "option", "property", "setting", "cause_reason",
    }
    for goal in goals:
        if not isinstance(goal, Mapping) or set(goal) - allowed:
            raise ValueError("a test_goal_skips goal has unknown fields")
        for field in ("module", "goal", "execution"):
            _text(goal.get(field), field)
        if "module_coordinate" in goal:
            _text(goal["module_coordinate"], "module_coordinate")
        if goal.get("plugin") not in _PLUGIN_ARTIFACTS:
            raise ValueError("a test_goal_skips goal names an unknown plugin")
        if goal.get("cause") == "option":
            _text(goal.get("option"), "option")
            _text(goal.get("property"), "property")
            if "setting" in goal:
                _text(goal["setting"], "setting")
            if "cause_reason" in goal:
                raise ValueError("a known cause has no cause_reason")
        elif goal.get("cause") == "unknown":
            if goal.get("cause_reason") not in CAUSE_REASONS:
                raise ValueError("an unknown cause names one known reason")
            if {"option", "property", "setting"} & set(goal):
                raise ValueError("an unknown cause names no option")
        else:
            raise ValueError("a test_goal_skips goal states its cause")


# --- 3. which modules --------------------------------------------------------

_JVM_RUNNERS = {"maven", "gradle"}


def _absolute(domain: str, coordinate: str) -> str:
    return posixpath.normpath(posixpath.join(domain, coordinate))


def _report_directories(receipt: Mapping[str, Any]) -> set:
    found = set()
    delta = receipt.get("report_delta") or {}
    for bucket in ("new", "changed", "cached"):
        for entry in delta.get(bucket) or ():
            path = str((entry or {}).get("path") or "")
            for marker in ("/target/surefire-reports/", "/target/failsafe-reports/"):
                prefix, separator, _ = path.partition(marker)
                if separator and prefix.startswith("/"):
                    found.add(posixpath.normpath(prefix))
    return found


def _row_coordinates(receipt: Mapping[str, Any]) -> set:
    envelope = receipt.get("testcase_execution_rows") or {}
    return {
        str(row.get("module_coordinate")).strip()
        for row in envelope.get("rows") or ()
        if isinstance(row, Mapping) and str(row.get("module_coordinate") or "").strip()
    }


def _left_test_results(receipt: Mapping[str, Any]) -> bool:
    envelope = receipt.get("testcase_execution_rows") or {}
    if any(isinstance(row, Mapping) for row in envelope.get("rows") or ()):
        return True
    delta = receipt.get("report_delta") or {}
    return any(delta.get(bucket) for bucket in ("new", "changed", "cached"))


def _build_only(receipt: Mapping[str, Any]) -> bool:
    """A Maven run whose command switched every test goal off and that left no result.

    ``mvn clean verify -DskipTests`` in the build phase is a build: it ran no
    test at all, on purpose, and is not the test command of the run.
    """

    if str(receipt.get("tool") or "").strip().lower() != "maven":
        return False
    properties = _command_properties(str(receipt.get("argv") or ""))
    if not properties or not any(
        name in properties and _true(properties[name]) for name in _ALL_TEST_SWITCHES
    ):
        return False
    return not _left_test_results(receipt)


def _receipt_domain(receipt: Mapping[str, Any]) -> str:
    return posixpath.normpath(
        str(receipt.get("domain_id") or receipt.get("working_directory") or "/")
    )


def pinned_task_options(task: Any) -> frozenset:
    """The ``-D`` options the pinned task's own Maven commands carry.

    In the form a skip cause names its option (``-Dname=value``), so the two
    compare as text. Empty when there is no pinned task or none of its steps
    is a Maven command that can be read.
    """

    options: set = set()
    for step in getattr(task, "steps", None) or ():
        if getattr(step, "runner", None) != "maven":
            continue
        properties = _command_properties(shlex.join(getattr(step, "argv", ()) or ()))
        for name, value in (properties or {}).items():
            options.add(f"-D{name}={value}")
    return frozenset(options)


def switched_off_modules(
    receipts: Iterable[Mapping[str, Any]],
    catalog_by_module: Optional[Mapping[str, Any]],
    *,
    root_declared: Optional[int] = None,
    project_root: Optional[str] = None,
    pinned_options: Iterable[str] = (),
) -> Optional[Dict[str, Any]]:
    """Which modules that declare tests had their tests switched off, and by what.

    ``receipts`` are this run's test receipts in the order they ran.
    ``catalog_by_module`` is the survey's catalog (declared tests by module
    directory name); ``root_declared`` the tests it counts in the project's
    root module, which it does not name (None when not known). Modules are
    compared by their absolute directories, so a later run from a module's
    own directory clears it. ``pinned_options`` are the options of the run's
    pinned task (``pinned_task_options``): a module switched off only by them
    is listed under ``by_pinned_task``, not ``by_option``. None when none of
    the receipts is a JVM runner's test run (there is nothing to say).
    """

    considered = [
        receipt
        for receipt in receipts or ()
        if isinstance(receipt, Mapping)
        and str(receipt.get("tool") or "").strip().lower() in _JVM_RUNNERS
        and not _build_only(receipt)
    ]
    if not considered:
        return None
    root = posixpath.normpath(project_root) if project_root else _receipt_domain(considered[0])
    catalog = (
        {str(name): count for name, count in catalog_by_module.items()}
        if isinstance(catalog_by_module, Mapping)
        else None
    )
    pinned = frozenset(pinned_options or ())
    unknown: List[Dict[str, str]] = []
    covered: set = set()
    skipped: List[Tuple[str, Mapping[str, Any]]] = []
    reactor: set = set()
    for receipt in considered:
        domain = _receipt_domain(receipt)
        covered |= {_absolute(domain, coordinate) for coordinate in _row_coordinates(receipt)}
        covered |= _report_directories(receipt)
        receipt_id = str(receipt.get("receipt_id") or "")
        tool = str(receipt.get("tool") or "").strip().lower()
        record = receipt.get("test_goal_skips")
        if tool != "maven":
            unknown.append({"receipt_id": receipt_id, "reason": "not_maven"})
            continue
        if not isinstance(record, Mapping):
            unknown.append({"receipt_id": receipt_id, "reason": "not_recorded"})
            continue
        try:
            validate_test_goal_skips(record)
        except ValueError:
            unknown.append({"receipt_id": receipt_id, "reason": "not_recorded"})
            continue
        if record["state"] == STATE_UNKNOWN:
            unknown.append({"receipt_id": receipt_id, "reason": record["reason"]})
            continue
        if record["state"] == STATE_SKIPPED:
            if "goals_total" in record:
                # Goals past the record's bound were not kept: what they
                # were switched off by is not known.
                unknown.append({"receipt_id": receipt_id, "reason": "goals_cut"})
            reactor.update(
                _absolute(domain, coordinate) for coordinate in record.get("reactor_modules") or ()
            )
            for goal in record["goals"]:
                skipped.append((domain, goal))

    names_used: Dict[str, set] = {}
    for directory in reactor:
        names_used.setdefault(posixpath.basename(directory), set()).add(directory)

    def shown(directory: str) -> str:
        return _relative(directory, root) or directory

    modules: Dict[str, Dict[str, Any]] = {}
    unmatched: Dict[str, str] = {}
    for domain, goal in skipped:
        coordinate = goal.get("module_coordinate")
        if not coordinate:
            unmatched.setdefault(str(goal["module"]), "module_location_unknown")
            continue
        directory = _absolute(domain, coordinate)
        if directory in covered:
            continue
        if catalog is None:
            unmatched.setdefault(shown(directory), "catalog_unavailable")
            continue
        if directory == root:
            # The catalog names no module for the root's own tests; it counts
            # them as the tests it does not place in a named module.
            if root_declared is None:
                unmatched.setdefault(".", "catalog_root_uncounted")
                continue
            declared: Any = root_declared
        else:
            name = posixpath.basename(directory)
            if len(names_used.get(name, {directory}) | {directory}) > 1:
                if name in catalog:
                    unmatched.setdefault(shown(directory), "catalog_name_shared")
                continue
            declared = catalog.get(name)
        if type(declared) is not int or declared <= 0:
            continue
        entry = modules.setdefault(
            directory,
            {"module": shown(directory), "declared": declared, "options": set(),
             "pinned": set(), "plugins": set(), "domains": []},
        )
        if goal.get("cause") == "option" and str(goal["option"]) in pinned:
            entry["pinned"].add(str(goal["option"]))
        elif goal.get("cause") == "option":
            entry["options"].add(str(goal["option"]))
            entry["plugins"].add(str(goal["plugin"]))
            entry["domains"].append(domain)

    def ordered(items):
        return sorted(items, key=lambda item: (-item["declared"], item["module"]))

    switched = [entry for entry in modules.values() if entry["options"]]
    by_option = ordered(
        {"module": entry["module"], "declared": entry["declared"]} for entry in switched
    )
    by_task = [entry for entry in modules.values() if entry["pinned"] and not entry["options"]]
    by_pinned_task = ordered(
        {"module": entry["module"], "declared": entry["declared"]} for entry in by_task
    )
    pinned_used = sorted({option for entry in by_task for option in entry["pinned"]})
    cause_unknown = ordered(
        {"module": entry["module"], "declared": entry["declared"]}
        for entry in modules.values()
        if not entry["options"] and not entry["pinned"]
    )
    listed_unmatched = [
        {"module": module, "reason": reason} for module, reason in sorted(unmatched.items())
    ]
    options = sorted({option for entry in switched for option in entry["options"]})
    # Where to run them again, and with which action: the directory of the
    # last run that switched them off; `verify` when a failsafe goal is among
    # them, since `test` never reaches it.
    domains = [domain for entry in switched for domain in entry["domains"]]
    working_directory = domains[-1] if domains else _receipt_domain(considered[0])
    action = "verify" if any("failsafe" in entry["plugins"] for entry in switched) else "test"
    decision: Dict[str, Any] = {
        "state": "unknown" if unknown else "known",
        "by_option": by_option[:MAX_LISTED],
        "cause_unknown": cause_unknown[:MAX_LISTED],
        "unmatched": listed_unmatched[:MAX_LISTED],
        "unknown": unknown[:MAX_LISTED],
        "options": options[:MAX_LISTED],
        "test_action": action,
        "working_directory": working_directory,
    }
    if by_pinned_task:
        # Only when there is one, so a run with no pinned task keeps its shape.
        decision["by_pinned_task"] = by_pinned_task[:MAX_LISTED]
        decision["pinned_options"] = pinned_used[:MAX_LISTED]
    for key, full in (
        ("by_option", by_option),
        ("cause_unknown", cause_unknown),
        ("unmatched", listed_unmatched),
        ("unknown", unknown),
        ("options", options),
        ("by_pinned_task", by_pinned_task),
        ("pinned_options", pinned_used),
    ):
        if len(full) > MAX_LISTED:
            decision[f"{key}_total"] = len(full)
    return decision


def validate_switched_off(value: Any) -> Dict[str, Any]:
    """Refuse a decision the sealed record cannot carry (``ValueError``).

    Its shape stays within the depth the control record keeps: lists of flat
    entries, and the options once, beside them.
    """

    if not isinstance(value, Mapping):
        raise ValueError("switched_off must be an object")
    allowed = {
        "state", "by_option", "cause_unknown", "unmatched", "unknown", "working_directory",
        "options", "test_action",
        "by_option_total", "cause_unknown_total", "unmatched_total", "unknown_total",
        "options_total", "by_pinned_task", "pinned_options", "by_pinned_task_total",
        "pinned_options_total",
    }
    if set(value) - allowed or value.get("state") not in {"known", "unknown"}:
        raise ValueError("switched_off has unknown fields or state")
    for key in ("by_option", "cause_unknown", "unmatched", "unknown", "options"):
        items = value.get(key)
        if not isinstance(items, list) or len(items) > MAX_LISTED:
            raise ValueError(f"switched_off {key} is invalid")
        total = value.get(f"{key}_total")
        if total is not None and (type(total) is not int or total <= len(items)):
            raise ValueError(f"switched_off {key}_total is invalid")
    # The pinned task's own modules are optional: a record without them is a
    # run with none (or one sealed before they were kept apart).
    for key in ("by_pinned_task", "pinned_options"):
        if key not in value:
            if f"{key}_total" in value:
                raise ValueError(f"switched_off {key}_total is invalid")
            continue
        items = value[key]
        if not isinstance(items, list) or not items or len(items) > MAX_LISTED:
            raise ValueError(f"switched_off {key} is invalid")
        total = value.get(f"{key}_total")
        if total is not None and (type(total) is not int or total <= len(items)):
            raise ValueError(f"switched_off {key}_total is invalid")
    if ("by_pinned_task" in value) != ("pinned_options" in value):
        raise ValueError("switched_off names the pinned task's options exactly beside its modules")
    for option in value.get("pinned_options", ()):
        if type(option) is not str or not option.strip():
            raise ValueError("switched_off pinned option is invalid")
    if value.get("test_action") not in TEST_ACTIONS:
        raise ValueError("switched_off test_action is invalid")
    if bool(value["by_option"]) != bool(value["options"]):
        raise ValueError("switched_off names its options exactly when modules are by option")
    for option in value["options"]:
        if type(option) is not str or not option.strip():
            raise ValueError("switched_off option is invalid")
    for key in ("by_option", "cause_unknown", "by_pinned_task"):
        for item in value.get(key, ()):
            if (
                not isinstance(item, Mapping)
                or set(item) != {"module", "declared"}
                or type(item["module"]) is not str
                or type(item["declared"]) is not int
                or item["declared"] <= 0
            ):
                raise ValueError(f"switched_off {key} entry is invalid")
    for item in value["unmatched"]:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"module", "reason"}
            or item["reason"] not in UNMATCHED_REASONS
        ):
            raise ValueError("switched_off unmatched entry is invalid")
    for item in value["unknown"]:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"receipt_id", "reason"}
            or item["reason"] not in DECISION_UNKNOWN_REASONS
        ):
            raise ValueError("switched_off unknown entry is invalid")
    if value["state"] == "unknown" and not value["unknown"]:
        raise ValueError("an unknown switched_off decision names what could not be read")
    return dict(value)


# --- the sentences -----------------------------------------------------------


def _total(decision: Mapping[str, Any], key: str) -> int:
    return int(decision.get(f"{key}_total") or len(decision.get(key) or ()))


def by_option_total(decision: Optional[Mapping[str, Any]]) -> int:
    return _total(decision, "by_option") if isinstance(decision, Mapping) else 0


def _modules_phrase(count: int) -> str:
    return (
        "1 module that declares tests"
        if count == 1
        else f"{count:,} modules that declare tests"
    )


def _module_name(module: str) -> str:
    return "the root module" if module == "." else f"`{module}`"


def _listed(items: Sequence[Mapping[str, Any]], total: int, *, counted: bool = True) -> str:
    named = [
        _module_name(str(item["module"]))
        + (f" ({item['declared']:,} declared)" if counted else "")
        for item in items[:SENTENCE_MODULES]
    ]
    more = total - len(named)
    if more > 0:
        named.append(f"{more:,} more")
    if len(named) == 1:
        return named[0]
    return ", ".join(named[:-1]) + " and " + named[-1]


def _options_phrase(decision: Mapping[str, Any], key: str = "options") -> str:
    options = list(decision.get(key) or ())
    quoted = [f"`{option}`" for option in options]
    more = _total(decision, key) - len(quoted)
    if more > 0:
        quoted.append(f"{more:,} more")
    if len(quoted) == 1:
        return f"option {quoted[0]}"
    return "options " + ", ".join(quoted[:-1]) + " and " + quoted[-1]


def switch_off_sentence(decision: Mapping[str, Any]) -> str:
    """The test command's option `-Dx=true` switched off the tests of 1 module ..."""

    total = _total(decision, "by_option")
    return (
        f"the test command's {_options_phrase(decision)} switched off the tests of "
        f"{_modules_phrase(total)}: {_listed(decision['by_option'], total)}"
    )


def gate_reason_clause(decision: Optional[Mapping[str, Any]]) -> str:
    """What the test gate's accepted reason adds, or "" when there is nothing to add."""

    if not isinstance(decision, Mapping):
        return ""
    count = (
        _total(decision, "by_option")
        + _total(decision, "cause_unknown")
        + _total(decision, "by_pinned_task")
    )
    if count:
        # The subject is "the tests", plural whatever the module count.
        noun = "module that declares" if count == 1 else "modules that declare"
        return f"the tests of {count:,} {noun} tests were switched off"
    if decision.get("state") == "unknown":
        return "whether the command switched off any module's tests is not known"
    return ""


def refusal_guidance(decision: Mapping[str, Any]) -> str:
    """What the model reads once, when an option of its command switched tests off."""

    directory = str(decision.get("working_directory") or "")
    action = str(decision.get("test_action") or "test")
    total = _total(decision, "by_option")
    if total == 1:
        printed = "for its test goal, and no test result of this run comes from it"
        them = "that module's"
    else:
        printed = "for the test goal of each, and no test result of this run comes from them"
        them = "those modules'"
    return (
        f"Test phase not closed yet: {switch_off_sentence(decision)}. Maven printed "
        f"'Tests are skipped.' {printed}. Either run {them} tests (the harness's own action "
        f"build(action='{action}', working_directory='{directory}') adds no such option), or "
        "claim done again and say in key_results why they cannot run here. This is said "
        "once; the next claim is graded as usual."
    )


_UNKNOWN_SENTENCES = {
    "log_unreadable": "the job log could not be read",
    "log_cut": "the job log ends before Maven's BUILD line",
    "parallel_build": "the build ran modules in parallel, so its log does not tie each line "
    "to a goal",
    "scan_too_large": "the log's goal lines were more than SAG reads",
    "no_log": "no log of the run was kept",
    "quiet_log": "the build ran quietly (-q), so its log has no goal lines",
    "log_redirected": "the build wrote its log to a file of its own (-l)",
    "not_maven": "SAG reads this only from Maven's output",
    "not_recorded": "the run's test record does not carry it",
    "goals_cut": "the run skipped more test goals than SAG records",
}
_UNMATCHED_SENTENCES = {
    "module_location_unknown": "Maven's log does not say where the module is",
    "catalog_name_shared": "two modules of the build share its name in the catalog",
    "catalog_unavailable": "the survey's test catalog could not be read",
    "catalog_root_uncounted": "the survey's test catalog does not count the root module's "
    "tests apart",
}


def check_reason(decision: Mapping[str, Any]) -> str:
    """The sentence of SAG's check that is not confirmed beside the conflict."""

    return switch_off_sentence(decision)


def data_notes(decision: Optional[Mapping[str, Any]]) -> Tuple[str, ...]:
    """The report's data notes for what is not a conflict: unknown causes and states."""

    if not isinstance(decision, Mapping):
        return ()
    notes: List[str] = []
    by_pinned_task = decision.get("by_pinned_task") or []
    if by_pinned_task:
        total = _total(decision, "by_pinned_task")
        notes.append(
            f"the pinned task's own {_options_phrase(decision, 'pinned_options')} switched off "
            f"the tests of {_modules_phrase(total)}: {_listed(by_pinned_task, total)}; the task "
            "does not run them, so SAG does not count them as left unrun"
        )
    cause_unknown = decision.get("cause_unknown") or []
    if cause_unknown:
        total = _total(decision, "cause_unknown")
        notes.append(
            "the test goal reported 'Tests are skipped.' in "
            f"{_modules_phrase(total)}: {_listed(cause_unknown, total)}; SAG could not tie "
            "this to an option of the command"
        )
    unmatched = decision.get("unmatched") or []
    if unmatched:
        total = _total(decision, "unmatched")
        reasons = sorted({_UNMATCHED_SENTENCES[item["reason"]] for item in unmatched})
        module = "1 module" if total == 1 else f"{total:,} modules"
        notes.append(
            f"the test goal reported 'Tests are skipped.' in {module} SAG could not match to "
            f"its test catalog: {_listed(unmatched, total, counted=False)} "
            f"({'; '.join(reasons)})"
        )
    if decision.get("state") == "unknown":
        reasons = sorted(
            {_UNKNOWN_SENTENCES.get(item["reason"], item["reason"]) for item in decision["unknown"]}
        )
        notes.append(
            "SAG could not read whether the test command switched off any module's tests: "
            + "; ".join(reasons)
        )
    return tuple(notes)


__all__ = [
    "STATE_NONE",
    "STATE_SKIPPED",
    "STATE_UNKNOWN",
    "by_option_total",
    "check_reason",
    "data_notes",
    "gate_reason_clause",
    "goal_scan_command",
    "pinned_task_options",
    "pom_batch_command",
    "read_test_goal_skips",
    "refusal_guidance",
    "scan_test_goals",
    "skip_cause",
    "switch_off_sentence",
    "switched_off_modules",
    "validate_switched_off",
    "validate_test_goal_skips",
]
