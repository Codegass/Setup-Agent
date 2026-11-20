"""The survey facts as a few lines of the analyze brief.

The harness survey runs at analyze entry and records a compact ``survey_facts``
dict on the trunk's ``environment_summary``. This module renders that dict as
deterministic lines, each prefixed ``Survey: `` so the bounded phase contract
can keep them when it has to drop lines. It reads nothing and runs nothing:
the lines restate what the survey already observed, so the model need not
re-read the build file, README and CI configuration to learn the same facts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, List

from sag.tools.internal.java_hold import java_line_sentence
from sag.tools.internal.java_versions import JAVA_CHOICE_BASIS_TEXT

SURVEY_LINE_PREFIX = "Survey: "
MAX_SURVEY_BRIEF_CHARS = 900
# The analyze answer's fact-sheet metadata key for what builds run on now. The
# `project` facade adds it from the hold's state; the engine renders it at the
# end of the fact sheet's java line (the fact sheet itself states facts only).
JAVA_HOLD_SENTENCE_KEY = "java_hold_sentence"

_CLOSING_LINE = (
    "Survey: these are observed facts recorded by the harness, not a plan or a runner choice."
)
# With a JDK choice the java line is not only an observation: builds run on
# that JDK (`java_hold`), and the closing line says so.
_CHOICE_CLOSING_LINE = (
    "Survey: apart from the java version to use, these are observed facts recorded by the "
    "harness, not a plan or a runner choice."
)
# Per-line cap so one long fact cannot crowd every later line out of the budget.
_LINE_CAP = 300
# A fact line cut below this length says too little to be worth keeping.
_MIN_CUT_LINE = 40
# Line positions (structure, java, tests, dependencies, commands) in the order
# the 900-character budget is spent.
_BUDGET_ORDER = (0, 1, 2, 4, 3)

_SHAPE_TEXT = {
    "single_module": "single module",
    "healthy_reactor": "multi-module root",
    "pathological_aggregator": "the project root only aggregates modules",
}


def _text(value: Any, limit: int = 256) -> str:
    """One-line, bounded text for a fact value (newlines never open a line)."""
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _has(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (Mapping, list, tuple)):
        return bool(value)
    return True


def _items(value: Any, *, first: int, limit: int) -> List[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [_text(item, limit) for item in list(value)[:first] if _has(item)]


def _total(facts: Mapping[str, Any], key: str, shown: int) -> int:
    total = facts.get(f"{key}_total")
    if isinstance(total, int) and not isinstance(total, bool) and total >= shown:
        return total
    raw = facts.get(key)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return max(len(raw), shown)
    return shown


def _listed(names: List[str], total: int) -> str:
    return ", ".join(names) + (", …" if total > len(names) else "")


def _structure_line(facts: Mapping[str, Any]) -> str:
    parts = []
    if _has(facts.get("project_type")):
        parts.append(f"project type {_text(facts['project_type'], 60)}")
    if _has(facts.get("build_system")):
        build = f"build system {_text(facts['build_system'], 60)}"
        build_root = facts.get("build_root")
        if _has(build_root):
            build += f" at {_text(build_root, 160)}"
        shape = _SHAPE_TEXT.get(str(facts.get("root_shape") or ""))
        if shape is None and isinstance(facts.get("is_multi_module"), bool):
            shape = "multi-module" if facts["is_multi_module"] else "single module"
        modules = _items(facts.get("modules"), first=8, limit=40)
        structure = [shape] if shape else []
        if modules:
            total = _total(facts, "modules", len(modules))
            structure.append(f"{total} modules: {_listed(modules, total)}")
        if structure:
            build += f" ({'; '.join(structure)})"
        parts.append(build)
        test_root = facts.get("test_root")
        if _has(test_root) and str(test_root).rstrip("/") != str(build_root or "").rstrip("/"):
            parts.append(f"tests at {_text(test_root, 160)}")
    files = _items(facts.get("existing_files"), first=16, limit=40)
    if files:
        parts.append(f"files found: {', '.join(files)}")
    return "; ".join(parts)


def _ci_part(facts: Mapping[str, Any]) -> str:
    versions = _items(facts.get("ci_java_versions"), first=8, limit=12)
    if not versions:
        return ""
    files = _items(facts.get("ci_java_version_files"), first=3, limit=100)
    return f"CI builds on {', '.join(versions)}" + (f" in {', '.join(files)}" if files else "")


def has_java_choice(facts: Mapping[str, Any]) -> bool:
    """Whether the facts carry the Maven survey's JDK choice (a major and its basis)."""
    return _has(facts.get("java_version")) and _has(facts.get("java_version_basis"))


def holds_java_choice(facts: Mapping[str, Any]) -> bool:
    """Whether builds are held on the facts' JDK choice: a choice the survey
    did not record as one the pre-flight leaves unheld (``java_choice_held``)."""
    return has_java_choice(facts) and facts.get("java_choice_held") is not False


def render_java_choice(
    facts: Mapping[str, Any],
    *,
    released: Any = False,
    task_major: Any = None,
    with_hold: bool = True,
) -> str:
    """One line: the JDK to use and why, with what the CI and the build files say.

    The Maven survey records a choice basis and the declared range; a fact set
    without them (Gradle, or an older survey) keeps the build-config number and
    adds the CI's JDKs when known. With a choice, the line ends with what will
    happen: builds run on it until a build on it has failed (``released``: the
    hold has ended, "build" or "install" saying how, so a JDK the model
    provisions is kept). A bound pinned task's launcher JDK (``task_major``)
    is the one builds run on; several (a tuple) hold nothing. ``with_hold``
    False leaves the sentence out, for a caller that adds it from the hold's
    state (`hold_sentence`).
    """
    body = _java_choice_body(facts)
    if not with_hold:
        return body
    sentence = hold_sentence(facts, released=released, task_major=task_major)
    return f"{body}. {sentence}" if body and sentence else body


# What `describe_declared_java` says when no range bounds the JDK.
_NO_RANGE_WORDS = frozenset(
    {"a Java range SAG cannot read", "Java bounds that contradict each other", "no Java version"}
)


def hold_sentence(
    facts: Mapping[str, Any], *, released: Any = False, task_major: Any = None
) -> str:
    """The java line's closing sentence: what builds run on ("" without a
    choice, and "" for a choice the pre-flight does not hold unless a pinned
    task's JDK is named)."""
    if not has_java_choice(facts):
        return ""
    if not task_major and not holds_java_choice(facts):
        return ""
    declared = facts.get("java_declared")
    # The line already names the range; the release sentence refers to it.
    in_range = (
        ""
        if _has(declared)
        and str(declared) not in _NO_RANGE_WORDS
        and not facts.get("java_unresolved")
        else None
    )
    return java_line_sentence(
        _text(facts["java_version"], 40),
        released_now=released,
        task_major=task_major,
        declared=in_range,
    )


def _java_choice_body(facts: Mapping[str, Any]) -> str:
    ci = _ci_part(facts)
    if not (_has(facts.get("java_version_basis")) or _has(facts.get("java_declared"))):
        if not _has(facts.get("java_version")):
            return ci
        java = f"java version in build config: {_text(facts['java_version'], 40)}"
        meta = []
        if _has(facts.get("java_version_source")):
            meta.append(f"source {_text(facts['java_version_source'], 40)}")
        enforced = facts.get("java_version_enforced")
        if isinstance(enforced, bool):
            meta.append(f"enforced: {'yes' if enforced else 'no'}")
        if meta:
            java += f" ({'; '.join(meta)})"
        return java + (f"; {ci}" if ci else "")
    declared = _text(facts.get("java_declared") or "", 80)
    if not declared or declared == "no Java version":
        build = "the build config declares no Java version"
    else:
        build = f"build config declares {declared}"
        if _has(facts.get("java_version_source")):
            build += f" (source {_text(facts['java_version_source'], 40)})"
        enforced = facts.get("java_version_enforced")
        if isinstance(enforced, bool):
            build += f", enforced: {'yes' if enforced else 'no'}"
    unresolved = _items(facts.get("java_unresolved"), first=3, limit=80)
    basis = facts.get("java_version_basis")
    ci_shown = False
    parts: List[str] = []
    if _has(facts.get("java_version")) and _has(basis):
        head = f"java version to use: {_text(facts['java_version'], 40)}"
        reason = JAVA_CHOICE_BASIS_TEXT.get(str(basis), _text(basis, 60))
        if basis == "version-file" and _has(facts.get("java_version_file")):
            reason = f"the version {_text(facts['java_version_file'], 40)} names"
        parts.append(reason)
        if basis == "ci-workflow" and ci:
            parts.append(ci)
            ci_shown = True
    else:
        head = "java version to use: none chosen"
    parts.append(build)
    if unresolved:
        parts.append(f"unresolved declarations: {', '.join(unresolved)}")
    if not ci_shown:
        parts.append(ci or "the CI configuration names no JDK")
    return f"{head} ({'; '.join(parts)})"


def render_java_survey_line(
    facts: Mapping[str, Any],
    *,
    released: Any = False,
    task_major: Any = None,
    limit: Any = None,
) -> str:
    """The java line as one ``Survey:`` line; "" when the facts name no JDK.

    The facts are cut at 300 characters like every survey line; the sentence
    saying what builds run on follows them whole. With ``limit`` the whole
    line fits in that many characters, the facts cut first ("" when even the
    sentence does not fit with a useful part of them).
    """
    body = _java_line(facts)
    if not body:
        return ""
    sentence = hold_sentence(facts, released=released, task_major=task_major)
    room = _LINE_CAP if limit is None else int(limit)
    if sentence:
        room = min(_LINE_CAP, room - len(sentence) - 2) if limit is not None else _LINE_CAP
        if room < _MIN_CUT_LINE:
            return ""
        return f"{_cut(SURVEY_LINE_PREFIX + body, room)}. {sentence}"
    if room < _MIN_CUT_LINE:
        return ""
    return _cut(SURVEY_LINE_PREFIX + body, room)


def _java_line(facts: Mapping[str, Any]) -> str:
    parts = []
    choice = _java_choice_body(facts)
    if choice:
        parts.append(choice)
    documentation = facts.get("documentation")
    if isinstance(documentation, Mapping) and _has(documentation.get("java_version_requirement")):
        requirement = _text(documentation["java_version_requirement"], 60)
        if not requirement.lower().startswith(("java", "jdk")):
            requirement = f"Java {requirement}"
        parts.append(f"documented requirement: {requirement}")
    return "; ".join(parts)


def _test_line(facts: Mapping[str, Any]) -> str:
    parts = []
    if _has(facts.get("test_framework")):
        parts.append(f"test framework {_text(facts['test_framework'], 60)}")
    count = facts.get("static_test_count")
    if not _has(count):
        count = facts.get("method_count")
    repeated = facts.get("parameterized") is True
    if _has(count):
        counted = f"{_text(count, 20)} test method annotations"
        if repeated:
            counted += " (parameterized tests run more than once)"
        parts.append(counted)
    elif repeated:
        parts.append("parameterized tests run more than once")
    return "; ".join(parts)


def _dependency_line(facts: Mapping[str, Any]) -> str:
    dependencies = _items(facts.get("dependencies"), first=5, limit=60)
    if not dependencies:
        return ""
    total = _total(facts, "dependencies", len(dependencies))
    return f"dependencies {total} ({_listed(dependencies, total)})"


def _command_line(facts: Mapping[str, Any]) -> str:
    documentation = facts.get("documentation")
    if not isinstance(documentation, Mapping):
        return ""
    parts = []
    for key, label in (("build_commands", "build"), ("test_commands", "test")):
        commands = _items(documentation.get(key), first=3, limit=120)
        if commands:
            parts.append(f"documented {label} commands: {', '.join(commands)}")
    return "; ".join(parts)


def _ci_command_line(facts: Mapping[str, Any]) -> str:
    """The CI's tested-build commands in one line: counts, and a job whose steps
    a matrix axis selects (see `ci_test_commands`)."""
    from sag.tools.internal.ci_test_commands import render_ci_test_commands_survey_line

    line = render_ci_test_commands_survey_line(facts.get("ci_test_commands"))
    return line[len(SURVEY_LINE_PREFIX) :] if line.startswith(SURVEY_LINE_PREFIX) else line


def render_ci_test_command_entry_lines(facts: Any) -> List[str]:
    """The CI's tested-build commands as the test entry lists them, or []."""
    from sag.tools.internal.ci_test_commands import render_ci_test_commands_entry

    if not isinstance(facts, Mapping):
        return []
    return render_ci_test_commands_entry(facts.get("ci_test_commands"))


def render_test_command_survey_line(facts: Any) -> str:
    """The survey's documented test commands as one ``Survey:`` line, or ""."""
    if not isinstance(facts, Mapping):
        return ""
    documentation = facts.get("documentation")
    if not isinstance(documentation, Mapping):
        return ""
    commands = _items(documentation.get("test_commands"), first=3, limit=120)
    if not commands:
        return ""
    return _cut(f"{SURVEY_LINE_PREFIX}documented test commands: {', '.join(commands)}", _LINE_CAP)


def _cut(line: str, limit: int) -> str:
    return line if len(line) <= limit else line[: limit - 1] + "…"


def render_survey_brief(
    environment_summary: Any,
    *,
    released: Any = False,
    task_major: Any = None,
    ci_commands: bool = True,
) -> List[str]:
    """The survey facts as ``Survey: `` lines, at most 900 characters in all.

    Returns ``[]`` when the trunk carries no ``survey_facts``. A line whose
    facts are missing is left out; lines that do not fit are cut at the end
    (with ``…``) or dropped, so the closing line always survives. The java
    line says what builds run on (see `render_java_choice`); the closing line
    then excepts it. The CI's test commands line comes after the fact lines,
    with 300 characters of its own beside the 900, so it never crowds them out;
    ``ci_commands`` False leaves it out (a pinned task is then the only
    authority on the command).
    """
    if not isinstance(environment_summary, Mapping):
        return []
    facts = environment_summary.get("survey_facts")
    if not isinstance(facts, Mapping) or not facts:
        return []
    renders = (_structure_line, _java_line, _test_line, _dependency_line, _command_line)
    fact_lines = {
        position: _cut(SURVEY_LINE_PREFIX + body, _LINE_CAP)
        for position, body in enumerate(render(facts) for render in renders)
        if body
    }
    if not fact_lines:
        return []
    if 1 in fact_lines:
        fact_lines[1] = render_java_survey_line(facts, released=released, task_major=task_major)
    closing = _CHOICE_CLOSING_LINE if has_java_choice(facts) else _CLOSING_LINE
    # The budget is spent in order of use to the model (documented commands
    # before the dependency sample); the lines are printed in their own order.
    used = len(closing)
    kept = {}
    for position in sorted(fact_lines, key=_BUDGET_ORDER.index):
        line = fact_lines[position]
        room = MAX_SURVEY_BRIEF_CHARS - used - 1
        if len(line) > room:
            if room < _MIN_CUT_LINE:
                continue
            if position == 1:
                # The java line keeps its closing sentence whole.
                line = render_java_survey_line(
                    facts, released=released, task_major=task_major, limit=room
                )
                if not line:
                    continue
            else:
                line = _cut(line, room)
        kept[position] = line
        used += len(line) + 1
    ci_line = _ci_command_line(facts) if ci_commands else ""
    ci = [_cut(SURVEY_LINE_PREFIX + ci_line, _LINE_CAP)] if ci_line else []
    return [*(kept[position] for position in sorted(kept)), *ci, closing]
