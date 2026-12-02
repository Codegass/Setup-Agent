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

import pytest

import sag.agent.job_obligations as job_obligations
from sag.agent.physical_validator import _newest_class_mtime_command
from sag.runtime import job_log
from sag.tools.internal import maven_tool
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
        f"tail -c {job_log.TAIL_BYTES} {LOG}",
        job_log.scope_command(LOG),
    ]
    # The scope pass did not answer here, so the result carries no scope.
    assert "log_scope" not in result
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
            if command == job_log.scope_command(LOG_PATH):
                # The pass for the task rows of the whole log does not answer.
                return {"success": False, "exit_code": 2, "output": ""}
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


# --- after review: a log read in part is said to be read in part, everywhere --
#
# The rule above bounds what is READ. What a parser needs from the unread
# middle (Maven's project headers, Gradle's task rows) is fetched by one more
# bounded pass that keeps only those lines, so a module list stays whole; when
# that pass fails, the list is withheld and the receipt says the log was
# truncated. A count summed over the text read is never presented as the
# build's, and the benchmark export never calls such a log complete.


def _small_bounds(monkeypatch, *, limit=4096, head=1024, scope_max=None):
    monkeypatch.setattr(job_log, "LIMIT_BYTES", limit)
    monkeypatch.setattr(job_log, "HEAD_BYTES", head)
    monkeypatch.setattr(job_log, "TAIL_BYTES", limit - head)
    if scope_max is not None:
        monkeypatch.setattr(job_log, "SCOPE_MAX_BYTES", scope_max)


def _shell(command, path):
    # Bytes decoded as they are: a carriage return in the log reaches the
    # reader as it would from the container, not turned into a newline.
    done = subprocess.run(
        ["/bin/bash", "-c", command.replace(LOG, shlex.quote(str(path)))],
        capture_output=True,
        timeout=30,
    )
    output = done.stdout.decode("utf-8", "replace")
    return {"success": done.returncode == 0, "exit_code": done.returncode, "output": output}


class _RealLog:
    """Every command naming the log runs under bash against a real file."""

    def __init__(self, path, *, refuse=()):
        self.path = path
        self.refuse = tuple(refuse)
        self.commands = []

    def execute_control_command(self, command, **_kwargs):
        self.commands.append(command)
        if any(word in command for word in self.refuse):
            return {"success": False, "exit_code": 2, "output": ""}
        return _shell(command, self.path)


def _filler(modules, index, filler):
    # Every module's lines but the last one's are long: the first header is
    # in the head, the last in the tail, the others in the unread middle, as
    # in the reviewers' reproduction.
    return filler if index < len(modules) - 1 else 0


def _maven_reactor_log(modules, *, filler=120):
    lines = ["[INFO] Scanning for projects..."]
    for index, module in enumerate(modules, 1):
        lines.append(f"[INFO] Building {module} 1.0 [{index}/{len(modules)}]")
        lines.append(f"[INFO] Building jar: /w/{module}/target/{module}.jar")
        lines += [
            f"[INFO] compiling {module} source file number {k}"
            for k in range(_filler(modules, index - 1, filler))
        ]
        lines.append("[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0")
    lines.append("[INFO] " + "-" * 72)
    lines.append("[INFO] Reactor Summary for parent 1.0:")
    lines += [f"[INFO] {module} ........................ SUCCESS [  1.000 s]" for module in modules]
    lines += ["[INFO] " + "-" * 72, "[INFO] BUILD SUCCESS", "[INFO] " + "-" * 72]
    return "\n".join(lines) + "\n"


def _gradle_task_log(modules, *, filler=120):
    lines = []
    for index, module in enumerate(modules):
        lines.append(f"> Task :{module}:compileJava")
        lines += [
            f"compiling {module} source file number {k}"
            for k in range(_filler(modules, index, filler))
        ]
        lines.append(f"> Task :{module}:test")
    lines.append("BUILD SUCCESSFUL in 41m 3s")
    return "\n".join(lines) + "\n"


MODULES = ["mod-a", "mod-b", "mod-c"]


def test_the_bounded_read_runs_under_a_real_shell_and_reads_the_same_bytes_twice(
    tmp_path, monkeypatch
):
    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_text(_maven_reactor_log(MODULES))
    size = path.stat().st_size
    container = _RealLog(path)

    first = job_log.read_job_log(
        container.execute_control_command,
        LOG,
        succeeded=lambda r: r["exit_code"] == 0,
        with_scope=True,
    )
    second = job_log.read_job_log(
        container.execute_control_command,
        LOG,
        succeeded=lambda r: r["exit_code"] == 0,
        with_scope=True,
    )

    raw = path.read_bytes()
    assert first.truncated is True and first.size_bytes == size
    assert first.text == second.text
    assert first.text.startswith(raw[:1024].decode())
    assert job_log.omission_line(size) in first.text
    assert first.text.endswith(raw[-3072:].decode())
    assert job_log.truncated_log_size(first.text) == size
    assert job_log.truncated_log_size(raw.decode()) is None
    # The scope text keeps every header from the unread middle, in order.
    headers = [line for line in first.scope_text.splitlines() if " Building mod-" in line and "[" in line]
    assert [header.split()[2] for header in headers] == MODULES
    assert "Building mod-b" not in first.text


def test_a_maven_reactor_from_a_truncated_log_keeps_its_module_list(tmp_path, monkeypatch):
    from sag.tools.internal.maven_tool import _reactor_receipt_fields

    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_text(_maven_reactor_log(MODULES))
    container = _RealLog(path)

    read = job_obligations._read_job_log(container, LOG, with_scope=True)

    # The text read alone loses mod-b's header (the reviewers' reproduction).
    assert _reactor_receipt_fields(read.text)["module_outcomes"] == []
    fields = _reactor_receipt_fields(read.scope_text)
    assert [row["module"] for row in fields["module_outcomes"]] == MODULES
    assert "declared_omissions" not in fields


def _settled_with_real_log(monkeypatch, tmp_path, text, *, tool, refuse=()):
    from test_job_settlement import LOG_PATH, _orchestrator, _receipts, _with_obligation

    from sag.agent.job_obligations import settle_open_obligations

    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_text(text)
    overrides = {"tool": tool}
    if tool == "maven":
        overrides["argv"] = "/workspace/polaris/mvnw test"
    orchestrator = _with_obligation(_orchestrator(), **overrides)
    inner = orchestrator.filesystem

    class RealLog:
        def __getattr__(self, name):
            return getattr(inner, name)

        def __call__(self, command, **kwargs):
            if LOG_PATH in command:
                if any(word in command for word in refuse):
                    return {"success": False, "exit_code": 2, "output": ""}
                return _shell(command.replace(LOG_PATH, LOG), path)
            return inner(command, **kwargs)

    orchestrator.filesystem = RealLog()
    settle_open_obligations(orchestrator)
    (receipt,) = _receipts(orchestrator)
    return receipt


def _omission(receipt, field="module_outcomes"):
    return [entry for entry in receipt.get("evidence_omissions") or () if entry["field"] == field]


def test_settlement_of_a_truncated_maven_log_keeps_the_module_list(tmp_path, monkeypatch):
    receipt = _settled_with_real_log(
        monkeypatch, tmp_path, _maven_reactor_log(MODULES), tool="maven"
    )

    assert [row["module"] for row in receipt["module_outcomes"]] == MODULES
    assert _omission(receipt) == []


def test_settlement_of_a_truncated_maven_log_whose_scope_pass_failed_says_truncated(
    tmp_path, monkeypatch
):
    receipt = _settled_with_real_log(
        monkeypatch, tmp_path, _maven_reactor_log(MODULES), tool="maven", refuse=("grep",)
    )

    assert "module_outcomes" not in receipt
    assert _omission(receipt) == [
        {"field": "module_outcomes", "status": "unavailable", "reasons": ["job_log_truncated"]}
    ]


def test_settlement_of_a_truncated_gradle_log_keeps_rows_from_the_middle(tmp_path, monkeypatch):
    receipt = _settled_with_real_log(
        monkeypatch, tmp_path, _gradle_task_log(MODULES), tool="gradle"
    )

    assert [row["module"] for row in receipt["module_outcomes"]] == MODULES
    assert _omission(receipt) == []


def test_a_truncated_gradle_log_with_no_rows_read_still_says_truncated(tmp_path, monkeypatch):
    # Every task row is in the unread middle and the scope pass fails: the
    # empty list must not read like a build that printed none.
    filler = "\n".join(f"line {k} of a long build log" for k in range(200))
    text = f"{filler}\n" + _gradle_task_log(MODULES, filler=0) + f"{filler}\n" * 2
    receipt = _settled_with_real_log(monkeypatch, tmp_path, text, tool="gradle", refuse=("grep",))

    assert "module_outcomes" not in receipt
    assert _omission(receipt) == [
        {"field": "module_outcomes", "status": "unavailable", "reasons": ["job_log_truncated"]}
    ]


# --- the in-line receipt reads the same scope -------------------------------


def _collected(text, *, scope):
    return {
        "full_output": text,
        "output": text,
        "log_truncated": True,
        "log_size_bytes": 99_000_000,
        **({"log_scope": scope} if scope is not None else {}),
    }


def test_the_in_line_maven_receipt_reads_the_scope_of_a_truncated_log():
    from sag.tools.internal.maven_tool import _reactor_receipt_fields_for

    scope = _maven_reactor_log(MODULES, filler=0)
    fields = _reactor_receipt_fields_for(_collected("[INFO] BUILD SUCCESS\n", scope=scope))
    assert [row["module"] for row in fields["module_outcomes"]] == MODULES

    withheld = _reactor_receipt_fields_for(_collected(scope, scope=None))
    assert withheld["module_outcomes"] == []
    assert withheld["declared_omissions"] == [
        {"field": "module_outcomes", "status": "unavailable", "reasons": ["job_log_truncated"]}
    ]


def test_the_in_line_gradle_receipt_reads_the_scope_of_a_truncated_log():
    from sag.tools.internal.gradle_tool import _gradle_receipt_scope

    scope = _gradle_task_log(MODULES, filler=0) + "> Task :mod-d:test FROM-CACHE\n"
    outcomes, cached, omissions = _gradle_receipt_scope(
        _collected("> Task :mod-a:test\n", scope=scope), "/w"
    )
    assert [row["module"] for row in outcomes] == [*MODULES, "mod-d"]
    assert cached == ["/w/mod-d/build/test-results/test"]
    assert omissions == []

    outcomes, cached, omissions = _gradle_receipt_scope(
        _collected("> Task :mod-a:test\n> Task :mod-c:test FROM-CACHE\n", scope=None), "/w"
    )
    assert outcomes == [] and cached == []
    assert omissions == [
        {"field": "module_outcomes", "status": "unavailable", "reasons": ["job_log_truncated"]}
    ]

    whole = {"full_output": scope, "output": scope}
    outcomes, cached, omissions = _gradle_receipt_scope(whole, "/w")
    assert len(outcomes) == 4 and omissions == []


# --- counts from a truncated log ---------------------------------------------


def test_maven_failure_and_error_counts_from_a_truncated_log_are_withheld_too():
    tool = MavenTool.__new__(MavenTool)
    tool._pending_invocation_receipt = {}
    # The partial sum says no failure; the unread middle may hold some.
    analysis = tool._analyze_maven_output(
        "[INFO] Tests run: 30, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n", 0
    )
    tool._prefer_current_report_counts(analysis)
    job_log.withhold_truncated_log_counts(
        analysis,
        {"log_truncated": True},
        counts_key="tests_run",
        derived_keys=maven_tool._DERIVED_COUNT_KEYS,
    )

    assert analysis["tests_run"] is None
    assert analysis["test_failure_count"] is None
    assert analysis["test_error_count"] is None
    assert analysis["log_test_failure_count"] == 0

    MavenTool._decide_ignored_test_failures(analysis, auto_ignore_test_failures=True)
    assert analysis["build_success"] is False
    assert analysis["ignored_test_failures_undecided"] is True


@pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")
def test_a_maven_result_from_a_truncated_log_shows_no_console_total(monkeypatch):
    import test_maven_report_feedback as feedback

    native_override = {"log_truncated": True, "log_size_bytes": 533_011_304}
    original = feedback.FakeBuildToolOrchestrator

    class Truncated(original):
        def __init__(self, native):
            native.update(native_override)
            super().__init__(native)

    monkeypatch.setattr(feedback, "FakeBuildToolOrchestrator", Truncated)
    result = feedback.execute_with_metadata({"receipt_id": "test-no-current-reports"}, detached=True)

    assert result.test_stats is None
    analysis = result.metadata["analysis"]
    assert analysis["test_failure_count"] is None and analysis["test_error_count"] is None
    assert analysis["log_tests_run"]["total"] == 32
    assert "Console test summary: 32" not in result.output
    assert "only its first and last parts were read" in result.output


def test_a_gradle_result_from_a_truncated_log_shows_no_console_total(monkeypatch):
    import test_gradle_report_feedback as feedback

    original = feedback.FakeBuildToolOrchestrator

    class Truncated(original):
        def __init__(self, native):
            native.update({"log_truncated": True, "log_size_bytes": 533_011_304})
            super().__init__(native)

    monkeypatch.setattr(feedback, "FakeBuildToolOrchestrator", Truncated)
    result = feedback.execute_with_metadata({"receipt_id": "no-current-reports"}, detached=True)

    assert result.test_stats is None
    assert "Console test summary: 2" not in result.output
    assert "only its first and last parts were read" in result.output


# --- the output store and the benchmark export -------------------------------


def test_the_output_store_does_not_call_a_truncated_text_the_full_log():
    from sag.tools.internal.build_utils import preserved_build_log

    text = "head\n" + job_log.omission_line(533_011_304) + "\ntail"
    _stored, metadata = preserved_build_log(
        text,
        {"log_path": "/tmp/sag_jobs/0123456789ab.log", "log_truncated": True, "log_size_bytes": 533_011_304},
    )

    assert metadata["full_log_bytes"] == 533_011_304
    assert metadata["output_storage_truncated"] is True
    assert "full_log_sha256" not in metadata
    assert metadata["stored_bytes"] == len(text.encode())


def test_a_truncated_log_is_not_exported_as_a_complete_log(tmp_path, monkeypatch):
    import sag.benchmark.sag_adapter as sag_adapter
    from test_benchmark_sag_adapter import prepare

    from sag.benchmark.recorder import load_json
    from sag.benchmark.requirements import bound_file

    _run, _spec, _protocol, _retained, _closed, base, export = prepare(tmp_path)
    text = "BUILD\n" + job_log.omission_line(533_011_304) + "\nSUCCESS"
    monkeypatch.setattr(sag_adapter, "_bound_output", lambda *_a, **_k: text)

    _paths, record, _score = export()

    invocation = load_json(bound_file(base, record["invocations"][0]))
    assert invocation["log_complete"] is False
    assert any("533011304 bytes" in error for error in invocation["adapter_errors"])


def test_an_absence_check_on_a_truncated_log_proves_no_test_failure_exit(monkeypatch):
    from sag.agent import evidence_assessments

    receipt = {"receipt_id": "r-1", "exit_code": 1}
    text = "[ERROR] Failed to execute goal x\n" + job_log.omission_line(533_011_304) + "\n"
    calls = []
    original = evidence_assessments.test_outcome_diagnostics_complete

    def spy(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(evidence_assessments, "test_outcome_diagnostics_complete", spy)

    assert evidence_assessments.test_failure_exits(receipt, text) == []
    # It is refused for the truncation, before any receipt question is asked.
    assert calls == []


# --- after the review check: what was still open ------------------------------


def _truncated_read(tmp_path, monkeypatch, text):
    """The real head-and-tail read and scope pass of ``text`` under small bounds."""

    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_bytes(text.encode())
    container = _RealLog(path)
    read = job_obligations._read_job_log(container, LOG, with_scope=True)
    assert read.truncated is True
    return read, container


@pytest.mark.parametrize("separator", ["\r", " ", "\x0c"])
def test_a_scope_line_holding_another_line_separator_keeps_the_scope(
    tmp_path, monkeypatch, separator
):
    # Maven without -B prints download progress ending in a carriage return,
    # so the next message shares its line; grep splits lines on "\n" only.
    from sag.tools.internal.maven_tool import _reactor_receipt_fields

    text = _maven_reactor_log(MODULES).replace(
        "[INFO] Building jar: /w/mod-b/",
        f"Progress (1): 4.1 kB{separator}[INFO] Building jar: /w/mod-b/",
    )
    read, _container = _truncated_read(tmp_path, monkeypatch, text)

    assert read.scope_text is not None
    assert f"4.1 kB{separator}[INFO] Building jar: /w/mod-b/" in read.scope_text
    fields = _reactor_receipt_fields(read.scope_text)
    assert [row["module"] for row in fields["module_outcomes"]] == MODULES


def test_a_reader_that_keeps_only_the_text_runs_no_scope_pass(tmp_path, monkeypatch):
    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_text(_maven_reactor_log(MODULES))
    container = _RealLog(path)

    text = job_obligations._read_complete_log(container, LOG)

    assert job_log.truncated_log_size(text) == path.stat().st_size
    assert not any("grep" in command for command in container.commands)
    read = job_obligations._read_job_log(container, LOG)
    assert read.truncated is True and read.scope_text is None
    assert not any("grep" in command for command in container.commands)


def test_the_collected_result_carries_the_scope_when_the_pass_answers(tmp_path, monkeypatch):
    from sag.docker_orch.orch import DockerOrchestrator

    _small_bounds(monkeypatch)
    path = tmp_path / "job.log"
    path.write_text(_maven_reactor_log(MODULES))
    container = _RealLog(path)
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
        "log_size": path.stat().st_size,
    }

    result = orchestrator.collect_detached_result(handle, poll)

    assert result["log_truncated"] is True
    assert "Building mod-b" not in result["full_output"]
    headers = [line.split()[2] for line in result["log_scope"].splitlines() if "] Building mod-" in line]
    assert headers == MODULES


def _truncated_text_and_scope(tmp_path, monkeypatch, modules=MODULES):
    read, _container = _truncated_read(tmp_path, monkeypatch, _maven_reactor_log(modules))
    return read.text, read.scope_text, read.size_bytes


def test_the_in_line_maven_analysis_reads_the_scope_of_a_truncated_log(tmp_path, monkeypatch):
    # The receipt already read the scope; the same call's analysis (which
    # feeds the test summary and the report's module metrics) must too.
    from sag.tools.internal.maven_tool import _apply_reactor_scope

    text, scope, size = _truncated_text_and_scope(tmp_path, monkeypatch)
    tool = MavenTool.__new__(MavenTool)
    analysis = tool._analyze_maven_output(text, 0)
    assert analysis["reactor_scope_issues"] == ["project_headers_span_builds"]

    result = {"full_output": text, "log_truncated": True, "log_size_bytes": size, "log_scope": scope}
    _apply_reactor_scope(analysis, result)
    assert analysis["reactor_scope_issues"] == []
    assert [row["module"] for row in analysis["reactor_summary"]] == MODULES
    assert [block["row_count"] for block in analysis["reactor_summary_blocks"]] == [3]

    withheld = tool._analyze_maven_output(text, 0)
    _apply_reactor_scope(withheld, {"full_output": text, "log_truncated": True})
    assert withheld["reactor_scope_issues"] == ["job_log_truncated"]

    whole = tool._analyze_maven_output(scope, 0)
    before = dict(whole)
    _apply_reactor_scope(whole, {"full_output": scope})
    assert whole == before


@pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")
def test_a_maven_call_on_a_truncated_log_analyses_its_reactor_from_the_scope(
    tmp_path, monkeypatch
):
    import test_maven_report_feedback as feedback

    text, scope, size = _truncated_text_and_scope(tmp_path, monkeypatch)
    original = feedback.FakeBuildToolOrchestrator

    class Truncated(original):
        def __init__(self, native):
            native.update(log_truncated=True, log_size_bytes=size, log_scope=scope)
            super().__init__(native)

    monkeypatch.setattr(feedback, "FakeBuildToolOrchestrator", Truncated)
    result = feedback.execute_with_metadata(
        {"receipt_id": "test-no-current-reports"}, detached=True, output_override=text
    )

    analysis = result.metadata["analysis"]
    assert analysis["reactor_scope_issues"] == []
    assert [row["module"] for row in analysis["reactor_summary"]] == MODULES


def test_the_maven_receipt_of_a_truncated_log_takes_its_modules_from_the_scope(
    tmp_path, monkeypatch
):
    text, scope, size = _truncated_text_and_scope(tmp_path, monkeypatch)
    recorded = {}
    monkeypatch.setattr(maven_tool, "snapshot_reports", lambda *_a, **_k: {})
    monkeypatch.setattr(
        maven_tool, "record_invocation", lambda *_a, **kwargs: recorded.update(kwargs) or {}
    )
    tool = MavenTool.__new__(MavenTool)
    tool.orchestrator = type("O", (), {"execute_command": staticmethod(lambda *_a, **_k: {})})()

    for result, expected, omissions in (
        ({"full_output": text, "log_truncated": True, "log_size_bytes": size, "log_scope": scope},
         MODULES, None),
        ({"full_output": text, "log_truncated": True, "log_size_bytes": size}, [],
         [job_log.truncated_scope_omission()]),
    ):
        recorded.clear()
        tool._record_invocation_receipt(
            requested_action="test",
            effective_action="test",
            argv="mvn test",
            working_directory="/w",
            attempt=1,
            result={"exit_code": 0, "lifecycle_state": "finished", **result},
            before={},
        )
        assert [row["module"] for row in recorded["module_outcomes"]] == expected
        assert recorded.get("declared_omissions") == omissions


@pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")
def test_the_gradle_receipt_of_a_truncated_log_takes_its_modules_from_the_scope(monkeypatch):
    from test_invocation_receipts import argv_contract_authority
    from test_maven_gradle_tool_contracts import FakeBuildToolOrchestrator, FakeOutputStorage

    from sag.tools.internal.gradle_tool import GradleTool

    text = "> Task :mod-a:test\n[SAG: middle]\nBUILD SUCCESSFUL in 1s"
    scope = _gradle_task_log(MODULES, filler=0)
    native = {
        "output": text,
        "full_output": text,
        "exit_code": 0,
        "runner_dispatched": True,
        "dispatch_status": "completed_detached",
        "dispatch": {"job_id": "0123456789ab"},
        "lifecycle_state": "finished",
        "log_truncated": True,
        "log_size_bytes": 533_011_304,
        "log_scope": scope,
    }
    orchestrator = FakeBuildToolOrchestrator(native)
    orchestrator.monitored_result = native
    tool = GradleTool(orchestrator)
    tool.output_storage = FakeOutputStorage("output_gradle_scope")
    captured = {}

    def capture(**kwargs):
        captured.update(kwargs)
        tool._pending_invocation_receipt = {"receipt_id": "no-current-reports"}

    tool._record_invocation_receipt = capture
    with argv_contract_authority(
        executor="gradle", action="build", expected_argv="--build-cache build",
        cwd="/workspace/project",
    ):
        tool.execute(tasks="build", working_directory="/workspace/project")

    assert [row["module"] for row in captured["module_outcomes"]] == MODULES
    assert list(captured["scope_omissions"]) == []


@pytest.mark.usefixtures("facade_contract_authority", "exact_internal_runner_authority")
def test_ignored_test_failures_on_a_truncated_log_are_said_to_be_undecided():
    from test_maven_gradle_tool_contracts import FakeBuildToolOrchestrator

    orchestrator = FakeBuildToolOrchestrator(
        {
            "output": "\n".join(
                [
                    "[INFO] --- maven-surefire-plugin:3.5.5:test (default-test) @ demo ---",
                    "[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0",
                    job_log.omission_line(533_011_304),
                    "[INFO] BUILD SUCCESS",
                ]
            ),
            "exit_code": 0,
            "log_truncated": True,
            "log_size_bytes": 533_011_304,
        }
    )
    tool = MavenTool(orchestrator)
    tool._record_test_summary = lambda *args, **kwargs: None

    result = tool.execute(command="test", fail_at_end=True, working_directory="/workspace/project")

    assert result.succeeded is False
    assert result.error_code == "TEST_OUTCOME_UNDECIDED"
    assert result.metadata["analysis"]["ignored_test_failures_undecided"] is True
    assert "build failed with exit code 0" not in result.error
    assert "Maven exited with code 0" in result.error
    assert "test failures ignored" in result.error
    assert "could not decide whether any test failed" in result.error
    assert "only its first and last parts were read" in result.error
    assert "The stored full Maven output is the source of truth for the failure" not in (
        result.suggestions or []
    )


def _summary_cut_log(modules):
    """A reactor log whose tail starts among the summary's rows."""

    text = _maven_reactor_log(modules, filler=40)
    rows = [f"[INFO] {module} ........................ SUCCESS [  1.000 s]" for module in modules]
    # Pad after the BUILD line so the tail (its last 3072 bytes) starts near
    # the middle of the third row.
    target = text.index(rows[2]) + len(rows[2]) // 2
    trailer = ""
    while len(text) + len(trailer) - 3072 < target - 13:
        trailer += f"[INFO] trailing line {len(trailer) // 27:05d}\n"
    return text + trailer, rows


def test_settlement_of_a_log_cut_inside_the_reactor_summary_records_no_module_list(
    tmp_path, monkeypatch
):
    modules = ["mod-a", "mod-b", "mod-c", "mod-d", "mod-e", "mod-f"]
    text, rows = _summary_cut_log(modules)
    raw = text.encode()
    tail_start = len(raw) - 3072
    assert raw.index(b"Reactor Summary") < raw.index(rows[2].encode()) < tail_start
    assert tail_start < raw.index(rows[3].encode())

    receipt = _settled_with_real_log(monkeypatch, tmp_path, text, tool="maven")

    assert "module_outcomes" not in receipt
    assert _omission(receipt) == [
        {
            "field": "module_outcomes",
            "status": "unavailable",
            "reasons": ["maven_reactor_summary_boundaries_unavailable"],
        }
    ]
