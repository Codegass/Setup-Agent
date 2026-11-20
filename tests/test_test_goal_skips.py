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

from sag.agent.test_scope import (
    STATE_NONE,
    STATE_SKIPPED,
    STATE_UNKNOWN,
    read_test_goal_skips,
    scan_test_goals,
    skip_cause,
    switched_off_modules,
    goal_scan_command,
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
    """Answers the scan command with a log, and `head -c` reads of POMs."""

    def __init__(self, log=None, poms=None, *, log_fails=False):
        self.log = log
        self.poms = dict(poms or {})
        self.log_fails = log_fails
        self.commands = []

    def __call__(self, command, **_kwargs):
        self.commands.append(command)
        if "grep" in command:
            if self.log_fails or self.log is None:
                return {"success": False, "exit_code": 2, "output": "no such file"}
            import subprocess

            # The real command, run by a real shell over the synthetic log.
            completed = subprocess.run(
                ["bash", "-c", command.replace("/tmp/sag_jobs/job1.log", "/dev/stdin")],
                input=self.log.encode(),
                capture_output=True,
            )
            assert completed.returncode == 0, completed.stderr
            return {"success": True, "exit_code": 0, "output": completed.stdout.decode()}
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

    assert cause == {"cause": "unknown", "cause_reason": "no_option_of_the_command"}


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
    assert decision["by_option"] == [
        {"module": "apps/server", "declared": 900, "options": ["-Dshop.ut.skip=true"]}
    ]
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
