"""What a Maven run itself says about its test goals, and what that means.

A test command can carry a property that a module's own POM reads to switch
that module's tests off. Maven then prints ``Tests are skipped.`` under the
module's surefire (or failsafe) goal, the reactor still says every module
succeeded, and the run's test reports simply have nothing from that module.
SAG records, per test goal execution, whether Maven printed that line, from
the job's own log, and later decides which modules that declare tests had
their tests switched off and by what. Everything here is synthetic.
"""

from __future__ import annotations

import pytest

from sag.agent import skipped_test_goals
from sag.agent.skipped_test_goals import (
    STATE_NONE,
    STATE_SKIPPED,
    STATE_UNKNOWN,
    _reactor_root,
    data_notes,
    goal_scan_command,
    read_test_goal_skips,
    refusal_guidance,
    scan_test_goals,
    skip_cause,
    switch_off_sentence,
    switched_off_modules,
    validate_switched_off,
    validate_test_goal_skips,
)

ROOT = "/workspace/shop"
CATALOG = {"core": 40, "server": 900, "client": 12, "docs-site": 0}


def _module(artifact, path, goals):
    lines = [
        "[INFO] ",
        f"[INFO] ------------------< org.example:{artifact} >------------------",
        f"[INFO] Building {artifact} 1.0-SNAPSHOT                     [1/4]",
        f"[INFO]   from {path}",
        "[INFO] --------------------------------[ jar ]---------------------------------",
        f"[INFO] --- compiler:3.11.0:compile (default-compile) @ {artifact} ---",
        "[INFO] Nothing to compile - all classes are up to date",
    ]
    for plugin, goal, execution, after in goals:
        lines.append(f"[INFO] --- {plugin}:3.1.2:{goal} ({execution}) @ {artifact} ---")
        lines.extend(after)
    return lines


SKIPPED = ["[INFO] Tests are skipped."]
RAN = ["[INFO] Tests run: 3, Failures: 0, Errors: 0, Skipped: 0"]
NO_TESTS = ["[INFO] No tests to run."]
END = ["[INFO] ------------------------------------------------------------------------",
       "[INFO] BUILD SUCCESS"]


def _log(*modules, end=True, extra=()):
    lines = ["[INFO] Scanning for projects..."]
    for module in modules:
        lines.extend(module)
    lines.extend(extra)
    if end:
        lines.extend(END)
    return "\n".join(lines) + "\n"


def shop_log(*, server=SKIPPED, core=RAN, end=True, extra=()):
    return _log(
        _module("shop-core", "core/pom.xml", [("surefire", "test", "default-test", core)]),
        _module("shop-server", "apps/server/pom.xml",
                [("surefire", "test", "default-test", server)]),
        end=end,
        extra=extra,
    )


class _Container:
    """Answers the scan command and the POM reads by running them in a real shell.

    The log is fed to the real scan command; the POMs are written under a
    temporary directory that stands for the container's root, and the real
    read command runs there. Every call's keyword arguments are kept.
    """

    def __init__(self, log=None, poms=None, *, log_fails=False):
        self.log = log
        self.poms = dict(poms or {})
        self.log_fails = log_fails
        self.commands = []
        self.calls = []

    def _shell(self, command, **kwargs):
        import subprocess

        completed = subprocess.run(["bash", "-c", command], capture_output=True, **kwargs)
        return {
            "success": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": completed.stdout.decode(),
        }

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.calls.append((command, kwargs))
        if "grep" in command:
            if self.log_fails or self.log is None:
                return {"success": False, "exit_code": 2, "output": "no such file"}
            return self._shell(
                command.replace("/tmp/sag_jobs/job1.log", "/dev/stdin"), input=self.log.encode()
            )
        if "@@SAG-POM" in command:
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as base:
                for path, text in self.poms.items():
                    target = Path(base + path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                return self._shell(command.replace("/workspace/", base + "/workspace/"))
        for path, text in self.poms.items():
            if path in command and command.startswith("head -c"):
                return {"success": True, "exit_code": 0, "output": text}
        return {"success": False, "exit_code": 1, "output": ""}


def _read(log=None, *, argv="mvn clean test -Dshop.skip=true", poms=None, **kwargs):
    container = _Container(log, poms, log_fails=kwargs.pop("log_fails", False))
    record = read_test_goal_skips(
        container,
        tool=kwargs.pop("tool", "maven"),
        argv=argv,
        working_directory=ROOT,
        domain_id=ROOT,
        log_path=kwargs.pop("log_path", "/tmp/sag_jobs/job1.log"),
        **kwargs,
    )
    return record, container


# --- item 1: the three states ------------------------------------------------


def test_a_skipped_test_goal_is_recorded_with_its_module_and_execution():
    record, container = _read(shop_log())

    assert record["state"] == STATE_SKIPPED
    assert record["test_goal_executions"] == 2
    (goal,) = record["goals"]
    assert goal["module"] == "shop-server"
    assert goal["module_coordinate"] == "apps/server"
    assert (goal["plugin"], goal["goal"], goal["execution"]) == (
        "surefire", "test", "default-test"
    )
    # One bounded command reads the log; the log itself never comes back.
    (scan,) = [command for command in container.commands if "grep" in command]
    assert "head -c" in scan
    validate_test_goal_skips(record)


def test_a_log_read_to_its_end_with_no_skip_line_is_none_skipped():
    record, _ = _read(shop_log(server=RAN))

    assert record == {"state": STATE_NONE, "test_goal_executions": 2}
    validate_test_goal_skips(record)


def test_no_tests_to_run_is_not_a_skip():
    record, _ = _read(shop_log(server=NO_TESTS))

    assert record["state"] == STATE_NONE
    # Nor when the whole log is read, where the line does reach the parser.
    assert scan_test_goals(shop_log(server=NO_TESTS))["skipped"] == []


def test_a_run_that_reached_no_test_goal_is_none_with_zero_executions():
    log = _log(_module("shop-core", "core/pom.xml", []))

    assert _read(log)[0] == {"state": STATE_NONE, "test_goal_executions": 0}


def test_a_cut_log_is_not_known_never_none():
    record, _ = _read(shop_log(server=RAN, end=False))

    assert record == {"state": STATE_UNKNOWN, "reason": "log_cut"}
    validate_test_goal_skips(record)


def test_a_log_that_could_not_be_read_is_not_known():
    record, _ = _read(shop_log(), log_fails=True)

    assert record == {"state": STATE_UNKNOWN, "reason": "log_unreadable"}


def test_a_parallel_build_is_not_known():
    record, _ = _read(shop_log(), argv="mvn -T 4 clean test")

    assert record == {"state": STATE_UNKNOWN, "reason": "parallel_build"}
    log = shop_log(extra=["[INFO] Using the MultiThreadedBuilder implementation with 4 threads"])
    assert _read(log, argv="mvn clean test")[0]["reason"] == "parallel_build"


def test_output_held_in_band_is_read_when_whole_and_not_known_when_cut():
    whole = read_test_goal_skips(
        _Container(), tool="maven", argv="mvn test", working_directory=ROOT,
        domain_id=ROOT, output=shop_log(server=RAN),
    )
    assert whole == {"state": STATE_NONE, "test_goal_executions": 2}

    cut = shop_log().replace(
        "[INFO] BUILD SUCCESS", "... [TRUNCATED: 900 lines omitted] ...\n[INFO] BUILD SUCCESS"
    )
    assert read_test_goal_skips(
        _Container(), tool="maven", argv="mvn test", working_directory=ROOT,
        domain_id=ROOT, output=cut,
    ) == {"state": STATE_UNKNOWN, "reason": "log_cut"}


def test_only_maven_is_read():
    assert _read(shop_log(), tool="gradle")[0] is None


def test_a_skipped_failsafe_goal_is_recorded():
    log = _log(
        _module("shop-it", "it/pom.xml", [("failsafe", "integration-test", "run-its", SKIPPED)])
    )

    (goal,) = _read(log, argv="mvn verify -DskipITs")[0]["goals"]
    assert (goal["plugin"], goal["goal"], goal["execution"]) == (
        "failsafe", "integration-test", "run-its"
    )
    assert goal["cause"] == "option"
    assert goal["option"] == "-DskipITs=true"


def test_ansi_colours_do_not_hide_the_lines():
    coloured = shop_log().replace("[INFO]", "[\x1b[1;34mINFO\x1b[m]")

    assert scan_test_goals(coloured)["skipped"][0]["artifact"] == "shop-server"


def test_the_scan_command_is_bounded_and_quotes_the_path():
    command = goal_scan_command("/tmp/sag_jobs/a b.log")

    assert "'/tmp/sag_jobs/a b.log'" in command
    assert "head -c" in command


def test_a_malformed_record_is_refused():
    for bad in (
        {"state": "skipped"},
        {"state": "none"},
        {"state": "unknown"},
        {"state": "unknown", "reason": "because"},
        {"state": "maybe", "test_goal_executions": 1},
        {"state": "none", "test_goal_executions": -1},
    ):
        with pytest.raises(ValueError):
            validate_test_goal_skips(bad)


def test_the_receipt_carries_the_record_and_drops_a_malformed_one():
    from sag.agent.invocation_receipts import build_receipt, validate_receipt_v2

    common = dict(
        receipt_id="inv-maven-1-abcdef123456-0003", run_id="run-1", tool="maven",
        requested_action="test", effective_action="test", argv="mvn test",
        working_directory=ROOT, exit_code=0, before={}, after={},
    )
    record, _ = _read(shop_log())
    receipt = build_receipt(**common, test_goal_skips=record)
    assert receipt["test_goal_skips"] == record
    validate_receipt_v2(receipt)

    broken = build_receipt(**common, test_goal_skips={"state": "skipped"})
    assert "test_goal_skips" not in broken
    assert any(entry["field"] == "test_goal_skips" for entry in broken["evidence_omissions"])


# --- item 2: the cause -------------------------------------------------------


@pytest.mark.parametrize(
    "argv, option",
    [
        ("mvn test -DskipTests", "-DskipTests=true"),
        ("mvn test -Dmaven.test.skip=true", "-Dmaven.test.skip=true"),
        ("mvn test -Dmaven.test.skip.exec=TRUE", "-Dmaven.test.skip.exec=TRUE"),
    ],
)
def test_each_of_mavens_own_switches_is_the_cause(argv, option):
    cause = skip_cause(plugin="surefire", argv=argv, poms=())

    assert cause == {"cause": "option", "option": option, "property": option[2:].split("=")[0]}


def test_skip_its_switches_off_failsafe_only():
    assert skip_cause(plugin="failsafe", argv="mvn verify -DskipITs", poms=())["cause"] == "option"
    assert skip_cause(plugin="surefire", argv="mvn verify -DskipITs", poms=()) == {
        "cause": "unknown", "cause_reason": "pom_unreadable"
    }


def test_a_switch_set_to_false_is_not_the_cause():
    assert skip_cause(plugin="surefire", argv="mvn test -DskipTests=false", poms=())["cause"] == (
        "unknown"
    )


def _pom(*, skip="${shop.ut.skip}", properties="", parent=""):
    return f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
  {parent}
  <artifactId>shop-server</artifactId>
  <properties>{properties}</properties>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-surefire-plugin</artifactId>
    <configuration><skipTests>{skip}</skipTests></configuration>
  </plugin></plugins></build>
</project>"""


def test_a_project_property_the_skip_setting_reads_directly_is_the_cause():
    cause = skip_cause(plugin="surefire", argv="mvn test -Dshop.ut.skip=true", poms=(_pom(),))

    assert cause == {
        "cause": "option", "option": "-Dshop.ut.skip=true", "property": "shop.ut.skip",
        "setting": "skipTests",
    }


def test_a_project_property_read_through_one_definition_is_the_cause():
    pom = _pom(properties="<shop.ut.skip>${shop.test.skip}</shop.ut.skip>"
                          "<shop.test.skip>false</shop.test.skip>")

    cause = skip_cause(plugin="surefire", argv="mvn test -Dshop.test.skip=true", poms=(pom,))

    assert cause["option"] == "-Dshop.test.skip=true"
    assert cause["setting"] == "skipTests"


def test_a_skip_setting_in_an_ancestor_pom_is_followed():
    module = """<project><artifactId>shop-server</artifactId></project>"""
    parent = _pom()

    cause = skip_cause(plugin="surefire", argv="mvn test -Dshop.ut.skip", poms=(module, parent))

    assert cause["option"] == "-Dshop.ut.skip=true"


def test_a_property_no_skip_setting_reads_is_not_known():
    cause = skip_cause(plugin="surefire", argv="mvn test -Dshop.other=true", poms=(_pom(),))

    assert cause == {"cause": "unknown", "cause_reason": "no_option_of_the_command"}


def test_a_literal_skip_in_the_pom_is_not_known():
    cause = skip_cause(plugin="surefire", argv="mvn test", poms=(_pom(skip="true"),))

    assert cause == {"cause": "unknown", "cause_reason": "project_setting"}


def test_the_record_names_the_project_option_read_from_the_modules_poms():
    poms = {
        f"{ROOT}/apps/server/pom.xml": _pom(
            parent="<parent><artifactId>shop-apps</artifactId></parent>"
        ),
        f"{ROOT}/apps/pom.xml": "<project><artifactId>shop-apps</artifactId></project>",
    }

    record, _ = _read(shop_log(), argv="mvn clean test -Dshop.ut.skip=true", poms=poms)

    (goal,) = record["goals"]
    assert goal["cause"] == "option"
    assert goal["option"] == "-Dshop.ut.skip=true"
    assert goal["setting"] == "skipTests"


def test_a_module_whose_pom_cannot_be_read_has_no_known_cause():
    record, _ = _read(shop_log(), argv="mvn clean test -Dshop.ut.skip=true", poms={})

    (goal,) = record["goals"]
    assert goal["cause"] == "unknown"
    assert goal["cause_reason"] == "pom_unreadable"


# --- item 2: which modules ---------------------------------------------------


def _receipt(record, *, sequence=3, rows=(), reports=(), tool="maven", **extra):
    return {
        "receipt_id": f"inv-{tool}-1-abcdef123456-{sequence:04d}",
        "tool": tool,
        "requested_action": "test",
        "effective_action": "test",
        "argv": "mvn clean test",
        "working_directory": ROOT,
        "domain_id": ROOT,
        "report_delta": {
            "new": [{"path": f"{ROOT}/{path}", "sha256": "0" * 64} for path in reports],
            "changed": [],
        },
        "testcase_execution_rows": {"rows": [{"module_coordinate": row} for row in rows]},
        **({"test_goal_skips": record} if record is not None else {}),
        **extra,
    }


def _skipped_record(*goals, modules=("core", "apps/server", "client")):
    return {
        "state": STATE_SKIPPED,
        "test_goal_executions": 3,
        "goals": [
            {
                "module": coordinate.rsplit("/", 1)[-1],
                "module_coordinate": coordinate,
                "plugin": "surefire",
                "goal": "test",
                "execution": "default-test",
                **cause,
            }
            for coordinate, cause in goals
        ],
        "reactor_modules": list(modules),
    }


BY_OPTION = {"cause": "option", "option": "-Dshop.ut.skip=true", "property": "shop.ut.skip"}
NOT_KNOWN = {"cause": "unknown", "cause_reason": "no_option_of_the_command"}


def test_a_module_switched_off_by_an_option_is_named_with_its_declared_tests():
    record = _skipped_record(("apps/server", BY_OPTION))

    decision = switched_off_modules([_receipt(record, rows=("core",))], CATALOG)

    assert decision["state"] == "known"
    assert decision["by_option"] == [{"module": "apps/server", "declared": 900}]
    assert decision["options"] == ["-Dshop.ut.skip=true"]
    assert decision["test_action"] == "test"
    assert decision["cause_unknown"] == []
    assert decision["working_directory"] == ROOT


def test_a_module_run_by_a_later_receipt_is_cleared():
    skipped = _receipt(_skipped_record(("apps/server", BY_OPTION)), sequence=3)
    later_rows = _receipt({"state": STATE_NONE, "test_goal_executions": 3}, sequence=4,
                          rows=("apps/server",))
    later_reports = _receipt({"state": STATE_NONE, "test_goal_executions": 3}, sequence=5,
                             reports=("apps/server/target/surefire-reports/TEST-a.xml",))

    assert switched_off_modules([skipped, later_rows], CATALOG)["by_option"] == []
    assert switched_off_modules([skipped, later_reports], CATALOG)["by_option"] == []


def test_a_module_that_declares_no_tests_does_not_count():
    record = _skipped_record(("docs-site", BY_OPTION), modules=("docs-site",))

    decision = switched_off_modules([_receipt(record)], CATALOG)

    assert decision["by_option"] == [] and decision["unmatched"] == []


def test_a_skip_without_a_known_cause_is_kept_apart():
    record = _skipped_record(("apps/server", NOT_KNOWN))

    decision = switched_off_modules([_receipt(record)], CATALOG)

    assert decision["by_option"] == []
    assert decision["cause_unknown"] == [{"module": "apps/server", "declared": 900}]


def test_a_module_that_cannot_be_matched_is_listed_as_unmatched():
    record = _skipped_record(("apps/server", BY_OPTION))
    record["goals"][0].pop("module_coordinate")
    twins = _skipped_record(("a/core", BY_OPTION), modules=("a/core", "b/core"))

    unmatched = switched_off_modules([_receipt(record)], CATALOG)
    shared = switched_off_modules([_receipt(twins)], CATALOG)

    assert unmatched["by_option"] == [] and unmatched["unmatched"] == [
        {"module": "server", "reason": "module_location_unknown"}
    ]
    assert shared["by_option"] == [] and shared["unmatched"] == [
        {"module": "a/core", "reason": "catalog_name_shared"}
    ]


def test_no_catalog_leaves_the_module_unmatched():
    record = _skipped_record(("apps/server", BY_OPTION))

    decision = switched_off_modules([_receipt(record)], None)

    assert decision["by_option"] == []
    assert decision["unmatched"] == [{"module": "apps/server", "reason": "catalog_unavailable"}]


def test_a_receipt_that_could_not_be_read_makes_the_answer_not_known():
    unknown = _receipt({"state": STATE_UNKNOWN, "reason": "log_cut"})
    old = _receipt(None, sequence=4)
    gradle = _receipt(None, sequence=5, tool="gradle")

    decision = switched_off_modules([unknown, old, gradle], CATALOG)

    assert decision["state"] == "unknown"
    assert [entry["reason"] for entry in decision["unknown"]] == [
        "log_cut", "not_recorded", "not_maven"
    ]


def test_receipts_of_other_runners_say_nothing():
    python = _receipt(None, tool="python")

    assert switched_off_modules([python], CATALOG) is None
    assert switched_off_modules([], CATALOG) is None


def test_a_settled_maven_receipt_carries_what_its_job_log_says(monkeypatch):
    from test_invocation_receipts import FakeExecute, ok, receipts_written

    from sag.agent import invocation_receipts
    from sag.agent.invocation_receipts import record_invocation

    scan = "\n".join(
        line for line in shop_log(core=RAN).splitlines()
        if " --- " in line or "-< " in line or "   from " in line
        or "Tests are skipped." in line or "BUILD " in line
    )
    execute = FakeExecute(
        rules=[
            ("rev-parse HEAD", ok("d" * 40)),
            ("command -v", ok("/usr/bin/mvn\nSAGTOOLCHAIN\nApache Maven 3.9\n")),
            ("grep -a -E", ok(scan)),
        ]
    )
    monkeypatch.setattr(invocation_receipts, "read_delta_testcase_rows", lambda *a, **k: None)

    record_invocation(
        execute, receipt_id="inv-maven-test-0042", run_id="run-scope", tool="maven",
        attempt=1, requested_action="test", effective_action="test",
        argv="mvn test -DskipTests", working_directory=ROOT, exit_code=0, before={},
        after={}, requirements={"build_domains": [{"root": ROOT, "system": "maven"}]},
        job_log_path="/tmp/sag_jobs/job1.log",
    )

    (receipt,) = receipts_written(execute.commands)
    assert receipt["test_goal_skips"]["state"] == STATE_SKIPPED
    (goal,) = receipt["test_goal_skips"]["goals"]
    assert (goal["module_coordinate"], goal["option"]) == ("apps/server", "-DskipTests=true")
    assert any("/tmp/sag_jobs/job1.log" in command for command in execute.commands)


# --- after review: Maven's fail flags are not a POM option ---------------------


@pytest.mark.parametrize("flag", ["-fn", "-ff", "-fae", "--fail-never", "--fail-at-end"])
def test_maven_fail_flags_leave_the_reactor_root_at_the_working_directory(flag):
    assert _reactor_root(f"mvn {flag} test", ROOT) == ROOT


@pytest.mark.parametrize(
    "argv, root",
    [
        ("mvn -f apps/pom.xml test", f"{ROOT}/apps"),
        ("mvn -f apps test", f"{ROOT}/apps"),
        ("mvn --file=apps/pom.xml test", f"{ROOT}/apps"),
        ("mvn --file apps test", f"{ROOT}/apps"),
        ("mvn -fapps test", f"{ROOT}/apps"),
    ],
)
def test_only_the_file_option_moves_the_reactor_root(argv, root):
    assert _reactor_root(argv, ROOT) == root


@pytest.mark.parametrize("flag", ["-fn", "-ff"])
def test_a_fail_flag_keeps_the_module_coordinate_and_the_project_option_as_cause(flag):
    poms = {f"{ROOT}/apps/server/pom.xml": _pom()}

    record, _ = _read(shop_log(), argv=f"mvn {flag} clean test -Dshop.ut.skip=true", poms=poms)

    (goal,) = record["goals"]
    assert goal["module_coordinate"] == "apps/server"
    assert (goal["cause"], goal.get("option")) == ("option", "-Dshop.ut.skip=true")
    assert record["reactor_modules"] == ["apps/server", "core"]


def test_a_module_run_in_the_same_receipt_is_cleared_when_the_command_carries_fail_never():
    log = _log(
        _module(
            "shop-server",
            "apps/server/pom.xml",
            [
                ("surefire", "test", "default-test", RAN),
                ("failsafe", "integration-test", "default", SKIPPED),
            ],
        )
    )
    record, _ = _read(log, argv="mvn -fn verify -DskipITs")
    receipt = _receipt(record, reports=("apps/server/target/surefire-reports/TEST-a.xml",))

    assert switched_off_modules([receipt], CATALOG)["by_option"] == []


# --- after review: what "not known" says ---------------------------------------


def test_a_scan_larger_than_the_bound_is_too_large_through_a_real_shell(monkeypatch):
    monkeypatch.setattr(skipped_test_goals, "SCAN_MAX_BYTES", 64 * 1024)
    header = "[INFO] --- surefire:3.1.2:test (default-test) @ shop-core ---\n"
    log = header * (600 * 1024 // len(header)) + "[INFO] BUILD SUCCESS\n"

    record, _ = _read(log)

    assert record == {"state": STATE_UNKNOWN, "reason": "scan_too_large"}


@pytest.mark.parametrize(
    "argv, reason",
    [
        ("mvn -q clean test", "quiet_log"),
        ("mvn --quiet test", "quiet_log"),
        ("mvn -l build.log test", "log_redirected"),
        ("mvn --log-file=build.log test", "log_redirected"),
        ("mvn -b smart test", "parallel_build"),
        ("mvn --builder=concurrent test", "parallel_build"),
    ],
)
def test_a_log_that_cannot_hold_the_goal_lines_says_why(argv, reason):
    record, _ = _read(shop_log(), argv=argv)

    assert record == {"state": STATE_UNKNOWN, "reason": reason}
    validate_test_goal_skips(record)
    decision = switched_off_modules([_receipt(record, rows=("core",))], CATALOG)
    (note,) = data_notes(decision)
    assert "could not be read" not in note and "ends before" not in note


def test_the_sequential_builder_named_on_the_command_line_is_read():
    assert _read(shop_log(), argv="mvn -b singlethreaded test")[0]["state"] == STATE_SKIPPED


@pytest.mark.parametrize(
    "marker",
    [
        "... [TRUNCATED: 900 lines omitted] ...",
        "SAG_JOB_LOG_MIDDLE_NOT_READ 12000 bytes",
        "[SAG: this log is 40 MB; its middle was not read]",
    ],
)
def test_each_mark_of_a_text_that_is_not_the_whole_log_is_a_cut_log(marker):
    cut = shop_log().replace("[INFO] BUILD SUCCESS", f"{marker}\n[INFO] BUILD SUCCESS")

    assert read_test_goal_skips(
        _Container(), tool="maven", argv="mvn test", working_directory=ROOT,
        domain_id=ROOT, output=cut,
    ) == {"state": STATE_UNKNOWN, "reason": "log_cut"}


def test_the_scan_and_the_pom_reads_ask_for_the_whole_output():
    poms = {f"{ROOT}/apps/server/pom.xml": _pom()}

    _record, container = _read(shop_log(), argv="mvn test -Dshop.ut.skip=true", poms=poms)

    assert len(container.calls) == 2
    assert all(kwargs.get("truncate_output") is False for _, kwargs in container.calls)


def test_an_older_maven_log_with_long_plugin_names_and_no_module_path():
    lines = [
        "[INFO] Scanning for projects...",
        "[INFO] -------------------< org.example:shop-server >--------------------",
        "[INFO] --- maven-surefire-plugin:2.22.2:test (default-test) @ shop-server ---",
        "[INFO] Tests are skipped.",
        *END,
    ]
    record, _ = _read("\n".join(lines) + "\n", argv="mvn test -Dshop.ut.skip=true")

    (goal,) = record["goals"]
    assert goal["module"] == "shop-server" and "module_coordinate" not in goal
    assert (goal["cause"], goal["cause_reason"]) == ("unknown", "module_location_unknown")
    decision = switched_off_modules([_receipt(record)], CATALOG)
    assert decision["unmatched"] == [{"module": "shop-server", "reason": "module_location_unknown"}]


# --- after review: the cause is the setting that governs the execution ----------


def _plugin_pom(plugin_configuration="", executions="", properties="", profiles="",
                artifact="maven-surefire-plugin", parent=""):
    return f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
  {parent}
  <artifactId>shop-server</artifactId>
  <properties>{properties}</properties>
  <build><plugins><plugin>
    <artifactId>{artifact}</artifactId>
    <configuration>{plugin_configuration}</configuration>
    <executions>{executions}</executions>
  </plugin></plugins></build>
  <profiles>{profiles}</profiles>
</project>"""


def test_a_literal_skip_of_the_plugin_is_not_an_option_another_execution_reads():
    pom = _plugin_pom(
        plugin_configuration="<skip>true</skip>",
        executions="<execution><id>it</id><configuration>"
        "<skip>${skipIntegrationTests}</skip></configuration></execution>",
    )
    argv = "mvn test -DskipIntegrationTests=true"

    default = skip_cause(plugin="surefire", execution="default-test", argv=argv, poms=(pom,))
    it = skip_cause(plugin="surefire", execution="it", argv=argv, poms=(pom,))

    assert default == {"cause": "unknown", "cause_reason": "project_setting"}
    assert it["cause"] == "option" and it["option"] == "-DskipIntegrationTests=true"


def test_the_nearest_poms_definition_of_a_property_wins():
    module = _plugin_pom(
        properties="<ut.skip>true</ut.skip>",
        parent="<parent><artifactId>shop</artifactId></parent>",
    )
    parent = _plugin_pom(
        plugin_configuration="<skipTests>${ut.skip}</skipTests>",
        properties="<ut.skip>${all.skip}</ut.skip>",
    )

    cause = skip_cause(plugin="surefire", execution="default-test",
                       argv="mvn test -Dall.skip=true", poms=(module, parent))

    assert cause == {"cause": "unknown", "cause_reason": "project_setting"}


def test_a_reference_inside_a_profile_does_not_count():
    pom = _plugin_pom(
        plugin_configuration="<skipTests>true</skipTests>",
        profiles="<profile><id>fast</id><build><plugins><plugin>"
        "<artifactId>maven-surefire-plugin</artifactId>"
        "<configuration><skipTests>${fast}</skipTests></configuration>"
        "</plugin></plugins></build><properties><x>${fast}</x></properties></profile>",
    )

    cause = skip_cause(plugin="surefire", execution="default-test", argv="mvn test -Dfast=true",
                       poms=(pom,))

    assert cause == {"cause": "unknown", "cause_reason": "project_setting"}


def test_a_literal_skip_wins_over_mavens_own_switch_on_the_command_line():
    pom = _plugin_pom(plugin_configuration="<skip>true</skip>",
                      artifact="maven-failsafe-plugin")

    cause = skip_cause(plugin="failsafe", execution="default", argv="mvn verify -DskipITs",
                       poms=(pom,))

    assert cause == {"cause": "unknown", "cause_reason": "project_setting"}


def test_mavens_own_switch_is_the_cause_when_the_poms_set_nothing():
    pom = _plugin_pom()

    cause = skip_cause(plugin="surefire", execution="default-test", argv="mvn test -DskipTests",
                       poms=(pom,))

    assert cause == {"cause": "option", "option": "-DskipTests=true", "property": "skipTests"}


def test_a_four_step_property_chain_is_not_followed():
    three = _plugin_pom(
        plugin_configuration="<skipTests>${a}</skipTests>",
        properties="<a>${b}</a><b>${c}</b><c>${d}</c>",
    )
    four = _plugin_pom(
        plugin_configuration="<skipTests>${a}</skipTests>",
        properties="<a>${b}</a><b>${c}</b><c>${d}</c><d>${e}</d>",
    )

    assert skip_cause(plugin="surefire", argv="mvn test -Dd=true", poms=(three,))["option"] == (
        "-Dd=true"
    )
    assert skip_cause(plugin="surefire", argv="mvn test -De=true", poms=(four,)) == {
        "cause": "unknown", "cause_reason": "no_option_of_the_command"
    }


def test_a_parent_outside_the_project_is_not_read():
    poms = {
        f"{ROOT}/apps/server/pom.xml": _pom(
            skip="${shop.parent.skip}",
            parent="<parent><artifactId>outside</artifactId>"
            "<relativePath>../../../outside/pom.xml</relativePath></parent>",
        ),
        "/workspace/outside/pom.xml": _pom(
            properties="<shop.parent.skip>${shop.ut.skip}</shop.parent.skip>"
        ).replace("shop-server", "outside"),
    }

    record, container = _read(shop_log(), argv="mvn test -Dshop.ut.skip=true", poms=poms)

    (goal,) = record["goals"]
    assert goal["cause"] == "unknown"
    assert not any("/workspace/outside" in command for command in container.commands)


def test_a_parent_whose_artifact_id_differs_ends_the_chain():
    poms = {
        f"{ROOT}/apps/server/pom.xml": _pom(
            skip="${shop.parent.skip}", parent="<parent><artifactId>shop-apps</artifactId></parent>"
        ),
        f"{ROOT}/apps/pom.xml": _pom(
            properties="<shop.parent.skip>${shop.ut.skip}</shop.parent.skip>"
        ).replace("shop-server", "something-else"),
    }

    (goal,) = _read(shop_log(), argv="mvn test -Dshop.ut.skip=true", poms=poms)[0]["goals"]

    assert (goal["cause"], goal["cause_reason"]) == ("unknown", "no_option_of_the_command")


def test_a_large_reactor_reads_every_modules_pom_in_a_few_commands():
    modules = [
        _module(f"m{i:02d}", f"m{i:02d}/pom.xml", [("surefire", "test", "default-test", SKIPPED)])
        for i in range(60)
    ]
    parent = _pom(properties="<shop.ut.skip>${shop.test.skip}</shop.ut.skip>").replace(
        "shop-server", "shop"
    )
    poms = {f"{ROOT}/pom.xml": parent}
    for i in range(60):
        poms[f"{ROOT}/m{i:02d}/pom.xml"] = (
            f"<project><parent><artifactId>shop</artifactId></parent>"
            f"<artifactId>m{i:02d}</artifactId></project>"
        )

    record, container = _read(_log(*modules), argv="mvn test -Dshop.test.skip=true", poms=poms)

    assert [goal["cause"] for goal in record["goals"]] == ["option"] * 60
    assert {goal["option"] for goal in record["goals"]} == {"-Dshop.test.skip=true"}
    reads = [command for command in container.commands if "@@SAG-POM" in command]
    assert len(reads) <= 4


def test_a_read_budget_that_runs_out_leaves_the_cause_not_known(monkeypatch):
    monkeypatch.setattr(skipped_test_goals, "MAX_POM_COMMANDS", 0)
    poms = {f"{ROOT}/apps/server/pom.xml": _pom()}

    (goal,) = _read(shop_log(), argv="mvn test -Dshop.ut.skip=true", poms=poms)[0]["goals"]
    assert (goal["cause"], goal["cause_reason"]) == ("unknown", "pom_reads_exhausted")
    (switch,) = _read(shop_log(), argv="mvn test -DskipTests", poms=poms)[0]["goals"]
    assert switch["option"] == "-DskipTests=true"


# --- after review: which modules, and where to run them -------------------------


def test_a_failsafe_skip_names_the_verify_action_and_the_skipping_runs_directory():
    first = _receipt(
        {"state": STATE_NONE, "test_goal_executions": 1}, sequence=2, rows=("core",),
        working_directory="/workspace/other", domain_id="/workspace/other",
    )
    record = _skipped_record(("apps/server", BY_OPTION))
    record["goals"][0].update(plugin="failsafe", goal="integration-test", execution="default")
    second = _receipt(record, sequence=3, rows=("core",))

    decision = switched_off_modules([first, second], CATALOG, project_root=ROOT)

    assert decision["test_action"] == "verify"
    assert decision["working_directory"] == ROOT
    assert f"build(action='verify', working_directory='{ROOT}')" in refusal_guidance(decision)


def test_a_later_run_from_the_modules_own_directory_clears_it():
    skipped = _receipt(_skipped_record(("core", BY_OPTION)), domain_id=None)
    later = _receipt(
        {"state": STATE_NONE, "test_goal_executions": 1}, sequence=4, domain_id=None,
        working_directory=f"{ROOT}/core",
        reports=("target/surefire-reports/TEST-a.xml",),
    )
    later["report_delta"]["new"][0]["path"] = f"{ROOT}/core/target/surefire-reports/TEST-a.xml"
    rows_later = _receipt(
        {"state": STATE_NONE, "test_goal_executions": 1}, sequence=5, domain_id=None,
        working_directory=f"{ROOT}/core", rows=(".",),
    )

    assert switched_off_modules([skipped, later], CATALOG)["by_option"] == []
    assert switched_off_modules([skipped, rows_later], CATALOG)["by_option"] == []


def test_a_module_cleared_only_by_its_failsafe_reports():
    skipped = _receipt(_skipped_record(("apps/server", BY_OPTION)))
    later = _receipt({"state": STATE_NONE, "test_goal_executions": 1}, sequence=4,
                     reports=("apps/server/target/failsafe-reports/TEST-a.xml",))

    assert switched_off_modules([skipped, later], CATALOG)["by_option"] == []


def test_a_build_that_switched_every_test_off_is_not_the_test_command():
    build = _receipt(
        _skipped_record(("it", {"cause": "option", "option": "-DskipTests=true",
                                "property": "skipTests"})),
        sequence=2, argv="mvn clean verify -DskipTests", requested_action="verify",
        effective_action="verify",
    )
    test = _receipt(
        _skipped_record(("it", NOT_KNOWN)), sequence=3, rows=("core", "apps/server"),
    )

    decision = switched_off_modules([build, test], {**CATALOG, "it": 77})

    assert decision["by_option"] == []
    assert decision["cause_unknown"] == [{"module": "it", "declared": 77}]
    unread = _receipt({"state": STATE_UNKNOWN, "reason": "parallel_build"}, sequence=2,
                      argv="mvn -T 1C verify -DskipTests")
    ran = _receipt({"state": STATE_NONE, "test_goal_executions": 3}, sequence=3,
                   rows=("core",))
    assert switched_off_modules([unread, ran], CATALOG)["state"] == "known"


def test_goals_past_the_records_bound_make_the_answer_not_known():
    record = _skipped_record(*[(f"m{i}", BY_OPTION) for i in range(200)],
                             modules=tuple(f"m{i}" for i in range(200)))
    record["test_goal_executions"] = 300
    record["goals_total"] = 300

    decision = switched_off_modules([_receipt(record)], CATALOG)

    assert decision["state"] == "unknown"
    assert decision["unknown"] == [
        {"receipt_id": "inv-maven-1-abcdef123456-0003", "reason": "goals_cut"}
    ]
    assert "more test goals than SAG records" in data_notes(decision)[-1]


ROOT_GOAL = {"cause": "option", "option": "-Dmaven.test.skip=true",
             "property": "maven.test.skip"}


def test_a_single_module_projects_root_is_matched_against_the_catalogs_unnamed_tests():
    record = _skipped_record((".", ROOT_GOAL), modules=(".",))

    decision = switched_off_modules([_receipt(record)], {}, root_declared=473,
                                    project_root=ROOT)

    assert decision["by_option"] == [{"module": ".", "declared": 473}]
    assert decision["unmatched"] == []
    assert switch_off_sentence(decision) == (
        "the test command's option `-Dmaven.test.skip=true` switched off the tests of 1 "
        "module that declares tests: the root module (473 declared)"
    )


def test_a_root_the_catalog_does_not_count_apart_is_unmatched_with_its_own_reason():
    record = _skipped_record((".", ROOT_GOAL), modules=(".",))

    unknown_root = switched_off_modules([_receipt(record)], {}, project_root=ROOT)
    empty_root = switched_off_modules([_receipt(record)], CATALOG, root_declared=0,
                                      project_root=ROOT)

    assert unknown_root["unmatched"] == [{"module": ".", "reason": "catalog_root_uncounted"}]
    assert "could not be read" not in data_notes(unknown_root)[0]
    assert empty_root["by_option"] == [] and empty_root["unmatched"] == []


# --- after review: the sentences, in full ---------------------------------------


def _decision(count, options, *, catalog_size=None):
    catalog = {f"m{i:02d}": 100 - i for i in range(catalog_size or count)}
    goals = [
        (f"m{i:02d}", {"cause": "option", "option": options[i % len(options)],
                       "property": options[i % len(options)][2:].split("=")[0]})
        for i in range(count)
    ]
    record = _skipped_record(*goals, modules=tuple(f"m{i:02d}" for i in range(count)))
    record["test_goal_executions"] = count
    return switched_off_modules([_receipt(record)], catalog)


def test_the_sentences_with_two_options_and_six_modules():
    decision = _decision(6, ["-Da=true", "-Db=true"])

    listed = (
        "`m00` (100 declared), `m01` (99 declared), `m02` (98 declared), `m03` (97 declared), "
        "`m04` (96 declared) and 1 more"
    )
    assert switch_off_sentence(decision) == (
        "the test command's options `-Da=true` and `-Db=true` switched off the tests of 6 "
        f"modules that declare tests: {listed}"
    )
    assert refusal_guidance(decision) == (
        f"Test phase not closed yet: {switch_off_sentence(decision)}. Maven printed 'Tests are "
        "skipped.' for the test goal of each, and no test result of this run comes from them. "
        "Either run those modules' tests (the harness's own action build(action='test', "
        f"working_directory='{ROOT}') adds no such option), or claim done again and say in "
        "key_results why they cannot run here. This is said once; the next claim is graded "
        "as usual."
    )


def test_more_modules_than_a_decision_lists_are_counted():
    decision = _decision(60, ["-Da=true"])

    assert len(decision["by_option"]) == 50 and decision["by_option_total"] == 60
    validate_switched_off(decision)
    assert switch_off_sentence(decision).endswith("`m04` (96 declared) and 55 more")
    assert "60 modules that declare tests" in switch_off_sentence(decision)


def test_a_decision_the_record_cannot_carry_is_refused():
    good = _decision(1, ["-Da=true"])
    for bad in (
        {**good, "options": []},
        {**good, "test_action": "install"},
        {**good, "by_option": [{"module": "m00", "declared": 1, "options": ["-Da=true"]}]},
        {**good, "by_option": [], "options": ["-Da=true"]},
    ):
        with pytest.raises(ValueError):
            validate_switched_off(bad)


@pytest.mark.parametrize(
    "result, log_path",
    [
        ({"dispatch_status": "completed_detached", "exit_code": 0, "full_output": "head…tail",
          "dispatch": {"job_id": "0123456789ab", "log_path": "/tmp/sag_jobs/0123456789ab.log"}},
         "/tmp/sag_jobs/0123456789ab.log"),
        ({"exit_code": 0, "output": "[INFO] BUILD SUCCESS"}, None),
    ],
)
def test_the_maven_tools_receipt_reads_the_jobs_own_log_when_it_kept_one(
    monkeypatch, result, log_path
):
    import sag.tools.internal.maven_tool as maven_tool
    from sag.tools.internal.maven_tool import MavenTool

    seen = {}
    monkeypatch.setattr(maven_tool, "snapshot_reports", lambda *a, **k: {})
    monkeypatch.setattr(maven_tool, "record_invocation", lambda *a, **k: seen.update(k) or {})
    tool = MavenTool.__new__(MavenTool)
    tool.orchestrator = type("Orch", (), {"execute_command": lambda self, *_a, **_k: {}})()

    tool._record_invocation_receipt(
        requested_action="test", effective_action="test", argv="mvn test",
        working_directory=ROOT, attempt=1, result=result, before={},
    )

    assert seen["job_log_path"] == log_path


def test_mavens_own_switch_names_itself_when_only_a_profile_could_explain_the_skip():
    pom = _plugin_pom(
        plugin_configuration="<skipTests>${ut.skip}</skipTests>",
        properties="<ut.skip>false</ut.skip>",
        profiles="<profile><id>quick</id><activation><property><name>skipTests</name>"
        "</property></activation><properties><ut.skip>true</ut.skip></properties></profile>",
    )

    switch = skip_cause(plugin="surefire", execution="default-test",
                        argv="mvn install -DskipTests", poms=(pom,))
    other = skip_cause(plugin="surefire", execution="default-test",
                       argv="mvn install -Dquick=true", poms=(pom,))

    assert switch == {"cause": "option", "option": "-DskipTests=true", "property": "skipTests"}
    assert other == {"cause": "unknown", "cause_reason": "no_option_of_the_command"}
