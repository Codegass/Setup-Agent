"""The review of the CI-commands change: the Maven digest, the command check,
the file reason and the run clock.

- The receipt check before the Maven reading compared the whole-project
  fingerprint: after a build's own ignored output made the survey run again,
  the profiles stayed open until another Maven build finished. A survey that
  finds the same POMs and `.mvn/` files on the same commit now carries the
  whole-project fingerprints of the earlier surveys it agrees with.
- The digest skipped a POM whose path holds a space.
- The command check let real process substitution through a comment, a quoted
  `${x#...}` pattern and a nested shell. Only a quoted mark of a command that
  reads it as text is let through now.
- A relative `<file>` path with a property in it got the "build's user"
  reason, though Maven tests it in each module's own directory.
- The run-clock line named a start "not handed over" when one was handed over
  and not used, and named a cap that is not applied.
"""

from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET

import pytest
from loguru import logger
from test_invocation_java_profiles import fixture_run
from test_java_choice_sites import HostShellOrch
from test_run_clock_starts_with_run import CAP, _loop_engine

from sag.agent.physical_survey import maven_inputs_fingerprint
from sag.tools.internal.maven_profile_activation import (
    MavenActivationFacts,
    file_activation_matches,
)

# --- the receipt check after a re-survey ------------------------------------------

OTHER_CONFIGURATION = (
    "the last Maven build ran on a build configuration other than the surveyed one"
)


def _resurveyed(monkeypatch, *, earlier):
    """The last Maven build ran under the survey stamped `cfg-7`; a later survey
    (an ignored file the build generated changed the whole fingerprint) stamped
    `cfg-8` with the Maven digest `mvn-7`."""
    run, manifest = fixture_run(monkeypatch)
    manifest["survey"]["config_fingerprint"] = "cfg-8"
    manifest["survey"]["maven_inputs_fingerprint"] = "mvn-7"
    if earlier is not None:
        manifest["survey"]["same_maven_inputs_config_fingerprints"] = earlier
    monkeypatch.setattr("sag.agent.physical_survey.config_fingerprint", lambda *a: "cfg-8")
    monkeypatch.setattr("sag.agent.physical_survey.maven_inputs_fingerprint", lambda *a: "mvn-7")
    return run, manifest


def test_a_build_under_an_earlier_survey_with_the_same_maven_inputs_is_read(monkeypatch):
    run, manifest = _resurveyed(monkeypatch, earlier=["cfg-7"])

    result = run.validator._java_requirements_for_invocation(manifest)

    assert result["unresolved"] == []


def test_without_that_record_the_build_under_an_earlier_survey_still_keeps_them_open(monkeypatch):
    run, manifest = _resurveyed(monkeypatch, earlier=None)

    result = run.validator._java_requirements_for_invocation(manifest)

    assert result["unresolved"] == manifest["java_requirements"]["unresolved"]
    assert set(result["unresolved_reasons"].values()) == {OTHER_CONFIGURATION}


def test_an_earlier_survey_of_other_maven_inputs_still_keeps_them_open(monkeypatch):
    run, manifest = _resurveyed(monkeypatch, earlier=["cfg-1"])

    result = run.validator._java_requirements_for_invocation(manifest)

    assert set(result["unresolved_reasons"].values()) == {OTHER_CONFIGURATION}


class _AnalyzerOrch(HostShellOrch):
    """The survey's probes on a host directory; the checkout is not a git work tree."""


def _tree(tmp_path):
    root = tmp_path / "proj"
    (root / ".mvn").mkdir(parents=True)
    (root / "pom.xml").write_text("<project/>")
    (root / ".mvn" / "maven.config").write_text("-B\n")
    return root


def _persist(monkeypatch, root, *, prior=None, java=True, whole=None):
    import sag.tools.internal.build_preflight as preflight
    from sag.tools.internal.project_analyzer import ProjectAnalyzerTool

    captured = {}
    monkeypatch.setattr(
        preflight, "write_build_requirements", lambda orch, data: (captured.update(data), True)[1]
    )
    monkeypatch.setattr(
        preflight,
        "read_live_build_requirements",
        lambda orch: type("Live", (), {"complete": True, "conflict": None, "payload": prior})(),
    )
    monkeypatch.setattr("sag.agent.invocation_receipts.target_sha", lambda execute, path: "a" * 40)
    if whole is not None:
        monkeypatch.setattr("sag.agent.physical_survey.config_fingerprint", lambda *a: whole)
    tool = ProjectAnalyzerTool.__new__(ProjectAnalyzerTool)
    tool.docker_orchestrator = _AnalyzerOrch()
    analysis = {"java_requirements": {"unresolved": []}} if java else {}
    tool._persist_build_requirements(str(root), analysis)
    return tool.docker_orchestrator, captured


def test_the_survey_writes_the_maven_digest_into_its_stamp(monkeypatch, tmp_path):
    root = _tree(tmp_path)
    orch, captured = _persist(monkeypatch, root)

    assert captured["survey"]["maven_inputs_fingerprint"] == maven_inputs_fingerprint(
        orch, str(root)
    )
    assert "same_maven_inputs_config_fingerprints" not in captured["survey"]


def test_a_survey_with_no_java_requirement_writes_no_maven_digest(monkeypatch, tmp_path):
    _orch, captured = _persist(monkeypatch, _tree(tmp_path), java=False)

    assert "maven_inputs_fingerprint" not in captured["survey"]


def test_a_survey_that_agrees_with_the_earlier_one_on_the_maven_inputs_carries_its_fingerprints(
    monkeypatch, tmp_path
):
    root = _tree(tmp_path)
    _orch, first = _persist(monkeypatch, root, whole="cfg-earlier")
    digest = first["survey"]["maven_inputs_fingerprint"]

    def prior(maven, *, sha="a" * 40, path=str(root)):
        return {
            "survey": {
                "project_path": path,
                "target_sha": sha,
                "config_fingerprint": "cfg-earlier",
                "maven_inputs_fingerprint": maven,
                "same_maven_inputs_config_fingerprints": ["cfg-first"],
            }
        }

    # A build's ignored output changed the whole fingerprint, not the Maven inputs.
    _orch, again = _persist(monkeypatch, root, prior=prior(digest), whole="cfg-later")
    assert again["survey"]["same_maven_inputs_config_fingerprints"] == ["cfg-earlier", "cfg-first"]

    for stamp in (prior("1 2"), prior(digest, sha="b" * 40), prior(digest, path="/elsewhere")):
        _orch, other = _persist(monkeypatch, root, prior=stamp, whole="cfg-later")
        assert "same_maven_inputs_config_fingerprints" not in other["survey"]


def test_the_preflight_accepts_the_earlier_fingerprints_key():
    from build_requirements_fakes import complete_build_requirements_v1

    from sag.tools.internal.build_preflight import validate_build_requirements_v1

    manifest = complete_build_requirements_v1(
        project_root="/workspace/proj", target_sha="a" * 40, config_fingerprint="cfg-7"
    )
    manifest["survey"]["maven_inputs_fingerprint"] = "123 456"
    manifest["survey"]["same_maven_inputs_config_fingerprints"] = ["cfg-6"]
    survey = validate_build_requirements_v1(manifest)["survey"]
    assert survey["same_maven_inputs_config_fingerprints"] == ["cfg-6"]

    manifest["survey"]["same_maven_inputs_config_fingerprints"] = "cfg-6"
    with pytest.raises(ValueError):
        validate_build_requirements_v1(manifest)


@pytest.mark.parametrize("old_version", [18, 19])
def test_a_trunk_written_by_an_older_survey_is_surveyed_again(old_version):
    from test_framework_survey import IntegrationCM, SurveyOrch

    from sag.tools.internal.project_analyzer import SURVEY_FACTS_VERSION, ProjectAnalyzerTool

    orch, cm = SurveyOrch(), IntegrationCM()
    tool = ProjectAnalyzerTool(orch, cm)
    assert tool.ensure_facts("/workspace/proj") == "created"
    assert tool.ensure_facts("/workspace/proj") == "present"

    cm.trunk.environment_summary["survey"]["analyzer_version"] = old_version
    assert tool.ensure_facts("/workspace/proj") == "created"
    assert cm.trunk.environment_summary["survey"]["analyzer_version"] == SURVEY_FACTS_VERSION


# --- the digest and a path with a space ---------------------------------------------


def test_a_pom_whose_path_holds_a_space_is_in_the_digest(tmp_path):
    root = tmp_path / "proj"
    (root / "my module").mkdir(parents=True)
    (root / "pom.xml").write_text("<project/>")
    (root / "my module" / "pom.xml").write_text("<project/>")
    orch = HostShellOrch()
    before = maven_inputs_fingerprint(orch, str(root))

    (root / "my module" / "pom.xml").write_text("<project><properties/></project>")

    assert maven_inputs_fingerprint(orch, str(root)) != before


# --- the command check ------------------------------------------------------------------

REFUSED = "Process substitution is not allowed for security reasons"


@pytest.fixture
def validate():
    from test_bash_tool_timeout import FakeBashOrchestrator

    from sag.tools.bash import BashTool

    return BashTool(FakeBashOrchestrator())._validate_command


@pytest.mark.parametrize(
    "command",
    [
        # A comment hides an opening quote from a reader that does not know comments.
        "echo a # '\ncat <(echo SMUGGLED) # '",
        'echo a # "\ncat <(echo SMUGGLED) # "',
        # Inside a double-quoted ${x#...} bash reads single quotes as quotes.
        'x=1; echo "${x#\'"\'}" <(echo SMUGGLED) "${x#\'"\'}"',
        "echo \"${x#'\"'}\" <(true) \\'",
        # A quoted string handed to another shell is code there.
        "bash -c 'cat <(echo SMUGGLED)'",
        'sh -c "diff <(ls a) <(ls b)"',
        "eval 'cat <(ls)'",
        "ls | xargs -I{} bash -c 'cat <(echo {})'",
        "find . -exec bash -c 'cat <(ls)' \\;",
        # A quoted mark followed by an unquoted one.
        "grep -E '<(a|b)' <(cat pom.xml)",
        # One kind of quote inside the other.
        'echo "it\'s" <(ls) "it\'s"',
        # A grouping or a changed search path around a quoted mark.
        "(grep -E '<(a|b)' pom.xml)",
        "PATH=/tmp grep -E '<(a|b)' pom.xml",
        # An escaped quote is not read here.
        'grep -c "x\\"<(y)" file',
    ],
)
def test_forms_that_bash_would_substitute_are_refused(validate, command):
    assert validate(command) == (False, REFUSED)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n -E '<(maven.compiler.source|maven.compiler.target|project.build.sourceEncoding)' pom.xml",
        'grep -n -E "<(source|target)>" pom.xml',
        "grep -n -E '<(a|b)' pom.xml | head -5",
        "rg -n '<(a|b)' src",
        "echo 'a >(b)'",
    ],
)
def test_a_quoted_mark_of_a_command_that_reads_it_as_text_is_allowed(validate, command):
    assert validate(command) == (True, "")


# --- the file reason -----------------------------------------------------------------


@pytest.mark.parametrize("raw", ["conf/${env.name}.properties", "${basedir}/marker"])
def test_a_relative_path_with_a_property_keeps_the_module_reason(raw):
    element = ET.fromstring(f"<file><exists>{raw}</exists></file>")
    facts = MavenActivationFacts(file_exists=lambda path: True)

    result = file_activation_matches(element, facts, "/workspace/p", has_modules=True)

    assert result == (
        None,
        f"the build has modules, and Maven tests whether '{raw}' exists in each module's own "
        "directory",
    )


@pytest.mark.parametrize(
    "raw", ["${user.home}/.m2/x", "/etc/marker", "${env.HOME}/marker", "C:\\x"]
)
def test_a_path_outside_the_module_directory_keeps_the_build_user_reason(raw):
    element = ET.fromstring(f"<file><missing>{raw}</missing></file>")
    facts = MavenActivationFacts(file_exists=lambda path: True)

    result = file_activation_matches(element, facts, "/workspace/p", has_modules=True)

    assert result == (
        None,
        f"whether '{raw}' existed for the build's user when the build started is not known",
    )


# --- the run clock ----------------------------------------------------------------------


def _infos(run):
    messages = []
    sink = logger.add(lambda message: messages.append(message.record["message"]), level="INFO")
    try:
        run()
    finally:
        logger.remove(sink)
    return [message for message in messages if message.startswith("Run clock:")]


def test_a_start_handed_over_in_the_future_is_said_to_be_not_used():
    engine = _loop_engine()
    engine._command_started_at = time.time() + 3600

    (line,) = _infos(lambda: engine._run_native_loop("go", completion_mode="legacy"))

    assert (
        ", from the engine's own clock (the run start handed over was later than now, so " in line
    )
    assert "it was not used); " in line


def test_a_start_handed_over_that_is_not_a_time_is_said_to_be_not_used():
    engine = _loop_engine()
    engine._command_started_at = "soon"

    (line,) = _infos(lambda: engine._run_native_loop("go", completion_mode="legacy"))

    assert (
        "from the engine's own clock (the run start handed over was not a time, so it was " in line
    )


@pytest.mark.parametrize("cap", [0, -5, None])
def test_no_cap_is_said_when_none_is_applied_and_the_line_never_raises(cap):
    engine = _loop_engine()
    engine.config.max_wall_clock_seconds = cap
    engine._wall_clock_cap = cap
    engine._run_started_at = 1_000_000.0

    line = engine._run_clock_line(1_000_000.0, "the run command's start", cap)

    assert line.startswith(
        "Run clock: the run started at 1970-01-12T13:46:40+00:00, from the run command's start; "
        f"no wall-clock cap is applied ({cap})"
    )


def test_the_line_is_written_with_a_cap_as_before():
    engine = _loop_engine()
    engine._run_started_at = 1_000_000.0
    engine._wall_clock_cap = CAP

    line = engine._run_clock_line(1_000_000.0, "the run command's start", CAP)

    assert line == (
        "Run clock: the run started at 1970-01-12T13:46:40+00:00, from the run command's start; "
        "the wall-clock cap is 7200s, so the hold deadline is 1970-01-12T15:36:40+00:00"
    )
