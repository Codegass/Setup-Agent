"""Settling a killed big build stays cheap.

iotdb's job left a 533 MB log. Settlement read it whole with ``cat`` under a
120 s limit, four times, nine minutes, and every read ended without the log;
before that, the compile-recency check ran one ``stat`` per class file, 252 s.
A log above a fixed size is now read as its head and tail with a line saying
what was not read, and the class scan is one ``find`` that hands every file to
as few ``stat`` processes as it can.
"""

from __future__ import annotations

import shlex
import subprocess

import sag.agent.job_obligations as job_obligations
from sag.agent.physical_validator import _newest_class_mtime_command
from sag.runtime import job_log
from sag.tools.internal.maven_tool import MavenTool

LOG = "/tmp/sag_jobs/big.log"


class _LogContainer:
    """Answers the size, the whole read and the head-and-tail read of one log."""

    def __init__(self, text, *, size=None):
        self.text = text
        self.size = len(text.encode()) if size is None else size
        self.commands = []

    def execute_control_command(self, command, **_kwargs):
        self.commands.append(command)
        if command == f"wc -c < {LOG}":
            return {"exit_code": 0, "output": f"{self.size}\n"}
        if command == f"cat {LOG}":
            return {"exit_code": 0, "output": self.text}
        if command.startswith(f"head -c {job_log.HEAD_BYTES} {LOG}"):
            return {
                "exit_code": 0,
                "output": "HEAD-LINES\nSAG_JOB_LOG_MIDDLE_NOT_READ\nTAIL-LINES [INFO] BUILD SUCCESS",
            }
        return {"exit_code": 1, "output": ""}


def test_a_log_above_the_bound_is_not_read_whole_and_says_so():
    container = _LogContainer("ignored", size=533_011_304)

    text = job_obligations._read_complete_log(container, LOG)

    assert f"cat {LOG}" not in container.commands
    assert text.startswith("HEAD-LINES\n[SAG: this log is 533011304 bytes;")
    assert "were not]" in text
    assert text.endswith("TAIL-LINES [INFO] BUILD SUCCESS")
    read = job_obligations._read_job_log(container, LOG)
    assert read.truncated is True
    assert read.omitted_bytes == 533_011_304 - job_log.LIMIT_BYTES


def test_a_log_within_the_bound_is_read_whole_as_before():
    container = _LogContainer("[INFO] BUILD SUCCESS\n")

    read = job_obligations._read_job_log(container, LOG)

    assert read.text == "[INFO] BUILD SUCCESS\n"
    assert read.truncated is False
    assert container.commands == [f"wc -c < {LOG}", f"cat {LOG}"]


def test_a_log_whose_size_cannot_be_read_is_read_as_before():
    class NoSize(_LogContainer):
        def execute_control_command(self, command, **kwargs):
            if command.startswith("wc -c"):
                self.commands.append(command)
                return {"exit_code": 0, "output": ""}
            return super().execute_control_command(command, **kwargs)

    read = job_obligations._read_job_log(NoSize("text"), LOG)

    assert read.text == "text" and read.truncated is False


def test_the_collected_result_of_a_big_log_is_bounded_and_marked(monkeypatch):
    from sag.docker_orch.orch import DockerOrchestrator

    container = _LogContainer("ignored")
    orchestrator = DockerOrchestrator.__new__(DockerOrchestrator)
    monkeypatch.setattr(
        orchestrator, "execute_control_command", container.execute_control_command, raising=False
    )
    handle = {
        "log_path": LOG,
        "start_accepted": True,
        "runner_dispatch_state": "accepted",
        "runner_dispatched": True,
    }
    poll = {
        "probe_success": True,
        "terminal_probe_success": True,
        "progress_probe_success": True,
        "finished": True,
        "running": False,
        "state": "finished",
        "exit_code": 0,
        "log_size": 533_011_304,
    }

    result = orchestrator.collect_detached_result(handle, poll)

    assert container.commands == [
        f"head -c {job_log.HEAD_BYTES} {LOG}; printf '\\nSAG_JOB_LOG_MIDDLE_NOT_READ\\n'; "
        f"tail -c {job_log.TAIL_BYTES} {LOG}"
    ]
    assert result["log_truncated"] is True
    assert result["log_size_bytes"] == 533_011_304
    assert "[SAG: this log is 533011304 bytes;" in result["full_output"]


def test_a_console_total_from_a_truncated_log_is_not_presented_as_the_count():
    tool = MavenTool.__new__(MavenTool)
    tool._pending_invocation_receipt = {}
    analysis = {"tests_run": {"total": 12, "failures": 0, "errors": 0, "skipped": 0}}
    tool._prefer_current_report_counts(analysis)

    job_log.withhold_truncated_log_counts(
        analysis, {"log_truncated": True}, counts_key="tests_run"
    )

    assert analysis["tests_run"] is None
    assert analysis["log_tests_run"]["total"] == 12
    assert analysis["test_stats_basis"] == "truncated_log_summary"
    assert tool._maven_test_stats(analysis) is None


def test_report_xml_counts_survive_a_truncated_log():
    analysis = {"tests_run": {"total": 40}, "test_stats_basis": "invocation_report_xml"}

    job_log.withhold_truncated_log_counts(
        analysis, {"log_truncated": True}, counts_key="tests_run"
    )

    assert analysis["tests_run"] == {"total": 40}
    assert analysis["log_truncated"] is True


# --- the class-file scan ------------------------------------------------------

OLD_GNU = "find {root} -name '*.class' -type f -exec stat -c '%Y' {{}} \\; 2>/dev/null | sort -rn | head -1"


def _stat_stand_in(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "stat-calls"
    # GNU-style `stat -c %Y FILE...`: one line per file, each file's own mtime
    # taken from its name (A-100.class -> 100), and every invocation counted.
    (bin_dir / "stat").write_text(
        "#!/bin/sh\n"
        f"echo x >> {shlex.quote(str(calls))}\n"
        "shift 2\n"
        'for f in "$@"; do b=${f##*-}; echo "${b%.class}"; done\n'
    )
    (bin_dir / "stat").chmod(0o755)
    return bin_dir, calls


def _run(command, bin_dir):
    done = subprocess.run(
        ["/bin/sh", "-c", command],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_class_scan_is_one_process_with_the_same_answer(tmp_path):
    root = tmp_path / "project"
    for index, mtime in enumerate((1700000100, 1700000300, 1700000200)):
        package = root / f"m{index}" / "target" / "classes"
        package.mkdir(parents=True)
        (package / f"C{index}-{mtime}.class").write_text("")
        (package / f"D{index}-{mtime - 50}.class").write_text("")
    bin_dir, calls = _stat_stand_in(tmp_path)

    before = _run(OLD_GNU.format(root=shlex.quote(str(root))), bin_dir)
    calls_before = len(calls.read_text().splitlines())
    calls.unlink()
    after = _run(_newest_class_mtime_command(shlex.quote(str(root)), "gnu"), bin_dir)
    calls_after = len(calls.read_text().splitlines())

    assert before == after == "1700000300\n"
    assert calls_before == 6
    assert calls_after == 1


# --- settlement of a Gradle job whose log was read in part ------------------


def test_a_gradle_module_list_from_a_truncated_log_is_withheld_and_says_why():
    from test_job_settlement import (
        LOG_PATH,
        POLARIS_LOG,
        _orchestrator,
        _receipts,
        _with_obligation,
    )

    from sag.agent.job_obligations import settle_open_obligations

    orchestrator = _with_obligation(_orchestrator())
    inner = orchestrator.filesystem

    class BigLog:
        """The same container, but the job's log is 533 MB."""

        def __getattr__(self, name):
            return getattr(inner, name)

        def __call__(self, command, **kwargs):
            if command == f"wc -c < {LOG_PATH}":
                return {"success": True, "exit_code": 0, "output": "533011304\n"}
            if command.startswith(f"head -c {job_log.HEAD_BYTES} {LOG_PATH}"):
                head, _, tail = POLARIS_LOG.partition("\n")
                return {
                    "success": True,
                    "exit_code": 0,
                    "output": f"{head}\nSAG_JOB_LOG_MIDDLE_NOT_READ\n{tail}",
                }
            if command == f"cat {LOG_PATH}":
                raise AssertionError("the whole log must not be read")
            return inner(command, **kwargs)

    orchestrator.filesystem = BigLog()

    settle_open_obligations(orchestrator)

    (receipt,) = _receipts(orchestrator)
    assert "module_outcomes" not in receipt
    assert {
        "field": "module_outcomes",
        "status": "unavailable",
        "reasons": ["job_log_truncated"],
    } in receipt["evidence_omissions"]
