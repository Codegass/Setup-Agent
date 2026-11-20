"""The commands a repository's CI workflows run their tested builds with.

A pure reader beside ``ci_java_versions``: it takes the same repository-relative
paths and texts the survey fetched for the CI JDK facts and returns a record.
It runs nothing and reads nothing itself.

What it records, per GitHub Actions workflow file:

- how the workflow is triggered (``on:``): push, pull_request, schedule,
  workflow_dispatch, or other;
- for each job that has a step running a tested build (``runs_tested_build``):
  the job id, the job's own ``if:``, and each of its steps that launches the
  build tool with a goal or task that reaches the tests. For each such step,
  the command segments that launch the build tool, as written (capped, with a
  mark when cut), and the step's own ``if:`` as written (capped). When that
  ``if:`` or the job's ``if:`` names a matrix axis of the job, the axis and its
  values (the list, plus ``include``, minus ``exclude``), or why the values
  could not be read. A step whose command carries an option that switches the
  tests off is listed too, as written, when its job runs a tested build: a
  project's POM can read such an option its own way, so whether its tests run
  is not decided here.
- one of three states: ``recorded`` (commands recorded), ``none_found`` (read,
  and no tested-build command in it), ``unreadable`` (not parsed, too large,
  not a workflow, or only parts SAG does not resolve, such as a command that is
  a ``${{ }}`` expression). ``unreadable`` never reads as ``none_found``.
- what it does not follow: reusable workflows a job calls (``uses:`` on the
  job), and local composite actions it cannot read (a missing file, or one
  called from inside another action). Local composite actions it can read are
  followed one level, as the JDK reader follows them.

It makes no claim about which command is "the" CI command. A record names no
project, workflow, axis or property of its own: everything in it is read from
the files.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .ci_java_versions import (
    _ACTION_RE,
    _CODE_SCANNING_ACTIONS,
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
MAX_JOBS_PER_WORKFLOW = 40
MAX_STEPS_PER_JOB = 12
MAX_COMMANDS_PER_STEP = 6
MAX_AXIS_VALUES = 16
MAX_NOTES_PER_WORKFLOW = 8
# What the compact copy on the survey facts keeps.
COMPACT_JOBS = 8
COMPACT_NOTES = 5

TRIGGER_ORDER = ("push", "pull_request", "schedule", "workflow_dispatch", "other")
_PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})
_MATRIX_AXIS_RE = re.compile(r"\bmatrix\.([A-Za-z_][\w-]*)")
_MODULE_SELECTION = frozenset({"-pl", "--projects", "-p", "--project-dir"})
CUT_MARK = " …"


def _cut(text: str, limit: int) -> Tuple[str, bool]:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text, False
    return text[: limit - len(CUT_MARK)].rstrip() + CUT_MARK, True


def _scalar(value: Any) -> bool:
    """A matrix value that can be shown: text, a number or a boolean."""
    return isinstance(value, (str, int, float, bool))


def _value_text(value: Any) -> str:
    """A matrix value as the workflow writes it (`true`, not `True`)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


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


def _axis_values(matrix: Any, axis: str) -> Tuple[Optional[List[Any]], Optional[str]]:
    """Every value one matrix axis takes: the list, plus include, minus exclude.

    Unlike the JDK reader, an ``experimental`` include entry counts: it runs.
    """
    if not isinstance(matrix, dict):
        return None, "the matrix is not a literal mapping"
    base = matrix.get(axis)
    values: List[Any] = []
    if isinstance(base, list):
        values.extend(value for value in base if _scalar(value))
    elif base is not None:
        return None, f"the axis {axis} is not a literal list"
    include = matrix.get("include")
    if include is not None and not isinstance(include, list):
        return None, "the matrix include is not a literal list"
    for entry in include or []:
        if isinstance(entry, dict) and axis in entry and _scalar(entry[axis]):
            if entry[axis] not in values:
                values.append(entry[axis])
    exclude = matrix.get("exclude")
    if exclude is not None and not isinstance(exclude, list):
        return None, "the matrix exclude is not a literal list"
    for entry in exclude or []:
        # Only an entry that names this axis alone removes a value from every
        # combination; one naming other axes too removes some combinations.
        if isinstance(entry, dict) and set(entry) == {axis} and _scalar(entry[axis]):
            values = [value for value in values if value != entry[axis]]
    if not values:
        return None, f"the matrix gives no values for {axis}"
    return values, None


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


def _raw_segments(script: str) -> List[Tuple[str, List[str]]]:
    """Each shell command of a ``run:`` script: (its text as written, its words)."""
    text = re.sub(r"\\\r?\n", " ", script)
    expressions: List[str] = []

    def hide(match: "re.Match[str]") -> str:
        expressions.append(match.group(0))
        return f"\x00{len(expressions) - 1}\x00"

    masked = re.sub(r"\$\{\{.*?\}\}", hide, text)
    segments: List[Tuple[str, List[str]]] = []
    for line in masked.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for piece in re.split(r"&&|\|\||;|\|", line):
            piece = piece.strip()
            if not piece:
                continue
            raw = re.sub("\x00(\\d+)\x00", lambda found: expressions[int(found.group(1))], piece)
            words = _command_segments(raw)
            if words:
                segments.append((" ".join(raw.split()), words[0]))
    return segments


# A command whose first word is a `${{ }}` expression (after any assignments):
# what it runs is decided when the workflow runs, not in the file.
_EXPRESSION_COMMAND_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*\$\{\{")


def _command_is_expression(raw: str) -> bool:
    return bool(_EXPRESSION_COMMAND_RE.match(raw))


def _guard(text: Any) -> Optional[str]:
    if text is None:
        return None
    return _cut(_value_text(text), MAX_GUARD_CHARS)[0]


class _Notes:
    def __init__(self) -> None:
        self.not_followed: List[str] = []
        self.unresolved: List[str] = []

    @staticmethod
    def _add(target: List[str], text: str) -> None:
        if text not in target:
            target.append(text)


def _expanded_steps(
    steps: Sequence[Any], actions: Mapping[str, Any], job_id: str, notes: _Notes
) -> List[Tuple[Dict[Any, Any], Dict[Any, Any], Any]]:
    """(step, its env, its guard text) with local composite actions written in, one level."""
    expanded: List[Tuple[Dict[Any, Any], Dict[Any, Any], Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        local = _local_action_name(step.get("uses"))
        if local is None:
            expanded.append((step, _mapping(step.get("env")), step.get("if")))
            continue
        if local not in actions:
            notes._add(notes.not_followed, f"job {job_id}: local action {local} (not read)")
            continue
        runs = _mapping(_mapping(actions[local]).get("runs"))
        inner_steps = runs.get("steps")
        if not isinstance(inner_steps, list):
            continue
        for inner in inner_steps[:MAX_STEPS_PER_JOB * 4]:
            if not isinstance(inner, dict):
                continue
            nested = _local_action_name(inner.get("uses"))
            if nested is not None:
                notes._add(
                    notes.not_followed,
                    f"job {job_id}: local action {nested}, called from action {local}",
                )
                continue
            guards = [text for text in (step.get("if"), inner.get("if")) if text is not None]
            guard = " and ".join(f"({text})" for text in guards) if len(guards) > 1 else (
                guards[0] if guards else None
            )
            expanded.append(
                (inner, {**_mapping(step.get("env")), **_mapping(inner.get("env"))}, guard)
            )
    return expanded


def _read_job(
    job_id: str,
    job: Mapping[Any, Any],
    workflow_env: Mapping[Any, Any],
    actions: Mapping[str, Any],
    notes: _Notes,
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
    if any(
        isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].strip().lower().startswith(_CODE_SCANNING_ACTIONS)
        for step in raw_steps
    ):
        return None  # A code-scanning job builds to analyse, not to test.
    matrix = _mapping(job.get("strategy")).get("matrix")
    job_env = _mapping(job.get("env"))
    job_guard = job.get("if")
    tested = False
    steps: List[Dict[str, Any]] = []
    steps_total = 0
    for step, step_env, guard in _expanded_steps(raw_steps, actions, job_id, notes):
        script = step.get("run")
        if script is None:
            continue
        if not isinstance(script, str):
            notes._add(notes.unresolved, f"job {job_id}: a run command is not literal text")
            continue
        env = {**workflow_env, **job_env, **step_env}
        if runs_tested_build(script, env):
            tested = True
        commands: List[Dict[str, Any]] = []
        reaches = False
        for raw, words in _raw_segments(script):
            if _command_is_expression(raw):
                notes._add(
                    notes.unresolved,
                    f"job {job_id}: a command is an expression SAG does not resolve "
                    f"({_cut(raw, 60)[0]})",
                )
                continue
            build = _segment_build(words)
            if build is None:
                continue
            tool, args = build
            reaches = reaches or _reaches_tests(tool, args)
            text, cut = _cut(raw, MAX_COMMAND_CHARS)
            commands.append({"command": text, **({"cut": True} if cut else {})})
        if not reaches:
            continue
        steps_total += 1
        if len(steps) >= MAX_STEPS_PER_JOB:
            continue
        record: Dict[str, Any] = {"commands": commands[:MAX_COMMANDS_PER_STEP]}
        if len(commands) > MAX_COMMANDS_PER_STEP:
            record["commands_total"] = len(commands)
        guard_text = _guard(guard)
        if guard_text:
            record["if"] = guard_text
        axes = _MATRIX_AXIS_RE.findall(" ".join(str(text) for text in (guard, job_guard) if text))
        if axes:
            axis = axes[0]
            record["axis"] = axis
            values, why = _axis_values(matrix, axis)
            if values is None:
                record["axis_values_unread"] = why
            else:
                record["axis_values"] = [
                    _cut(_value_text(value), 60)[0] for value in values[:MAX_AXIS_VALUES]
                ]
                if len(values) > MAX_AXIS_VALUES:
                    record["axis_values_total"] = len(values)
        steps.append(record)
    if not tested or not steps:
        return None
    job_record: Dict[str, Any] = {"job": job_id, "steps": steps}
    if steps_total > len(steps):
        job_record["steps_total"] = steps_total
    job_guard_text = _guard(job_guard)
    if job_guard_text:
        job_record["if"] = job_guard_text
    by_axis: Dict[str, int] = {}
    for record in steps:
        if record.get("axis"):
            by_axis[record["axis"]] = by_axis.get(record["axis"], 0) + 1
    selecting = [axis for axis, count in by_axis.items() if count >= 2]
    if selecting:
        job_record["axis_selects_steps"] = selecting[0]
    return job_record


def _read_workflow(path: str, document: Any, actions: Mapping[str, Any]) -> Dict[str, Any]:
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
    workflow_env = _mapping(document.get("env"))
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        job_record = _read_job(str(job_id), job, workflow_env, actions, notes)
        if job_record is None:
            continue
        jobs_total += 1
        if len(recorded) < MAX_JOBS_PER_WORKFLOW:
            recorded.append(job_record)
    if recorded:
        entry.update(state=STATE_RECORDED, jobs=recorded)
        if jobs_total > len(recorded):
            entry["jobs_total"] = jobs_total
    elif notes.unresolved:
        entry.update(state=STATE_UNREADABLE, reason=notes.unresolved[0])
    else:
        entry["state"] = STATE_NONE_FOUND
    for key in ("not_followed", "unresolved"):
        items = getattr(notes, key)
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
        for path, document, why in documents:
            if path in seen:
                continue
            seen.add(path)
            if why is not None:
                workflows.append({"file": path, "state": STATE_UNREADABLE, "reason": why})
                continue
            try:
                workflows.append(_read_workflow(path, document, actions))
            except Exception as exc:  # one odd file never hides the others
                workflows.append(
                    {
                        "file": path,
                        "state": STATE_UNREADABLE,
                        "reason": f"it could not be read as a workflow ({type(exc).__name__})",
                    }
                )
    except Exception as exc:  # pragma: no cover - the reader never raises
        return {"workflows": workflows, "error": f"the CI files could not be read ({type(exc).__name__})"}
    workflows.sort(key=lambda entry: entry["file"])
    return {"workflows": workflows}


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


def compact_ci_test_commands(record: Any) -> Optional[Dict[str, Any]]:
    """The bounded, ranked copy the survey facts carry; None when no workflow was found."""
    if not isinstance(record, Mapping):
        return None
    if "workflow_states" in record and "jobs" in record:
        return dict(record)  # Already the compact copy.
    workflows = [entry for entry in record.get("workflows") or () if isinstance(entry, Mapping)]
    if not workflows:
        return None
    ranked: List[Tuple[Tuple[Any, ...], Dict[str, Any]]] = []
    commands_total = 0
    jobs_total = 0
    states = {STATE_RECORDED: 0, STATE_NONE_FOUND: 0, STATE_UNREADABLE: 0}
    unreadable: List[str] = []
    not_followed: List[str] = []
    for entry in workflows:
        state = entry.get("state")
        if state in states:
            states[state] += 1
        if state == STATE_UNREADABLE:
            unreadable.append(f"{entry['file']}: {entry.get('reason') or 'not read'}")
        for note in entry.get("not_followed") or ():
            not_followed.append(f"{entry['file']} {note}")
        jobs = entry.get("jobs") or ()
        jobs_total += int(entry.get("jobs_total") or len(jobs))
        for position, job in enumerate(jobs):
            commands_total += sum(
                int(step.get("commands_total") or len(step.get("commands") or ()))
                for step in job.get("steps") or ()
            )
            ranked.append(
                (
                    _rank(entry, job, position),
                    {"file": entry["file"], "triggers": list(entry.get("triggers") or ()), **job},
                )
            )
    ranked.sort(key=lambda item: item[0])
    compact: Dict[str, Any] = {
        "jobs": [job for _key, job in ranked[:COMPACT_JOBS]],
        "jobs_total": jobs_total,
        "commands_total": commands_total,
        "workflow_states": states,
    }
    if unreadable:
        compact["unreadable"] = unreadable[:COMPACT_NOTES]
        compact["unreadable_total"] = len(unreadable)
    if not_followed:
        compact["not_followed"] = not_followed[:COMPACT_NOTES]
        compact["not_followed_total"] = len(not_followed)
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
    text = str(command.get("command") or "")
    if command.get("cut") and not text.endswith(CUT_MARK):
        text += CUT_MARK
    return _cut(text, limit)[0]


def axis_sentence(job: Mapping[str, Any]) -> str:
    """The one sentence for a job whose tested-build steps are selected by one axis."""
    axis = job.get("axis_selects_steps")
    if not axis:
        return ""
    values: List[str] = []
    for step in job.get("steps") or ():
        if step.get("axis") == axis:
            values = list(step.get("axis_values") or ())
            if values:
                break
    shown = f" ({', '.join(values)})" if values else ""
    return (
        f"In CI every value of matrix.{axis}{shown} runs, so this job's test run is all of "
        f"its steps guarded by matrix.{axis} together, not any one of them."
    )


def _job_head(job: Mapping[str, Any]) -> str:
    triggers = ", ".join(job.get("triggers") or ()) or "no trigger read"
    head = f"job {job.get('job')} in {job.get('file')} (on {triggers})"
    if job.get("if"):
        head += f", job if {_cut(str(job['if']), ENTRY_GUARD_CHARS)[0]}"
    return head


def _step_text(step: Mapping[str, Any]) -> str:
    commands = [_shown_command(command, ENTRY_COMMAND_CHARS) for command in step.get("commands") or ()]
    more = int(step.get("commands_total") or len(commands)) - len(commands)
    body = "; then ".join(commands) + (f"; and {more} more" if more > 0 else "")
    guard = step.get("if")
    if guard:
        body = f"if {_cut(str(guard), ENTRY_GUARD_CHARS)[0]}: {body}"
    if step.get("axis") and step.get("axis_values_unread"):
        body += f" (values of matrix.{step['axis']} not read: {step['axis_values_unread']})"
    return body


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
        lines.append(f"{PREFIX}- {_job_head(job)}:")
        for step in taken:
            lines.append(f"{PREFIX}  {_step_text(step)}")
            shown_commands += len(step.get("commands") or ())
        hidden = int(job.get("steps_total") or len(steps)) - len(taken)
        if hidden > 0:
            lines.append(f"{PREFIX}  and {_plural(hidden, 'more step', 'more steps')} in this job")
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
    unreadable = int(compact.get("unreadable_total") or 0)
    if unreadable:
        named = "; ".join(compact.get("unreadable") or ())
        tail.append(
            f"{_plural(unreadable, 'workflow', 'workflows')} could not be read"
            + (f" ({_cut(named, ENTRY_NOTE_CHARS)[0]})" if named else "")
        )
    not_followed = int(compact.get("not_followed_total") or 0)
    if not_followed:
        tail.append(
            f"{_plural(not_followed, 'call', 'calls')} not followed"
            f" ({_cut('; '.join(compact.get('not_followed') or ()), ENTRY_NOTE_CHARS)[0]})"
        )
    none_found = int(states.get(STATE_NONE_FOUND) or 0)
    if not lines and not tail and not none_found:
        return []
    if not lines:
        # Nothing recorded: say which state each workflow is in, never "none" alone.
        head = f"{PREFIX}CI test commands: none on record"
        if none_found:
            head += f"; {_plural(none_found, 'workflow was', 'workflows were')} read with none found"
        return [head + (f"; {'; '.join(tail)}" if tail else "") + "."]
    head = (
        f"{PREFIX}CI test commands on record (facts read from the CI files, not a choice of "
        "command), most relevant first:"
    )
    return [head, *lines, *([f"{PREFIX}{'; '.join(tail)}."] if tail else [])]


def render_ci_test_commands_survey_line(compact: Any) -> str:
    """The analyze brief's one line about the CI's test commands, or ""."""
    if not isinstance(compact, Mapping):
        return ""
    states = compact.get("workflow_states") or {}
    recorded = int(states.get(STATE_RECORDED) or 0)
    unreadable = int(compact.get("unreadable_total") or states.get(STATE_UNREADABLE) or 0)
    none_found = int(states.get(STATE_NONE_FOUND) or 0)
    parts: List[str] = []
    if recorded:
        parts.append(
            f"CI test commands on record: {_plural(int(compact.get('commands_total') or 0), 'command', 'commands')} "
            f"in {_plural(int(compact.get('jobs_total') or 0), 'job', 'jobs')} of "
            f"{_plural(recorded, 'workflow', 'workflows')}"
        )
        for job in compact.get("jobs") or ():
            if isinstance(job, Mapping) and job.get("axis_selects_steps"):
                count = sum(
                    1 for step in job.get("steps") or () if step.get("axis") == job["axis_selects_steps"]
                )
                parts.append(
                    f"job {job.get('job')} in {job.get('file')} runs {count} steps selected by "
                    f"matrix.{job['axis_selects_steps']}, and in CI every value runs, so its test "
                    "run is all of them together"
                )
                break
    elif none_found and not unreadable:
        parts.append(f"CI test commands: none found in {_plural(none_found, 'workflow', 'workflows')}")
    elif none_found or unreadable:
        parts.append("CI test commands: none on record")
    if unreadable:
        parts.append(f"{_plural(unreadable, 'workflow', 'workflows')} could not be read")
    return (PREFIX + "; ".join(parts)) if parts else ""


__all__ = [
    "STATE_NONE_FOUND",
    "STATE_RECORDED",
    "STATE_UNREADABLE",
    "axis_sentence",
    "compact_ci_test_commands",
    "read_ci_test_commands",
    "render_ci_test_commands_entry",
    "render_ci_test_commands_survey_line",
]
