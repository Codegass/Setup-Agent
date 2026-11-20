"""Four small repairs that came with the CI test commands.

- A Maven `<file>` activation whose path does not lie under the module's
  directory (an absolute path, `${user.home}/...`) was given the reason that
  Maven tests it in each module's own directory, which is not true for such a
  path. It stays open with the true reason.
- The command check refused `grep -n -E '<(a|b)' pom.xml` as process
  substitution, because the quoted pattern begins with `<(`. Process
  substitution exists only outside quotes; every form refused for a good
  reason is still refused.
- The run clock left no trace: one INFO line now says which start the engine
  uses, where it came from, the wall-clock cap and the hold deadline.
- One word: "the tests of 1 module ... were switched off".
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET

import pytest
from loguru import logger
from test_run_clock_starts_with_run import CAP, RESERVE, _loop_engine

from sag.agent.skipped_test_goals import gate_reason_clause
from sag.tools.internal.maven_profile_activation import (
    MavenActivationFacts,
    file_activation_matches,
)

# --- the file activation reason ------------------------------------------------


def _file(condition):
    return ET.fromstring(f"<file>{condition}</file>")


FACTS = MavenActivationFacts(file_exists=lambda path: True)


@pytest.mark.parametrize(
    "condition, raw",
    [
        ("<exists>${user.home}/.m2/toolchains.xml</exists>", "${user.home}/.m2/toolchains.xml"),
        ("<missing>/etc/marker</missing>", "/etc/marker"),
        ("<exists>${env.HOME}/marker</exists>", "${env.HOME}/marker"),
    ],
)
def test_a_path_outside_the_module_directory_gets_the_true_reason(condition, raw):
    result = file_activation_matches(_file(condition), FACTS, "/workspace/p", has_modules=True)

    assert result == (
        None,
        f"whether '{raw}' existed for the build's user when the build started is not known",
    )


@pytest.mark.parametrize("raw", ["${basedir}/marker", "marker", "${project.basedir}/marker"])
def test_a_path_under_the_module_directory_keeps_the_module_reason(raw):
    result = file_activation_matches(
        _file(f"<exists>{raw}</exists>"), FACTS, "/workspace/p", has_modules=True
    )

    assert result == (
        None,
        f"the build has modules, and Maven tests whether '{raw}' exists in each module's own "
        "directory",
    )


# --- the command check ------------------------------------------------------------


@pytest.fixture
def validate():
    from test_bash_tool_timeout import FakeBashOrchestrator

    from sag.tools.bash import BashTool

    return BashTool(FakeBashOrchestrator())._validate_command


REFUSED = "Process substitution is not allowed for security reasons"


@pytest.mark.parametrize(
    "command",
    [
        "grep -n -E '<(maven.compiler.source|maven.compiler.target)' pom.xml",
        'grep -n -E "<(source|target)>" pom.xml',
        "echo 'a >(b)'",
        "grep -c \"x\\\"<(y)\" file",
    ],
)
def test_a_quoted_pattern_beginning_with_a_process_substitution_mark_is_allowed(
    validate, command
):
    assert validate(command) == (True, "")


@pytest.mark.parametrize(
    "command",
    [
        "diff <(ls a) <(ls b)",
        "tee >(cat) < file",
        "echo \"$(cat <(ls))\"",
        "echo `cat <(ls)`",
        "echo \\\"<(ls)",
        "echo \\'<(ls)",
        "cat <(ls) <<< 'input'",
        "echo 'a'<(ls)",
        "echo \"a\"'b'<(ls)",
        "echo 'a'\"b\">(cat)",
    ],
)
def test_every_form_refused_for_a_good_reason_is_still_refused(validate, command):
    assert validate(command) == (False, REFUSED)


@pytest.mark.parametrize(
    "command",
    [
        # Inside a command substitution quotes start again, and a here-document
        # or an ANSI-C string is quoted by rules the check does not read: with
        # any of them the check refuses every mark, as before.
        "echo \"$(echo '<(x)')\"",
        "grep x <<< \"<(ls)\"",
        "cat <<EOF\n<(ls)\nEOF",
        "echo $'<(ls)'",
    ],
)
def test_forms_whose_quoting_the_check_does_not_read_are_refused_as_before(validate, command):
    assert validate(command) == (False, REFUSED)


def test_the_other_protections_of_the_check_are_unchanged(validate):
    assert validate("echo 'unclosed")[0] is False
    assert validate("echo ok; ls")[0] is True


# --- the run clock trace -----------------------------------------------------------


def _infos(run):
    messages = []
    sink = logger.add(lambda message: messages.append(message.record["message"]), level="INFO")
    try:
        run()
    finally:
        logger.remove(sink)
    return [message for message in messages if message.startswith("Run clock:")]


def _iso(value):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="seconds")


def test_the_engine_says_which_start_it_uses_when_one_was_handed_over():
    started = time.time() - 30
    engine = _loop_engine()
    engine._command_started_at = started

    (line,) = _infos(lambda: engine._run_native_loop("go", completion_mode="legacy"))

    assert line == (
        f"Run clock: the run started at {_iso(started)}, from the run command's start; "
        f"the wall-clock cap is {CAP}s, so the hold deadline is {_iso(started + CAP - RESERVE)}"
    )


def test_the_engine_says_it_uses_its_own_clock_when_none_was_handed_over():
    engine = _loop_engine()
    before = time.time()

    (line,) = _infos(lambda: engine._run_native_loop("go", completion_mode="legacy"))

    start = engine._run_started_at
    assert start >= before
    assert line == (
        f"Run clock: the run started at {_iso(start)}, from the engine's own clock (no run "
        f"start was handed over); the wall-clock cap is {CAP}s, so the hold deadline is "
        f"{_iso(start + CAP - RESERVE)}"
    )


# --- one word -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "count, clause",
    [
        (1, "the tests of 1 module that declares tests were switched off"),
        (2, "the tests of 2 modules that declare tests were switched off"),
    ],
)
def test_the_gate_clause_says_were(count, clause):
    decision = {"by_option": [{"module": f"m{index}", "declared": 1} for index in range(count)]}

    assert gate_reason_clause(decision) == clause
