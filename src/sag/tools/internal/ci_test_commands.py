"""The commands a repository's CI workflows run their tested builds with.

A pure reader beside ``ci_java_versions``: it takes the same repository-relative
paths and texts the survey fetched for the CI JDK facts and returns a record.
It runs nothing and reads nothing itself.

What it records, per GitHub Actions workflow file:

- how the workflow is triggered (``on:``): push, pull_request, schedule,
  workflow_dispatch, or other;
- for each job that has a step running a tested build: the job id (on one
  line, capped), the job's own ``if:`` and ``continue-on-error``, and each of
  its steps that launches the build tool with a goal or task that reaches the
  tests. For each such step, the command segments that launch the build tool,
  as written (capped, with a mark when cut or when its quoting is not closed),
  with the directory each runs in when the file says (the step's
  ``working-directory``, else the job's or the workflow's
  ``defaults.run.working-directory``, then any ``cd`` before it in the same
  script, a ``cd`` inside a subshell ending with it; after ``cd -``,
  ``pushd`` or ``popd`` it is "a directory SAG did not follow" until a ``cd``
  to an absolute path); the step's own ``if:`` as written (capped); its
  ``continue-on-error``; its ``shell`` when that is not a POSIX shell (the
  step's, the defaults', or PowerShell on a runner named literally as a
  Windows one): its text is then not read as a POSIX script, so a word in it
  is never taken for a command SAG does not resolve. When the step's ``if:``
  or the job's names a matrix axis, the axis; the job holds each such axis's
  values once (the list, plus ``include``, minus ``exclude``), or why they
  could not be read, for the axes of its recorded steps (at most 4, and how
  many there are). A step
  whose command carries an option that switches the tests off is listed too,
  as written, when its job runs a tested build: a project's POM can read such
  an option its own way, so whether its tests run is not decided here.
- ``axis_selects_steps`` on a job only when every listed step of it is guarded
  by one equality between the same axis of the job's literal matrix and a
  literal, and the steps compare at least two of that axis's values, and the
  job's environment (its ``runs-on``, its ``container``, a step's ``shell``, a
  setup action's ``with:``) is not taken from that axis: then in CI every
  value runs, and the job's test run is all of those steps together. Steps
  picked by the axis the environment comes from are each run's variant for
  its environment, so nothing more is said of them, as of any other guard.
- one of three states: ``recorded`` (commands recorded), ``none_found`` (read,
  and no tested-build command in it), ``unreadable`` (not parsed, too large,
  not a workflow, past a work bound, or only parts SAG does not resolve, such
  as a command that is a ``${{ }}`` expression). ``unreadable`` never reads as
  ``none_found``; a workflow past a work bound keeps the jobs read before it.
- what it does not follow: reusable workflows a job calls (``uses:`` on the
  job); local actions it cannot read (any ``uses: ./...`` other than a
  ``.github/actions/<name>`` it has, or one called from inside an action).
  In a job with no command on record, the actions it calls from elsewhere
  (other than GitHub's own ``actions/...``) are kept apart
  (``actions_not_read``): the compact copy names them as not followed only
  when no command is on record in any workflow, where "none found" would
  otherwise be said. Local composite actions it can read are followed one
  level, as the JDK reader follows them.

Its work is bounded as the JDK reader's is (YAML aliases can repeat one step
many times): at most 500 jobs per workflow, 500 steps per job, and 20,000 steps
in all the files; each distinct script is read once.

It makes no claim about which command is "the" CI command. A record names no
project, workflow, axis or property of its own: everything in it is read from
the files.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .ci_java_versions import (
    _ACTION_RE,
    _ACTIONS_EXPRESSION_RE,
    _CODE_SCANNING_ACTIONS,
    _EXPRESSION_WORD,
    _GRADLE_INFO_OPTIONS,
    _GRADLE_TEST_TASKS,
    _MAVEN_INFO_OPTIONS,
    _MAVEN_OPTIONS_WITH_VALUE,
    _MAVEN_TEST_PHASES,
    _SAFE_LOADER,
    _SHELLS,
    _WORKFLOW_RE,
    MAX_CI_FILE_BYTES,
    MAX_CI_FILES,
    MAX_CI_TOTAL_BYTES,
    _command_segments,
    _command_start,
    _launcher,
    _local_action_name,
    _mapping,
    _not_a_goal,
    runs_tested_build,
)

STATE_RECORDED = "recorded"
STATE_NONE_FOUND = "none_found"
STATE_UNREADABLE = "unreadable"

# How the record is bounded. A command or guard past its cap is cut and marked.
MAX_COMMAND_CHARS = 200
MAX_GUARD_CHARS = 120
MAX_JOB_ID_CHARS = 60
MAX_DIRECTORY_CHARS = 80
MAX_JOBS_PER_WORKFLOW = 40
MAX_STEPS_PER_JOB = 12
MAX_COMMANDS_PER_STEP = 6
MAX_AXIS_VALUES = 16
MAX_AXES_PER_JOB = 4
MAX_NOTES_PER_WORKFLOW = 8
# How much work the reader does at most, as the JDK reader bounds its own.
MAX_JOBS_READ = 500
MAX_STEPS_READ = 500
MAX_STEP_EVALUATIONS = 20_000
# What the compact copy on the survey facts keeps, and its size in all.
COMPACT_JOBS = 8
COMPACT_STEPS = 4
COMPACT_COMMANDS = 3
COMPACT_NOTES = 5
COMPACT_NOTE_CHARS = 160
COMPACT_MAX_BYTES = 8_000

TRIGGER_ORDER = ("push", "pull_request", "schedule", "workflow_dispatch", "other")
_PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})
_MATRIX_AXIS_RE = re.compile(r"\bmatrix\.([A-Za-z_][\w-]*)")
_MODULE_SELECTION = frozenset({"-pl", "--projects", "-p", "--project-dir"})
_POSIX_SHELLS = frozenset({"bash", "sh"})
CUT_MARK = " …"


def _one_line(text: Any) -> str:
    return " ".join(str(text).split())


def _cut(text: Any, limit: int) -> Tuple[str, bool]:
    text = _one_line(text)
    if len(text) <= limit:
        return text, False
    return text[: limit - len(CUT_MARK)].rstrip() + CUT_MARK, True


def _cut_middle(text: Any, limit: int) -> str:
    """Cut in the middle, so both ends of a guard stay in sight."""
    text = _one_line(text)
    if len(text) <= limit:
        return text
    keep = limit - 3
    head, tail = text[: keep // 2].rstrip(), text[len(text) - (keep - keep // 2) :].lstrip()
    return f"{head} … {tail}"


def _scalar(value: Any) -> bool:
    """A matrix value that can be shown: text, a number or a boolean."""
    return isinstance(value, (str, int, float, bool))


def _value_text(value: Any) -> str:
    """A matrix value as the workflow writes it (`true`, not `True`)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _job_name(job_id: Any) -> str:
    return _cut(job_id, MAX_JOB_ID_CHARS)[0]


def _triggers(document: Mapping[Any, Any]) -> List[str]:
    """The workflow's triggers, in TRIGGER_ORDER. YAML 1.1 reads a bare ``on`` key as True."""
    raw = document.get("on", document.get(True))
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, list):
        names = [str(item) for item in raw if isinstance(item, str)]
    elif isinstance(raw, dict):
        names = [str(key) for key in raw]
    else:
        names = []
    found = set()
    for name in names:
        name = name.strip()
        if name == "push":
            found.add("push")
        elif name in _PULL_REQUEST_EVENTS:
            found.add("pull_request")
        elif name in ("schedule", "workflow_dispatch"):
            found.add(name)
        elif name:
            found.add("other")
    return [name for name in TRIGGER_ORDER if name in found]


def _axis_values(matrix: Any, axis: str) -> Tuple[Optional[List[Any]], Optional[str], int]:
    """Every value one matrix axis takes: the list, plus include, minus exclude;
    why they could not be read; and how many values there are in all (a value
    that is not text, a number or a boolean counts, though it is not shown).

    Unlike the JDK reader, an ``experimental`` include entry counts: it runs.
    """
    if matrix is None:
        return None, "the job has no matrix", 0
    if not isinstance(matrix, dict):
        return None, "the matrix is not a literal mapping", 0
    base = matrix.get(axis)
    values: List[Any] = []
    unshown = 0
    if isinstance(base, list):
        values.extend(value for value in base if _scalar(value))
        unshown = sum(1 for value in base if not _scalar(value))
    elif base is not None:
        return None, f"the axis {axis} is not a literal list", 0
    include = matrix.get("include")
    if include is not None and not isinstance(include, list):
        return None, "the matrix include is not a literal list", 0
    for entry in include or []:
        if isinstance(entry, dict) and axis in entry and _scalar(entry[axis]):
            if entry[axis] not in values:
                values.append(entry[axis])
    exclude = matrix.get("exclude")
    if exclude is not None and not isinstance(exclude, list):
        return None, "the matrix exclude is not a literal list", 0
    for entry in exclude or []:
        # Only an entry that names this axis alone removes a value from every
        # combination; one naming other axes too removes some combinations.
        if isinstance(entry, dict) and set(entry) == {axis} and _scalar(entry[axis]):
            values = [value for value in values if value != entry[axis]]
    if not values:
        return None, f"the matrix gives no values for {axis}", 0
    return values, None, len(values) + unshown


def _segment_build(words: Sequence[str], depth: int = 0) -> Optional[Tuple[str, List[str]]]:
    """(the build tool, its arguments) when this command launches Maven or Gradle."""
    index, _assignments = _command_start(words)
    if index >= len(words):
        return None
    word = words[index]
    args = list(words[index + 1 :])
    base = word.rsplit("/", 1)[-1]
    if base in _SHELLS and depth == 0 and "-c" in args:
        position = args.index("-c")
        if position + 1 < len(args):
            for inner in _command_segments(args[position + 1]):
                found = _segment_build(inner, depth + 1)
                if found:
                    return found
        return None
    tool = _launcher(word)
    if tool is None:
        return None
    if tool == "maven" and any(arg in _MAVEN_INFO_OPTIONS for arg in args):
        return None
    if tool == "gradle" and any(arg in _GRADLE_INFO_OPTIONS for arg in args):
        return None
    return tool, args


def _reaches_tests(tool: str, args: Sequence[str]) -> bool:
    """Whether the goals or tasks reach the tests, whatever options switch them off."""
    goals: List[str] = []
    skip_next = False
    for word in args:
        if skip_next:
            skip_next = False
            continue
        if tool == "maven" and word in _MAVEN_OPTIONS_WITH_VALUE:
            skip_next = True
            continue
        if tool == "gradle" and word in ("-x", "--exclude-task"):
            skip_next = True
            continue
        if _not_a_goal(word):
            continue
        goals.append(word if tool == "maven" else word.rsplit(":", 1)[-1])
    if not goals:
        return True  # The project's default goal or task.
    if tool == "maven":
        return any(goal in _MAVEN_TEST_PHASES for goal in goals)
    return any(goal in _GRADLE_TEST_TASKS or goal.endswith(("test", "Test")) for goal in goals)


# --- reading a `run:` script ------------------------------------------------------

# A `${{ }}` expression while the script is read, and a command substitution
# (`$( )` or backticks) as one opaque word: the command it runs is not this one.
_HIDDEN = "\x00"
_SUBSTITUTION_WORD = "$(SAG_COMMAND_SUBSTITUTION)"
_HEREDOC_RE = re.compile(r"""(['"]?)([^\s'"<>;&|()]+)\1""")


def _pieces(script: str) -> List[Tuple[str, str, bool, int]]:
    """Each shell command of a script: (its text as written, its text with each
    command substitution as one word, whether its quoting is left open, how
    many subshells `( )` it runs in).

    Split at `;`, `&&`, `||`, `|`, `&` and line ends outside quotes and outside
    command substitutions; a comment is dropped; the body of a here-document is
    not a command; the parentheses of a subshell are not part of a command.
    """
    text = re.sub(r"\\\r?\n", " ", script)
    expressions: List[str] = []

    def hide(match: "re.Match[str]") -> str:
        expressions.append(match.group(0))
        return f"{_HIDDEN}{len(expressions) - 1}{_HIDDEN}"

    masked = _ACTIONS_EXPRESSION_RE.sub(hide, text)

    def shown(piece: str) -> str:
        return re.sub(
            f"{_HIDDEN}(\\d+){_HIDDEN}", lambda found: expressions[int(found.group(1))], piece
        )

    pieces: List[Tuple[str, str, bool, int]] = []
    written: List[str] = []
    flat: List[str] = []
    quote: Optional[str] = None
    depth = 0
    backtick = False
    heredocs: List[str] = []
    subshells = [0]

    def emit(chars: str) -> None:
        written.append(chars)
        if depth == 0 and not backtick:
            flat.append(chars)

    def close(open_quote: bool = False) -> None:
        piece = "".join(written)
        if piece.strip():
            pieces.append((shown(piece), shown("".join(flat)), open_quote, subshells[0]))
        written.clear()
        flat.clear()

    index, size = 0, len(masked)
    while index < size:
        char = masked[index]
        following = masked[index + 1 : index + 2]
        if quote == "'":
            emit(char)
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if char == "\\" and following:
                emit(char + following)
                index += 2
                continue
            emit(char)
            if char == '"':
                quote = None
            index += 1
            continue
        if char == "\\" and following:
            emit(char + following)
            index += 2
            continue
        if char in "'\"":
            quote = char
            emit(char)
            index += 1
            continue
        if backtick:
            written.append(char)
            if char == "`":
                backtick = False
            index += 1
            continue
        if depth > 0:
            written.append(char)
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
            continue
        if char == "`":
            flat.append(_SUBSTITUTION_WORD)
            written.append(char)
            backtick = True
            index += 1
            continue
        if char == "$" and following == "(":
            flat.append(_SUBSTITUTION_WORD)
            written.append("$(")
            depth = 1
            index += 2
            continue
        if char == "(" and not "".join(written).strip():
            subshells[0] += 1  # A subshell opens where a command starts.
            index += 1
            continue
        if char == ")" and subshells[0] > 0:
            close()
            subshells[0] -= 1
            index += 1
            continue
        if char == "#" and (not written or written[-1][-1:].isspace()):
            end = masked.find("\n", index)
            index = size if end < 0 else end
            continue
        if char == "\n":
            close()
            index += 1
            for delimiter in heredocs:
                while index < size:
                    end = masked.find("\n", index)
                    line = masked[index : size if end < 0 else end]
                    index = size if end < 0 else end + 1
                    if line.strip() == delimiter:
                        break
            heredocs.clear()
            continue
        if char in ";|":
            close()
            index += 2 if following in (char, "&") else 1
            continue
        if char == "&":
            previous = written[-1][-1:] if written else ""
            if previous in ("<", ">") or following == ">":
                emit(char)
                index += 1
                continue
            close()
            index += 2 if following == "&" else 1
            continue
        if masked.startswith("<<<", index):
            emit("<<<")
            index += 3
            continue
        if masked.startswith("<<", index):
            start = index + 2
            if masked[start : start + 1] == "-":
                start += 1
            while start < size and masked[start] in " \t":
                start += 1
            found = _HEREDOC_RE.match(masked, start)
            if found:
                heredocs.append(found.group(2))
                emit(masked[index : found.end()])
                index = found.end()
                continue
        emit(char)
        index += 1
    close(open_quote=quote is not None or depth > 0 or backtick)
    return pieces


def _piece_words(flat: str) -> List[str]:
    """The words of one command, each `${{ }}` expression as one opaque word."""
    text = _ACTIONS_EXPRESSION_RE.sub(_EXPRESSION_WORD, flat)
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
    # Grouping marks stuck to a word: `(cd`, `verify)`, `}`.
    cleaned: List[str] = []
    for word in words:
        if word and word[0] in "({" and len(word) > 1 and not word.startswith("${"):
            cleaned.append(word[0])
            word = word[1:]
        word = word.rstrip(")}") if not word.startswith(("${", "$(")) else word
        if word:
            cleaned.append(word)
    return cleaned


def _command_is_expression(words: Sequence[str]) -> bool:
    """Whether the command word itself (past assignments and launchers) is a
    `${{ }}` expression: what it runs is decided when the workflow runs."""
    index, _assignments = _command_start(words)
    return index < len(words) and words[index].startswith(_EXPRESSION_WORD)


# A directory change SAG does not follow (`cd -`, `pushd`, `popd`, a `cd` it
# cannot read), and what a command after it is said to run in.
_UNFOLLOWED_CHANGE = "\x00"
UNFOLLOWED_DIRECTORY = "a directory SAG did not follow"


def _cd_target(flat: str, words: Sequence[str], index: int) -> str:
    """Where one `cd` goes, as written (a `${{ }}` expression as in the file)."""
    position = index + 1
    while position < len(words) and words[position] in ("-P", "-L", "-e", "-@", "--"):
        position += 1
    if position >= len(words):
        return "~"
    target = words[position]
    if target == "-":
        return _UNFOLLOWED_CHANGE
    if _EXPRESSION_WORD not in target:
        return target
    # Put back the expressions the words stand for, in order.
    found = [match.group(0) for match in _ACTIONS_EXPRESSION_RE.finditer(flat)]
    before = sum(word.count(_EXPRESSION_WORD) for word in words[:position])
    needed = target.count(_EXPRESSION_WORD)
    if before + needed > len(found):
        return _UNFOLLOWED_CHANGE
    pieces = target.split(_EXPRESSION_WORD)
    shown = pieces[0]
    for offset, rest in enumerate(pieces[1:]):
        shown += found[before + offset] + rest
    return shown


def _read_script(script: str, env: Mapping[Any, Any]) -> Dict[str, Any]:
    """What one script holds: whether it runs a tested build, its build
    commands (text, cut, reaches the tests, the `cd` words before it) and its
    commands that are expressions. A `cd` inside a subshell ends with it."""
    tested = False
    commands: List[Dict[str, Any]] = []
    expressions: List[str] = []
    changes: List[str] = []
    outer: List[List[str]] = []
    for written, flat, open_quote, subshells in _pieces(script):
        while len(outer) < subshells:
            outer.append(list(changes))
        while len(outer) > subshells:
            changes = outer.pop()
        words = _piece_words(flat)
        if not words:
            continue
        if _command_is_expression(words):
            expressions.append(_cut(written, 60)[0])
            continue
        index, _assignments = _command_start(words)
        if index < len(words) and words[index] == "cd":
            changes.append(_cd_target(flat, words, index))
            continue
        if index < len(words) and words[index] in ("pushd", "popd"):
            changes.append(_UNFOLLOWED_CHANGE)
            continue
        build = _segment_build(words)
        if build is None:
            continue
        tool, args = build
        text, cut = _cut(written, MAX_COMMAND_CHARS)
        if open_quote and not cut:
            # Its quoting is not closed: what follows is not read, so it is
            # marked as cut, never shown as the whole command.
            text, cut = text + CUT_MARK, True
        if runs_tested_build(_one_line(written), env):
            tested = True
        commands.append(
            {
                "command": text,
                "cut": cut,
                "reaches": _reaches_tests(tool, args),
                "changes": tuple(changes),
            }
        )
    return {"tested": tested, "commands": commands, "expressions": expressions}


def _directory(base: Optional[str], changes: Sequence[str]) -> Optional[str]:
    """Where a command runs: the step's directory, then each `cd` before it.

    A change SAG does not follow makes it "a directory SAG did not follow"
    until a `cd` to an absolute path; a base holding an expression or a
    variable is kept as written, and a relative `cd` is appended to it.
    """
    where = base
    for change in changes:
        if change == _UNFOLLOWED_CHANGE:
            where = UNFOLLOWED_DIRECTORY
        elif where is None or change.startswith(("/", "~", "$")):
            where = change
        elif where == UNFOLLOWED_DIRECTORY:
            continue
        elif "$" in where:
            where = posixpath.join(where, change)
        else:
            where = posixpath.normpath(posixpath.join(where, change))
    if where in (None, "", "."):
        return None
    return _cut(where, MAX_DIRECTORY_CHARS)[0]


def _text_setting(value: Any) -> Optional[str]:
    return _one_line(value) if isinstance(value, (str, int, float)) and str(value).strip() else None


def _continue_on_error(value: Any) -> Optional[str]:
    """`continue-on-error` as written, when it may let the step or job fail."""
    if value is None or value is False:
        return None
    text = _value_text(value).strip()
    if not text or text.lower() == "false":
        return None
    return _cut(text, 60)[0]


# --- reading a workflow -----------------------------------------------------------

_LITERAL = r"'(?:[^']|'')*'|-?\d+(?:\.\d+)?|true|false|null"
_EQUALITY_RE = re.compile(
    rf"^(?:matrix\.(?P<axis>[A-Za-z_][\w-]*)\s*==\s*(?P<value>{_LITERAL})"
    rf"|(?P<value2>{_LITERAL})\s*==\s*matrix\.(?P<axis2>[A-Za-z_][\w-]*))$"
)


def _axis_equality(guard: Any) -> Optional[Tuple[str, str]]:
    """(axis, value) when a guard is one equality between a matrix axis and a literal."""
    if not isinstance(guard, str):
        return None
    text = guard.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    found = _EQUALITY_RE.match(text)
    if not found:
        return None
    axis = found.group("axis") or found.group("axis2")
    value = found.group("value") or found.group("value2")
    if value.startswith("'"):
        value = value[1:-1].replace("''", "'")
    return axis, value


class _Notes:
    def __init__(self) -> None:
        self.not_followed: List[str] = []
        self.unresolved: List[str] = []
        # Actions from elsewhere, in jobs with no command on record.
        self.actions: List[str] = []

    @staticmethod
    def _add(target: List[str], text: str) -> None:
        text = _one_line(text)
        if text not in target:
            target.append(text)


class _Reader:
    """The work bound across all files, and each distinct script read once."""

    def __init__(self) -> None:
        self.steps_left = MAX_STEP_EVALUATIONS
        self._scripts: Dict[Tuple[str, Tuple[str, ...]], Dict[str, Any]] = {}

    def spend_step(self) -> bool:
        if self.steps_left <= 0:
            return False
        self.steps_left -= 1
        return True

    def read_script(self, script: str, env: Mapping[Any, Any]) -> Dict[str, Any]:
        words = tuple(
            f"{name}={env[name]}"
            for name in ("MAVEN_ARGS", "MAVEN_OPTS")
            if isinstance(env.get(name), str)
        )
        key = (script, words)
        if key not in self._scripts:
            self._scripts[key] = _read_script(script, env)
        return self._scripts[key]


class _Bound(Exception):
    """The reading of a workflow stopped at a work bound."""


def _step_shell(
    step: Mapping[Any, Any],
    job: Mapping[Any, Any],
    job_run: Mapping[Any, Any],
    workflow_run: Mapping[Any, Any],
) -> Optional[str]:
    """The step's shell when it is not a POSIX one, as written; else None.

    The step's `shell`, else the job's or the workflow's `defaults.run.shell`,
    else PowerShell on a runner the job names literally as a Windows one.
    """
    shell = (
        _text_setting(step.get("shell"))
        or _text_setting(job_run.get("shell"))
        or _text_setting(workflow_run.get("shell"))
    )
    if shell is None:
        runs_on = job.get("runs-on")
        labels = runs_on if isinstance(runs_on, list) else [runs_on]
        if any(
            isinstance(label, str) and label.strip().lower().startswith("windows")
            for label in labels
        ):
            return "pwsh (the default on a Windows runner)"
        return None
    if shell.split()[0].rsplit("/", 1)[-1] in _POSIX_SHELLS:
        return None
    return _cut(shell, 40)[0]


def _remote_action(uses: Any) -> Optional[str]:
    """An action called from outside the repository, other than GitHub's own."""
    if not isinstance(uses, str):
        return None
    name = uses.strip()
    if not name or name.startswith("./") or name.lower().startswith("actions/"):
        return None
    return _cut(name, 120)[0]


def _expanded_steps(
    steps: Sequence[Any],
    actions: Mapping[str, Any],
    job_id: str,
    notes: _Notes,
    remote: List[str],
) -> List[Tuple[Dict[Any, Any], Dict[Any, Any], Any]]:
    """(step, its env, its guard text) with local composite actions written in, one level."""
    expanded: List[Tuple[Dict[Any, Any], Dict[Any, Any], Any]] = []
    for step in steps[:MAX_STEPS_READ]:
        if not isinstance(step, dict):
            continue
        uses = step.get("uses")
        local = _local_action_name(uses)
        if local is None:
            if isinstance(uses, str) and uses.strip().startswith("./"):
                notes._add(
                    notes.not_followed,
                    f"job {job_id}: local action {_cut(uses, 120)[0]} (not read)",
                )
                continue
            name = _remote_action(uses)
            if name is not None:
                remote.append(name)
            expanded.append((step, _mapping(step.get("env")), step.get("if")))
            continue
        if local not in actions:
            notes._add(notes.not_followed, f"job {job_id}: local action {local} (not read)")
            continue
        runs = _mapping(_mapping(actions[local]).get("runs"))
        inner_steps = runs.get("steps")
        if not isinstance(inner_steps, list):
            continue
        for inner in inner_steps[:MAX_STEPS_READ]:
            if not isinstance(inner, dict):
                continue
            inner_uses = inner.get("uses")
            if isinstance(inner_uses, str) and inner_uses.strip().startswith("./"):
                nested = _local_action_name(inner_uses) or _cut(inner_uses, 120)[0]
                notes._add(
                    notes.not_followed,
                    f"job {job_id}: local action {nested}, called from action {local}",
                )
                continue
            name = _remote_action(inner_uses)
            if name is not None:
                remote.append(name)
            guards = [text for text in (step.get("if"), inner.get("if")) if text is not None]
            guard = (
                " and ".join(f"({text})" for text in guards)
                if len(guards) > 1
                else (guards[0] if guards else None)
            )
            expanded.append(
                (inner, {**_mapping(step.get("env")), **_mapping(inner.get("env"))}, guard)
            )
    return expanded


def _read_job(
    job_id: str,
    job: Mapping[Any, Any],
    workflow: Mapping[Any, Any],
    actions: Mapping[str, Any],
    notes: _Notes,
    reader: _Reader,
) -> Optional[Dict[str, Any]]:
    uses = job.get("uses")
    if isinstance(uses, str):
        notes._add(notes.not_followed, f"job {job_id}: reusable workflow {_cut(uses, 120)[0]}")
        return None
    raw_steps = job.get("steps")
    if raw_steps is None:
        return None
    if not isinstance(raw_steps, list):
        notes._add(notes.unresolved, f"job {job_id}: its steps are not a literal list")
        return None
    if len(raw_steps) > MAX_STEPS_READ:
        raise _Bound(f"job {job_id} has more than {MAX_STEPS_READ} steps; the rest is not read")
    if any(
        isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].strip().lower().startswith(_CODE_SCANNING_ACTIONS)
        for step in raw_steps
    ):
        return None  # A code-scanning job builds to analyse, not to test.
    matrix = _mapping(job.get("strategy")).get("matrix")
    workflow_env = _mapping(workflow.get("env"))
    job_env = _mapping(job.get("env"))
    job_guard = job.get("if")
    job_run = _mapping(_mapping(job.get("defaults")).get("run"))
    workflow_run = _mapping(_mapping(workflow.get("defaults")).get("run"))
    tested = False
    steps: List[Dict[str, Any]] = []
    steps_total = 0
    equalities: List[Optional[Tuple[str, str]]] = []
    axes_named: List[str] = []
    remote: List[str] = []
    # What the job's environment is taken from: its runner, its container, a
    # step's shell, a setup action's inputs.
    environment: List[Any] = [
        job.get("runs-on"),
        job.get("container"),
        job_run.get("shell"),
        workflow_run.get("shell"),
    ]
    for step, step_env, guard in _expanded_steps(raw_steps, actions, job_id, notes, remote):
        environment.append(step.get("shell"))
        if step.get("uses") is not None:
            environment.append(step.get("with"))
        if not reader.spend_step():
            raise _Bound(
                f"the work bound of {MAX_STEP_EVALUATIONS} steps for all CI files was reached; "
                "the rest is not read"
            )
        script = step.get("run")
        if script is None:
            continue
        if not isinstance(script, str):
            notes._add(notes.unresolved, f"job {job_id}: a run command is not literal text")
            continue
        env = {**workflow_env, **job_env, **step_env}
        read = reader.read_script(script, env)
        tested = tested or read["tested"]
        shell = _step_shell(step, job, job_run, workflow_run)
        # A script for another shell is not read as a POSIX one: a word that
        # looks like a command there is not one SAG could resolve or not.
        for expression in read["expressions"] if shell is None else ():
            notes._add(
                notes.unresolved,
                f"job {job_id}: a command is an expression SAG does not resolve ({expression})",
            )
        if not any(command["reaches"] for command in read["commands"]):
            continue
        steps_total += 1
        equalities.append(_axis_equality(guard))
        if len(steps) >= MAX_STEPS_PER_JOB:
            continue
        axes = _MATRIX_AXIS_RE.findall(" ".join(str(text) for text in (guard, job_guard) if text))
        if axes and axes[0] not in axes_named:
            axes_named.append(axes[0])
        base = (
            _text_setting(step.get("working-directory"))
            or _text_setting(job_run.get("working-directory"))
            or _text_setting(workflow_run.get("working-directory"))
        )
        commands: List[Dict[str, Any]] = []
        for command in read["commands"]:
            entry: Dict[str, Any] = {"command": command["command"]}
            if command["cut"]:
                entry["cut"] = True
            where = _directory(base, command["changes"])
            if where:
                entry["in"] = where
            commands.append(entry)
        record: Dict[str, Any] = {"commands": commands[:MAX_COMMANDS_PER_STEP]}
        if len(commands) > MAX_COMMANDS_PER_STEP:
            record["commands_total"] = len(commands)
        guard_text = _cut(_value_text(guard), MAX_GUARD_CHARS)[0] if guard is not None else ""
        if guard_text:
            record["if"] = guard_text
        if axes:
            record["axis"] = axes[0]
        if shell is not None:
            record["shell"] = shell
        continues = _continue_on_error(step.get("continue-on-error"))
        if continues:
            record["continue_on_error"] = continues
        steps.append(record)
    if not tested or not steps:
        for name in remote:
            notes._add(notes.actions, f"job {job_id}: action {name} (not read)")
        return None
    job_record: Dict[str, Any] = {"job": job_id, "steps": steps}
    if steps_total > len(steps):
        job_record["steps_total"] = steps_total
    if job_guard is not None and _value_text(job_guard).strip():
        job_record["if"] = _cut(_value_text(job_guard), MAX_GUARD_CHARS)[0]
    continues = _continue_on_error(job.get("continue-on-error"))
    if continues:
        job_record["continue_on_error"] = continues
    axes_record: Dict[str, Dict[str, Any]] = {}
    if len(axes_named) > MAX_AXES_PER_JOB:
        job_record["axes_total"] = len(axes_named)
    for axis in axes_named[:MAX_AXES_PER_JOB]:
        values, why, total = _axis_values(matrix, axis)
        if values is None:
            axes_record[axis] = {"unread": why}
        else:
            axes_record[axis] = {
                "values": [_cut(_value_text(value), 60)[0] for value in values[:MAX_AXIS_VALUES]]
            }
            if total > min(len(values), MAX_AXIS_VALUES):
                axes_record[axis]["values_total"] = total
    if axes_record:
        job_record["axes"] = axes_record
    selecting = _selecting_axis(equalities, matrix)
    if selecting and selecting in _environment_axes(environment):
        # The steps are the job's variants for each environment it runs in:
        # each run of the job takes one of them, so nothing more is said.
        selecting = None
    if selecting:
        job_record["axis_selects_steps"] = selecting
    return job_record


def _environment_axes(settings: Sequence[Any]) -> set:
    """The matrix axes any of these settings is taken from."""
    try:
        text = json.dumps(settings, default=str)
    except (TypeError, ValueError):  # pragma: no cover - YAML gives plain data
        text = str(settings)
    return set(_MATRIX_AXIS_RE.findall(text))


def _selecting_axis(equalities: Sequence[Optional[Tuple[str, str]]], matrix: Any) -> Optional[str]:
    """The axis whose values select the job's steps, when every listed step is
    guarded by one equality of that axis with a literal, the axis is one of the
    job's literal matrix, and the steps compare at least two of its values."""
    if len(equalities) < 2 or any(item is None for item in equalities):
        return None
    axes = {item[0] for item in equalities if item}
    if len(axes) != 1:
        return None
    (axis,) = axes
    values, _why, _total = _axis_values(matrix, axis)
    if values is None:
        return None
    known = {_value_text(value) for value in values}
    compared = {item[1] for item in equalities if item}
    if len(compared) < 2 or not compared <= known:
        return None
    return axis


def _read_workflow(
    path: str, document: Any, actions: Mapping[str, Any], reader: _Reader
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"file": path}
    if not isinstance(document, dict):
        return {**entry, "state": STATE_UNREADABLE, "reason": "not a workflow mapping"}
    entry["triggers"] = _triggers(document)
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return {**entry, "state": STATE_UNREADABLE, "reason": "it has no literal jobs mapping"}
    notes = _Notes()
    recorded: List[Dict[str, Any]] = []
    jobs_total = 0
    bound: Optional[str] = None
    try:
        for position, (job_id, job) in enumerate(jobs.items()):
            if position >= MAX_JOBS_READ:
                raise _Bound(f"it has more than {MAX_JOBS_READ} jobs; the rest is not read")
            if not isinstance(job, dict):
                continue
            job_record = _read_job(_job_name(job_id), job, document, actions, notes, reader)
            if job_record is None:
                continue
            jobs_total += 1
            if len(recorded) < MAX_JOBS_PER_WORKFLOW:
                recorded.append(job_record)
    except _Bound as stopped:
        bound = str(stopped)
    if recorded:
        entry["jobs"] = recorded
        if jobs_total > len(recorded):
            entry["jobs_total"] = jobs_total
    if bound is not None:
        # Read in part: what was read is kept, and the workflow could not be read in full.
        entry.update(state=STATE_UNREADABLE, reason=bound)
    elif recorded:
        entry["state"] = STATE_RECORDED
    elif notes.unresolved:
        entry.update(state=STATE_UNREADABLE, reason=notes.unresolved[0])
    else:
        entry["state"] = STATE_NONE_FOUND
    for key, items in (
        ("not_followed", notes.not_followed),
        ("unresolved", notes.unresolved),
        ("actions_not_read", notes.actions),
    ):
        if items:
            entry[key] = items[:MAX_NOTES_PER_WORKFLOW]
            if len(items) > MAX_NOTES_PER_WORKFLOW:
                entry[f"{key}_total"] = len(items)
    return entry


def read_ci_test_commands(
    files: Mapping[str, Optional[str]], skipped: Iterable[str] = ()
) -> Dict[str, Any]:
    """The record for every workflow file in ``files`` and in ``skipped``.

    ``files`` maps repository-relative paths to their text (None when it could
    not be read); ``skipped`` holds the ``"<path>: <reason>"`` lines of the
    files the survey did not fetch (past a bound). Never raises.
    """
    workflows: List[Dict[str, Any]] = []
    seen: set = set()
    try:
        for line in skipped:
            path, _sep, reason = str(line).partition(": ")
            if _WORKFLOW_RE.match(path) and path not in seen:
                seen.add(path)
                workflows.append(
                    {"file": path, "state": STATE_UNREADABLE, "reason": reason or "not read"}
                )
        paths = sorted(str(path) for path in files)
        actions: Dict[str, Any] = {}
        documents: List[Tuple[str, Any, Optional[str]]] = []
        budget = MAX_CI_TOTAL_BYTES
        ci_paths = [path for path in paths if _WORKFLOW_RE.match(path) or _ACTION_RE.match(path)]
        for position, path in enumerate(ci_paths):
            text = files[path]
            why: Optional[str] = None
            document: Any = None
            if position >= MAX_CI_FILES:
                why = f"more than {MAX_CI_FILES} CI files"
            elif not isinstance(text, str):
                why = "it could not be read"
            else:
                size = len(text.encode("utf-8", errors="replace"))
                if size > MAX_CI_FILE_BYTES:
                    why = f"larger than {MAX_CI_FILE_BYTES} bytes"
                elif size > budget:
                    why = f"past the {MAX_CI_TOTAL_BYTES}-byte total for all CI files"
                else:
                    budget -= size
                    try:
                        import yaml

                        document = yaml.load(text, Loader=_SAFE_LOADER)
                    except Exception as exc:
                        why = f"its YAML could not be parsed ({type(exc).__name__})"
            action = _ACTION_RE.match(path)
            if action:
                if why is None:
                    actions.setdefault(action.group(1), document)
                continue
            documents.append((path, document, why))
        reader = _Reader()
        for path, document, why in documents:
            if path in seen:
                continue
            seen.add(path)
            if why is not None:
                workflows.append({"file": path, "state": STATE_UNREADABLE, "reason": why})
                continue
            try:
                workflows.append(_read_workflow(path, document, actions, reader))
            except Exception as exc:  # one odd file never hides the others
                workflows.append(
                    {
                        "file": path,
                        "state": STATE_UNREADABLE,
                        "reason": f"it could not be read as a workflow ({type(exc).__name__})",
                    }
                )
    except Exception as exc:  # pragma: no cover - the reader never raises
        return {
            "workflows": workflows,
            "error": f"the CI files could not be read ({type(exc).__name__})",
        }
    workflows.sort(key=lambda entry: entry["file"])
    return {"workflows": workflows}


def normalize_ci_directory(directory: Optional[str]) -> str:
    """Canonicalize a checkout path while preserving unresolved directories."""
    directory = directory or "."
    if "$" in directory or directory == UNFOLLOWED_DIRECTORY:
        return directory
    return posixpath.normpath(directory)


def ci_launcher_families(record: Any) -> Dict[str, set[str]]:
    """Launcher families by recorded working directory, with the CI root as `.`."""
    families: Dict[str, set[str]] = {}
    if not isinstance(record, Mapping):
        return families
    for workflow in record.get("workflows") or ():
        if not isinstance(workflow, Mapping) or workflow.get("state") != STATE_RECORDED:
            continue
        for job in workflow.get("jobs") or ():
            for step in job.get("steps") or ():
                for command in step.get("commands") or ():
                    text = command.get("command")
                    if not isinstance(text, str):
                        continue
                    build = _segment_build(_piece_words(text))
                    if build:
                        directory = normalize_ci_directory(command.get("in"))
                        families.setdefault(directory, set()).add(build[0])
    return families


# --- the compact copy and its renderings --------------------------------------


def _selects_modules(job: Mapping[str, Any]) -> bool:
    for step in job.get("steps") or ():
        for command in step.get("commands") or ():
            if _MODULE_SELECTION & set(str(command.get("command", "")).split()):
                return True
    return False


def _rank(entry: Mapping[str, Any], job: Mapping[str, Any], position: int) -> Tuple[Any, ...]:
    """Most relevant first: workflows run on a push or a pull request; jobs whose
    steps are selected by a matrix axis (picking one of them is the mistake the
    sentence below prevents); jobs that run the whole project, not a module
    selection; then file and job order."""
    triggers = set(entry.get("triggers") or ())
    return (
        0 if triggers & {"push", "pull_request"} else 1,
        0 if job.get("axis_selects_steps") else 1,
        1 if _selects_modules(job) else 0,
        str(entry.get("file")),
        position,
    )


def _step_commands(step: Mapping[str, Any]) -> int:
    return int(step.get("commands_total") or len(step.get("commands") or ()))


def _compact_job(entry: Mapping[str, Any], job: Mapping[str, Any]) -> Dict[str, Any]:
    steps = [step for step in job.get("steps") or () if isinstance(step, Mapping)]
    copy: Dict[str, Any] = {
        "file": entry["file"],
        "triggers": list(entry.get("triggers") or ()),
        **{
            key: job[key]
            for key in ("job", "if", "continue_on_error", "axis_selects_steps")
            if key in job
        },
    }
    # Only the axes the kept steps name (and the one that selects the steps).
    named = {step.get("axis") for step in steps[:COMPACT_STEPS]} | {job.get("axis_selects_steps")}
    axes = {
        axis: dict(facts)
        for axis, facts in (job.get("axes") or {}).items()
        if axis in named and isinstance(facts, Mapping)
    }
    if axes:
        copy["axes"] = axes
    kept: List[Dict[str, Any]] = []
    for step in steps[:COMPACT_STEPS]:
        small = {
            key: step[key] for key in ("if", "axis", "shell", "continue_on_error") if key in step
        }
        commands = list(step.get("commands") or ())
        small["commands"] = commands[:COMPACT_COMMANDS]
        if _step_commands(step) > len(small["commands"]):
            small["commands_total"] = _step_commands(step)
        kept.append(small)
    copy["steps"] = kept
    copy["steps_total"] = int(job.get("steps_total") or len(steps))
    copy["commands_total"] = sum(_step_commands(step) for step in steps)
    return copy


def _notes(items: Sequence[str]) -> List[str]:
    return [_cut(item, COMPACT_NOTE_CHARS)[0] for item in items[:COMPACT_NOTES]]


def compact_ci_test_commands(record: Any) -> Optional[Dict[str, Any]]:
    """The bounded, ranked copy the survey facts carry; None when no workflow was found.

    At most 8 jobs, 4 steps of each and 3 commands of each step, every total
    kept; past ``COMPACT_MAX_BYTES`` the last jobs are dropped (and counted).
    """
    if not isinstance(record, Mapping):
        return None
    if "workflow_states" in record and "jobs" in record:
        # Already the compact copy: bounded again, as it may come from elsewhere.
        try:
            return _bounded(json.loads(json.dumps(record, ensure_ascii=False, default=str)))
        except (TypeError, ValueError):
            return None
    workflows = [entry for entry in record.get("workflows") or () if isinstance(entry, Mapping)]
    if not workflows:
        return None
    ranked: List[Tuple[Tuple[Any, ...], Mapping[str, Any], Mapping[str, Any]]] = []
    commands_total = 0
    jobs_total = 0
    with_jobs = 0
    states = {STATE_RECORDED: 0, STATE_NONE_FOUND: 0, STATE_UNREADABLE: 0}
    unreadable: List[str] = []
    not_followed: List[str] = []
    unresolved: List[str] = []
    not_followed_count = 0
    unresolved_count = 0
    actions: List[str] = []
    actions_count = 0
    for entry in workflows:
        state = entry.get("state")
        if state in states:
            states[state] += 1
        if state == STATE_UNREADABLE:
            unreadable.append(f"{entry['file']}: {entry.get('reason') or 'not read'}")
        for note in entry.get("actions_not_read") or ():
            actions.append(f"{entry['file']} {note}")
        actions_count += int(
            entry.get("actions_not_read_total") or len(entry.get("actions_not_read") or ())
        )
        for note in entry.get("not_followed") or ():
            not_followed.append(f"{entry['file']} {note}")
        # The record keeps a few notes per workflow and counts them all.
        not_followed_count += int(
            entry.get("not_followed_total") or len(entry.get("not_followed") or ())
        )
        # A note that is already the workflow's reason is said there, not twice.
        kept = list(entry.get("unresolved") or ())
        notes = [note for note in kept if note != entry.get("reason")]
        unresolved.extend(f"{entry['file']} {note}" for note in notes)
        unresolved_count += len(notes) + max(0, int(entry.get("unresolved_total") or 0) - len(kept))
        jobs = [job for job in entry.get("jobs") or () if isinstance(job, Mapping)]
        if jobs:
            with_jobs += 1
        jobs_total += int(entry.get("jobs_total") or len(jobs))
        for position, job in enumerate(jobs):
            commands_total += sum(
                _step_commands(step) for step in job.get("steps") or () if isinstance(step, Mapping)
            )
            ranked.append((_rank(entry, job, position), entry, job))
    ranked.sort(key=lambda item: item[0])
    if not jobs_total and actions:
        # Nothing is on record: an action from elsewhere may be where the CI
        # builds, so it is named, and "none found" is never said alone.
        not_followed.extend(actions)
        not_followed_count += actions_count
    compact: Dict[str, Any] = {
        "jobs": [_compact_job(entry, job) for _key, entry, job in ranked[:COMPACT_JOBS]],
        "jobs_total": jobs_total,
        "commands_total": commands_total,
        "workflows_with_jobs": with_jobs,
        "workflow_states": states,
    }
    for key, items, count in (
        ("unreadable", unreadable, len(unreadable)),
        ("not_followed", not_followed, not_followed_count),
        ("unresolved", unresolved, unresolved_count),
    ):
        if items:
            compact[key] = _notes(items)
            compact[f"{key}_total"] = max(count, len(items))
    return _bounded(compact)


def _size(compact: Mapping[str, Any]) -> int:
    return len(json.dumps(compact, ensure_ascii=False).encode("utf-8"))


def _fewer_values(job: Dict[str, Any]) -> None:
    for facts in (job.get("axes") or {}).values():
        values = facts.get("values") if isinstance(facts, dict) else None
        if isinstance(values, list) and len(values) > 4:
            facts.setdefault("values_total", len(values))
            facts["values"] = values[:4]


def _one_step(job: Dict[str, Any]) -> None:
    job["steps"] = list(job.get("steps") or ())[:1]
    named = {step.get("axis") for step in job["steps"] if isinstance(step, Mapping)}
    named.add(job.get("axis_selects_steps"))
    axes = {axis: facts for axis, facts in (job.get("axes") or {}).items() if axis in named}
    if axes:
        job["axes"] = axes
    else:
        job.pop("axes", None)


def _one_command(job: Dict[str, Any]) -> None:
    for step in job.get("steps") or ():
        if isinstance(step, dict):
            commands = list(step.get("commands") or ())
            step.setdefault("commands_total", len(commands))
            step["commands"] = commands[:1]


def _bounded(compact: Dict[str, Any]) -> Dict[str, Any]:
    """The compact copy within ``COMPACT_MAX_BYTES``: the last jobs are dropped
    first; then the one job left keeps fewer axis values, one step and one
    command; then the notes keep one each. Every total is kept, so what is
    left out is still counted. A job, a step and a command are each capped, so
    the last stage always fits."""
    jobs = compact.get("jobs")
    if not isinstance(jobs, list):
        compact["jobs"] = jobs = []
    while len(jobs) > 1 and _size(compact) > COMPACT_MAX_BYTES:
        jobs.pop()
    for shrink in (_fewer_values, _one_step, _one_command):
        if _size(compact) <= COMPACT_MAX_BYTES or not jobs or not isinstance(jobs[0], dict):
            break
        shrink(jobs[0])
    if _size(compact) > COMPACT_MAX_BYTES:
        for key in ("unreadable", "not_followed", "unresolved"):
            if isinstance(compact.get(key), list):
                compact[key] = compact[key][:1]
    return compact


PREFIX = "Survey: "
# What the test-entry rendering shows at most, and each command's length there.
ENTRY_JOBS = 2
ENTRY_STEPS = 4
ENTRY_COMMAND_CHARS = 130
ENTRY_GUARD_CHARS = 50
ENTRY_NOTE_CHARS = 100


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _shown_command(command: Mapping[str, Any], limit: int) -> str:
    text = _one_line(command.get("command") or "")
    if command.get("cut") and not text.endswith(CUT_MARK):
        text += CUT_MARK
    text = _cut(text, limit)[0]
    where = command.get("in")
    return f"in {_cut(where, 40)[0]}: {text}" if where else text


def axis_sentence(job: Mapping[str, Any]) -> str:
    """The one sentence for a job whose tested-build steps are selected by one axis."""
    axis = job.get("axis_selects_steps")
    if not axis:
        return ""
    facts = (job.get("axes") or {}).get(axis) or {}
    values = [str(value) for value in facts.get("values") or ()]
    more = int(facts.get("values_total") or len(values)) - len(values)
    shown = ""
    if values:
        shown = f" ({', '.join(values)}{f', and {more} more' if more > 0 else ''})"
    return (
        f"In CI every value of matrix.{axis}{shown} runs, so this job's test run is all of "
        f"its steps guarded by matrix.{axis} together, not any one of them."
    )


def _job_head(job: Mapping[str, Any]) -> str:
    triggers = ", ".join(job.get("triggers") or ()) or "no trigger read"
    head = f"job {_job_name(job.get('job'))} in {_one_line(job.get('file'))} (on {triggers})"
    if job.get("if"):
        head += f", job if {_cut_middle(job['if'], ENTRY_GUARD_CHARS)}"
    if job.get("continue_on_error"):
        head += f", continue-on-error {job['continue_on_error']}"
    return head


def _step_text(step: Mapping[str, Any]) -> str:
    commands = [
        _shown_command(command, ENTRY_COMMAND_CHARS) for command in step.get("commands") or ()
    ]
    more = _step_commands(step) - len(commands)
    body = "; then ".join(commands) + (f"; and {more} more" if more > 0 else "")
    guard = step.get("if")
    if guard:
        body = f"if {_cut_middle(guard, ENTRY_GUARD_CHARS)}: {body}"
    if step.get("shell"):
        body += f" (shell {step['shell']}: not read as a POSIX shell)"
    if step.get("continue_on_error"):
        body += f" (continue-on-error {step['continue_on_error']})"
    return body


def _unread_axes(job: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]) -> List[str]:
    """Why the values of an axis were not read, for the axes the shown steps name."""
    named = {step.get("axis") for step in steps}
    return [
        f"the values of matrix.{axis} were not read: {_cut(facts['unread'], ENTRY_NOTE_CHARS)[0]}"
        for axis, facts in (job.get("axes") or {}).items()
        if axis in named and isinstance(facts, Mapping) and facts.get("unread")
    ]


def render_ci_test_commands_entry(compact: Any) -> List[str]:
    """The test-entry lines: the commands on record with their job and guard,
    most relevant first, capped, and what is not shown. [] when none."""
    if not isinstance(compact, Mapping):
        return []
    jobs = [job for job in compact.get("jobs") or () if isinstance(job, Mapping)]
    lines: List[str] = []
    shown_jobs = 0
    shown_commands = 0
    steps_left = ENTRY_STEPS
    for job in jobs[:ENTRY_JOBS]:
        steps = [step for step in job.get("steps") or () if isinstance(step, Mapping)]
        if not steps or steps_left <= 0:
            break
        taken = steps[:steps_left]
        steps_left -= len(taken)
        shown_jobs += 1
        shown_commands += int(job.get("commands_total") or sum(_step_commands(s) for s in steps))
        lines.append(f"{PREFIX}- {_job_head(job)}:")
        for step in taken:
            lines.append(f"{PREFIX}  {_step_text(step)}")
        hidden = int(job.get("steps_total") or len(steps)) - len(taken)
        if hidden > 0:
            lines.append(f"{PREFIX}  and {_plural(hidden, 'more step', 'more steps')} in this job")
        for text in _unread_axes(job, taken):
            lines.append(f"{PREFIX}  ({text})")
        sentence = axis_sentence(job)
        if sentence:
            lines.append(f"{PREFIX}  {sentence}")
    states = compact.get("workflow_states") or {}
    tail: List[str] = []
    more_jobs = int(compact.get("jobs_total") or 0) - shown_jobs
    more_commands = int(compact.get("commands_total") or 0) - shown_commands
    if more_jobs > 0:
        tail.append(
            f"{_plural(more_jobs, 'more job', 'more jobs')} with "
            f"{_plural(max(more_commands, 0), 'command', 'commands')} on record, not shown"
        )
    for key, what in (
        (
            "unresolved",
            lambda n: f"{_plural(n, 'command or step', 'commands or steps')} could not be read",
        ),
        ("unreadable", lambda n: f"{_plural(n, 'workflow', 'workflows')} could not be read"),
        ("not_followed", lambda n: f"{_plural(n, 'call', 'calls')} not followed"),
    ):
        count = int(compact.get(f"{key}_total") or 0)
        if count:
            named = "; ".join(compact.get(key) or ())
            tail.append(what(count) + (f" ({_cut(named, ENTRY_NOTE_CHARS)[0]})" if named else ""))
    none_found = int(states.get(STATE_NONE_FOUND) or 0)
    if not lines and not tail and not none_found:
        return []
    if not lines:
        # Nothing recorded: say which state each workflow is in, never "none" alone.
        head = f"{PREFIX}CI test commands: none on record"
        if none_found and compact.get("not_followed_total"):
            head += (
                f"; none found in the steps SAG read in "
                f"{_plural(none_found, 'workflow', 'workflows')}"
            )
        elif none_found:
            head += (
                f"; {_plural(none_found, 'workflow was', 'workflows were')} read with none found"
            )
        return [_one_line(head + (f"; {'; '.join(tail)}" if tail else "") + ".")]
    head = (
        f"{PREFIX}CI test commands on record (facts read from the CI files, not a choice of "
        "command), most relevant first:"
    )
    rendered = [head, *lines, *([f"{PREFIX}{'; '.join(tail)}."] if tail else [])]
    # Every line is one line, whatever the files hold.
    return [
        (
            line[: len(PREFIX) + 2] + _one_line(line[len(PREFIX) + 2 :])
            if line.startswith(PREFIX + "  ")
            else _one_line(line)
        )
        for line in rendered
    ]


def render_ci_test_commands_survey_line(compact: Any) -> str:
    """The analyze brief's one line about the CI's test commands, or ""."""
    if not isinstance(compact, Mapping):
        return ""
    states = compact.get("workflow_states") or {}
    jobs_total = int(compact.get("jobs_total") or 0)
    unreadable = int(compact.get("unreadable_total") or states.get(STATE_UNREADABLE) or 0)
    none_found = int(states.get(STATE_NONE_FOUND) or 0)
    not_followed = int(compact.get("not_followed_total") or 0)
    unresolved = int(compact.get("unresolved_total") or 0)
    parts: List[str] = []
    if jobs_total:
        with_jobs = int(compact.get("workflows_with_jobs") or states.get(STATE_RECORDED) or 0)
        commands = _plural(int(compact.get("commands_total") or 0), "command", "commands")
        parts.append(
            f"CI test commands on record: {commands} "
            f"in {_plural(jobs_total, 'job', 'jobs')} of "
            f"{_plural(with_jobs, 'workflow', 'workflows')}"
        )
    elif none_found and not unreadable and not not_followed:
        parts.append(
            f"CI test commands: none found in {_plural(none_found, 'workflow', 'workflows')}"
        )
    elif none_found and not unreadable:
        parts.append(
            f"CI test commands: none found in the steps SAG read in "
            f"{_plural(none_found, 'workflow', 'workflows')}"
        )
    elif none_found or unreadable or not_followed:
        parts.append("CI test commands: none on record")
    if unresolved:
        parts.append(
            f"{_plural(unresolved, 'command or step', 'commands or steps')} could not be read"
        )
    if unreadable:
        parts.append(f"{_plural(unreadable, 'workflow', 'workflows')} could not be read")
    if not_followed:
        parts.append(
            f"{_plural(not_followed, 'call', 'calls')} to reusable workflows or actions not "
            "followed, so commands there are not on record"
        )
    jobs = [job for job in compact.get("jobs") or () if isinstance(job, Mapping)]
    top = jobs[0] if jobs_total and jobs else {}
    axis = top.get("axis_selects_steps")
    if axis:
        # Only the most relevant job is named, with its trigger; it comes after
        # the counts, so the brief's length cap never takes those away.
        count = sum(1 for step in top.get("steps") or () if step.get("axis") == axis)
        count = max(count, 2)
        triggers = ", ".join(top.get("triggers") or ()) or "no trigger read"
        parts.append(
            f"job {_job_name(top.get('job'))} in {_one_line(top.get('file'))} (on {triggers}) "
            f"runs {count} steps selected by matrix.{axis}, and in CI every value runs, so "
            "its test run is all of them together"
        )
    return _one_line(PREFIX + "; ".join(parts)) if parts else ""


__all__ = [
    "STATE_NONE_FOUND",
    "STATE_RECORDED",
    "STATE_UNREADABLE",
    "axis_sentence",
    "ci_launcher_families",
    "compact_ci_test_commands",
    "normalize_ci_directory",
    "read_ci_test_commands",
    "render_ci_test_commands_entry",
    "render_ci_test_commands_survey_line",
]
