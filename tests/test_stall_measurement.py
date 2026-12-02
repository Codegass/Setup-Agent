"""A probe that could not measure is a wait; a killed group is given time to go.

Two attempts of the 2026-11-13 development run ended with about an hour of
budget left, and neither for a reason the record supports:

- iotdb's build was progressing (its log grew about 15 MB every 30 s). One of
  the barrier probe's three listings, the build-output ``find``, exited
  non-zero in samples 1, 6 and 7 of 7. Any one failed listing threw the whole
  sample away, and two such samples in a row were a fatal integrity failure.
- amoro's build had really frozen. The controller sealed it, sent TERM, waited
  120 s, sent KILL and checked the group ONCE, under 50 ms later, with
  ``kill -0``, which also answers for zombies. Three of its four members had
  been zombies for minutes, and the group was gone 3.2 s later.

The rules these tests pin: a partial sample may prove progress and may never
prove no-progress; a measurement that could not be made ends nothing; after
KILL the group is polled a fixed number of times and only members that are
alive count; and the model is told what the controller did.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shlex
import subprocess
from pathlib import Path

import pytest

import sag.agent.react_engine as react_engine_module
import sag.agent.stall_diagnostics as stall_diagnostics
from sag.agent.control_events import ControlEvent
from sag.agent.job_obligations import OBLIGATION_DIR
from sag.agent.stall_diagnostics import (
    StallControlResult,
    cancel_registered_process_group,
    cleanup_registered_process_group,
    collect_stall_diagnostic,
    control_stalled_job,
    diagnostic_seal_ref,
    probe_job_progress,
    seal_stall_evidence,
)
from sag.agent.verdict_finalizer import EvidenceCloseReason
from sag.utils.container_io import ContainerWriteResult

from test_dispatch_stall_window import (
    GROUP_LISTING,
    Fuse,
    _DiagnosticHarness,
    _LeaderExitHarness,
    _progress_output,
    _stall_job,
)
from test_job_settlement import DOCKER_EXEC_ID, JOB, _orchestrator, _with_obligation
from test_native_loop_engine import _engine
from sag.agent.react_llm import NativeTurn


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _ok(output=""):
    return {"exit_code": 0, "output": output}


# --- Part A: the probe keeps what it measured ---------------------------------


def test_a_partial_sample_with_log_growth_is_progress():
    harness = _DiagnosticHarness(
        progress=[_progress_output(log_size=100), _progress_output(log_size=101, artifact_complete=0)]
    )

    first = probe_job_progress(harness.execute, _stall_job())
    second = probe_job_progress(harness.execute, _stall_job(), previous=first.snapshot)

    assert first.snapshot.complete is True
    assert second.code == "progress_probe_incomplete"
    assert second.snapshot.complete is False
    assert second.snapshot.missing == ("artifact",)
    # What it did measure is kept: the log, the process state, the other two listings.
    assert second.snapshot.log_size == 101
    assert second.snapshot.process_state == "running"
    assert second.snapshot.report_sha256 == _sha("report-a")
    assert second.snapshot.artifact_sha256 == ""
    assert second.signals == ("log_growth",)
    assert second.progressing is True


def test_a_partial_sample_with_no_signal_is_not_a_no_progress_sample():
    harness = _DiagnosticHarness(
        progress=[_progress_output(), _progress_output(artifact_complete=0)]
    )

    first = probe_job_progress(harness.execute, _stall_job())
    second = probe_job_progress(harness.execute, _stall_job(), previous=first.snapshot)

    assert second.code == "progress_probe_incomplete"
    assert second.signals == ()
    assert second.snapshot.complete is False


@pytest.mark.parametrize("blind", ["first", "second"])
def test_a_partial_confirmation_sample_writes_no_seal_and_sends_no_signal(monkeypatch, blind):
    samples = (
        [_progress_output(artifact_complete=0), _progress_output()]
        if blind == "first"
        else [_progress_output(), _progress_output(report_complete=0)]
    )
    harness = _DiagnosticHarness(progress=samples)
    monkeypatch.setattr(stall_diagnostics, "write_container_text_atomic", harness.writer)
    clock = Fuse(start=0, fuse=1000)

    result = control_stalled_job(harness.execute, _stall_job(), now=clock.now, sleep=clock.sleep)

    assert result.code == "progress_unobservable"
    assert result.progress.code == "progress_probe_incomplete"
    assert result.seal is None and result.cleanup is None
    assert diagnostic_seal_ref("job-1") not in harness.files
    assert not any(command.startswith("kill -TERM") for command in harness.commands)
    assert not any(command.startswith("kill -KILL") for command in harness.commands)


def test_a_partial_confirmation_sample_that_moved_is_progress(monkeypatch):
    harness = _DiagnosticHarness(
        progress=[_progress_output(), _progress_output(log_size=500, artifact_complete=0)]
    )
    monkeypatch.setattr(stall_diagnostics, "write_container_text_atomic", harness.writer)

    result = control_stalled_job(harness.execute, _stall_job(), sleep=lambda _s: None)

    assert result.code == "progress_observed"
    assert result.progress.signals == ("log_growth",)
    assert diagnostic_seal_ref("job-1") not in harness.files


def test_a_blind_sample_cannot_hide_a_change_across_it():
    complete = probe_job_progress(
        _DiagnosticHarness(progress=[_progress_output(artifact="artifact-a")]).execute, _stall_job()
    )
    blind = probe_job_progress(
        _DiagnosticHarness(progress=[_progress_output(artifact_complete=0)]).execute,
        _stall_job(),
        previous=complete.snapshot,
    )
    known = stall_diagnostics.carry_forward_snapshot(complete.snapshot, blind.snapshot)
    changed = probe_job_progress(
        _DiagnosticHarness(progress=[_progress_output(artifact="artifact-b")]).execute,
        _stall_job(),
        previous=known,
    )

    assert known.artifact_sha256 == _sha("artifact-a")
    assert known.complete is True
    assert changed.signals == ("artifact_delta",)


def test_the_old_probe_output_still_reads_as_a_complete_sample():
    # The recorded outputs of every earlier run carry no LOG/PROCESS flags.
    harness = _DiagnosticHarness(progress=[_progress_output()])

    sample = probe_job_progress(harness.execute, _stall_job())

    assert sample.code == "observed"
    assert sample.snapshot.complete is True
    assert sample.snapshot.as_dict() == {
        "process_state": "running",
        "log_size": 100,
        "process_identity_sha256": _sha("identity-a"),
        "artifact_sha256": _sha("artifact-a"),
        "report_sha256": _sha("report-a"),
        "cpu_ticks_delta": 0,
        "process_count": 1,
        "child_count": 0,
    }


def test_a_process_listing_that_failed_is_unknown_never_terminal():
    output = (
        _progress_output()
        .replace("PROCESS_STATE:running", "PROCESS_STATE:unknown")
        .replace("PROCESS_COUNT:1", "PROCESS_COUNT:0")
        + "\nPROCESS_COMPLETE:0\nPROCESS_RC:139"
    )
    harness = _DiagnosticHarness(progress=[output])

    sample = probe_job_progress(harness.execute, _stall_job())

    assert sample.code == "progress_probe_incomplete"
    assert sample.snapshot.process_state == "unknown"
    assert "process" in sample.snapshot.missing
    assert sample.detail.get("process_rc") == "139"


# --- the real probe text, under bash, with stand-in tools --------------------


def _probe_tools(tmp_path, *, find_artifact_rc=0, ps_failures=0):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    tools = {
        # `timeout [--opt]... DURATION CMD...` runs CMD.
        "timeout": '#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift; done\nshift\nexec "$@"\n',
        "mktemp": f'#!/bin/sh\nd={shlex.quote(str(scratch))}/probe\nmkdir -p "$d"\necho "$d"\n',
        "sha256sum": '#!/bin/sh\nexec shasum -a 256 "$@"\n',
        # Every `ps` call is counted; the first `ps_failures` calls die with 139.
        "ps": (
            "#!/bin/sh\n"
            f"count_file={shlex.quote(str(state / 'ps-calls'))}\n"
            'n=$(cat "$count_file" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$count_file"\n'
            f'if [ "$n" -le {ps_failures} ]; then echo "ps: emulated crash" >&2; exit 139; fi\n'
            'case "$*" in\n'
            '  *args=*) echo "4242 1 4242 4242 java java -jar app.jar" ;;\n'
            '  *) echo "4242 4242"; echo "4300 4242" ;;\n'
            "esac\n"
        ),
        # The build-output listing prints rows and then reports a vanished entry.
        "find": (
            "#!/bin/sh\n"
            'case "$*" in\n'
            "  *'*/target/*'*)\n"
            '    printf "1.0\\t10\\t/w/target/a.class\\n"\n'
            '    echo "find: /w/target/tmp-1: No such file or directory" >&2\n'
            f"    exit {find_artifact_rc} ;;\n"
            '  *) printf "2.0\\t20\\t/w/target/surefire-reports/TEST-a.xml\\n" ;;\n'
            "esac\n"
        ),
    }
    for name, body in tools.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    return bin_dir, state


def _run_probe(tmp_path, **tools):
    bin_dir, state = _probe_tools(tmp_path, **tools)
    log = tmp_path / "job.log"
    log.write_text("x" * 123)
    job = _stall_job(log_path=str(log), working_directory=str(tmp_path))
    command = stall_diagnostics._progress_command(job_id="job-1", pid=4242, pgid=4242, job=job)
    done = subprocess.run(
        ["/bin/bash", "-c", command],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    harness = _DiagnosticHarness(progress=[done.stdout])
    sample = probe_job_progress(harness.execute, job)
    calls = int((state / "ps-calls").read_text()) if (state / "ps-calls").exists() else 0
    return done.stdout, sample, calls


def test_the_probe_under_bash_keeps_every_line_when_find_exits_1(tmp_path):
    stdout, sample, _calls = _run_probe(tmp_path, find_artifact_rc=1)

    assert "ARTIFACT_COMPLETE:0" in stdout
    assert "ARTIFACT_RC:1" in stdout
    assert "ARTIFACT_ERR:find: /w/target/tmp-1: No such file or directory" in stdout
    assert "IDENTITY_COMPLETE:1" in stdout and "REPORT_COMPLETE:1" in stdout
    assert sample.code == "progress_probe_incomplete"
    assert sample.snapshot.missing == ("artifact",)
    assert sample.snapshot.log_size == 123
    assert sample.snapshot.process_state == "running"
    assert sample.snapshot.process_count == 2
    assert sample.snapshot.report_sha256
    assert sample.detail["artifact_rc"] == "1"


def test_the_probe_under_bash_reads_a_failed_process_listing_as_unknown(tmp_path):
    # Both tries of the group's pid list die; the identity listing then works.
    stdout, sample, calls = _run_probe(tmp_path, ps_failures=2)

    assert "PROCESS_STATE:unknown" in stdout
    assert "PROCESS_STATE:terminal" not in stdout
    assert sample.snapshot.process_state == "unknown"
    assert "process" in sample.snapshot.missing
    assert calls == 3


def test_the_probe_under_bash_tries_a_failed_ps_once_more(tmp_path):
    stdout, sample, calls = _run_probe(tmp_path, ps_failures=1)

    assert sample.code == "observed", stdout
    assert sample.snapshot.complete is True
    assert sample.snapshot.process_state == "running"
    assert calls == 3  # the pid list twice, the identity listing once


# --- the identity re-check ---------------------------------------------------


class _FlakyIdentityHarness(_DiagnosticHarness):
    """The leader's `ps -o` row: the first `failures` calls die, then it answers `row`."""

    def __init__(self, *, failures, row="4242 4242 4242", **kwargs):
        super().__init__(**kwargs)
        self.failures = failures
        self.row = row

    def execute(self, command, **kwargs):
        if command == "ps -o pid=,pgid=,sid= -p 4242":
            self.commands.append(command)
            if self.failures:
                self.failures -= 1
                return {"exit_code": 139, "output": ""}
            return _ok(self.row)
        return super().execute(command, **kwargs)


def _sealed(monkeypatch, harness):
    monkeypatch.setattr(stall_diagnostics, "write_container_text_atomic", harness.writer)
    monkeypatch.setattr(
        stall_diagnostics, "compare_publish_container_text_atomic", harness.cas_writer
    )
    diagnostic = collect_stall_diagnostic(harness.execute, _stall_job())
    return seal_stall_evidence(harness.execute, diagnostic)


def test_an_identity_command_that_failed_once_is_asked_again(monkeypatch):
    harness = _FlakyIdentityHarness(failures=1)
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "killed"
    assert "kill -TERM -- -4242" in harness.commands


def test_an_identity_answer_that_differs_is_still_a_mismatch(monkeypatch):
    harness = _FlakyIdentityHarness(failures=0, row="4242 4242 9999")
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "registered_identity_unverified"
    assert "kill -TERM -- -4242" not in harness.commands


# --- Part B: after a kill, wait, and count only what is alive ----------------


def _members(rows):
    lines = [f"MEMBER:{pid} {state} 4242 {tasks}" for pid, state, tasks in rows]
    return "\n".join([*lines, f"GROUP_SCAN:{len(rows) + 7}"])


class _KillWaitHarness(_DiagnosticHarness):
    """The group's members, poll by poll, as `kill -0` and the member listing see them.

    ``after_kill`` holds one member list per poll after KILL (the last repeats);
    an empty list is a group that is gone. Before KILL the group is
    ``before_term`` until TERM and ``after_term`` after it.
    """

    def __init__(self, *, after_kill, before_term=(("4242", "S", 1),), after_term=None, **kwargs):
        super().__init__(**kwargs)
        self.after_kill_rows = [list(rows) for rows in after_kill]
        self.before_term_rows = list(before_term)
        self.after_term_rows = list(after_term) if after_term is not None else None
        self.term_sent = False
        self.kill_sent = False
        self.post_kill_checks = 0
        self.member_listings = 0

    def _rows(self, *, advance):
        if self.kill_sent:
            index = min(self.post_kill_checks, len(self.after_kill_rows) - 1)
            if advance:
                self.post_kill_checks += 1
            return self.after_kill_rows[index]
        if self.term_sent and self.after_term_rows is not None:
            return self.after_term_rows
        return self.before_term_rows

    def execute(self, command, **kwargs):
        if command == "kill -TERM -- -4242":
            self.commands.append(command)
            self.term_sent = True
            return _ok()
        if command == "kill -KILL -- -4242":
            self.commands.append(command)
            self.kill_sent = True
            return _ok()
        if command == "kill -0 -- -4242":
            self.commands.append(command)
            return {"exit_code": 0 if self._rows(advance=True) else 1, "output": ""}
        if "GROUP_SCAN" in command:
            self.commands.append(command)
            self.member_listings += 1
            if self.kill_sent:
                index = min(max(self.post_kill_checks - 1, 0), len(self.after_kill_rows) - 1)
                return _ok(_members(self.after_kill_rows[index]))
            return _ok(_members(self._rows(advance=False)))
        return super().execute(command, **kwargs)


LIVE = [("4300", "S", 1)]
ZOMBIES = [("95534", "Z", 1), ("95759", "Z", 1), ("95761", "Z", 1)]


def _stall_cleanup(monkeypatch, harness, clock, **kwargs):
    seal = _sealed(monkeypatch, harness)
    return cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, now=clock.now, sleep=clock.sleep, **kwargs
    )


def _cancel(harness, clock, **kwargs):
    return cancel_registered_process_group(
        harness.execute, _stall_job(), now=clock.now, sleep=clock.sleep, **kwargs
    )


def _cleanup_json(harness):
    return json.loads(harness.files[stall_diagnostics.diagnostic_cleanup_ref("job-1")])


@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_a_group_that_answers_three_more_polls_after_kill_is_terminal(monkeypatch, path):
    harness = _KillWaitHarness(after_kill=[LIVE, LIVE, LIVE, []])
    clock = Fuse(start=0, fuse=1000)

    if path == "stall":
        result = _stall_cleanup(monkeypatch, harness, clock, grace_seconds=0)
    else:
        result = _cancel(harness, clock, grace_seconds=0)

    assert result.code == "killed"
    assert result.group_live is False
    assert result.kill_wait_polls == 3
    assert clock.t == 3
    if path == "stall":
        record = _cleanup_json(harness)
        assert record["kill_wait_polls"] == 3
        assert record["members_left"] == []
        assert record["group_live"] is False


@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_a_group_of_zombies_after_kill_is_terminal_at_the_first_poll(monkeypatch, path):
    harness = _KillWaitHarness(after_kill=[ZOMBIES])
    clock = Fuse(start=0, fuse=1000)

    if path == "stall":
        result = _stall_cleanup(monkeypatch, harness, clock, grace_seconds=0)
    else:
        result = _cancel(harness, clock, grace_seconds=0)

    assert result.code == "killed"
    assert result.group_live is False
    assert result.kill_wait_polls == 0
    assert clock.t == 0
    assert result.members_left == ((95534, "Z"), (95759, "Z"), (95761, "Z"))
    if path == "stall":
        assert _cleanup_json(harness)["members_left"] == [
            {"pid": 95534, "state": "Z"},
            {"pid": 95759, "state": "Z"},
            {"pid": 95761, "state": "Z"},
        ]


@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_one_live_member_for_the_whole_bound_is_live_at_close_after_thirty_polls(
    monkeypatch, path
):
    harness = _KillWaitHarness(after_kill=[[*ZOMBIES, ("78590", "S", 40)]])
    clock = Fuse(start=0, fuse=100)

    if path == "stall":
        result = _stall_cleanup(monkeypatch, harness, clock, grace_seconds=0)
    else:
        result = _cancel(harness, clock, grace_seconds=0)

    assert result.code == "job_live_at_close"
    assert result.group_live is True
    assert result.kill_sent is True
    assert result.kill_wait_polls == 30
    assert clock.t == 30
    assert harness.post_kill_checks == 31
    if path == "stall":
        record = _cleanup_json(harness)
        assert record["code"] == "job_live_at_close"
        assert record["group_live"] is True
        assert {"pid": 78590, "state": "S"} in record["members_left"]


@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_a_wall_clock_that_jumps_does_not_shorten_the_waits(monkeypatch, path):
    harness = _KillWaitHarness(after_kill=[LIVE])
    slept = []
    jumps = iter(range(0, 10**9, 100_000))

    def now():
        return float(next(jumps))

    if path == "stall":
        seal = _sealed(monkeypatch, harness)
        result = cleanup_registered_process_group(
            harness.execute, _stall_job(), seal, now=now, sleep=slept.append
        )
        grace = 120
    else:
        result = cancel_registered_process_group(
            harness.execute, _stall_job(), now=now, sleep=slept.append
        )
        grace = 10

    assert result.code == "job_live_at_close"
    assert sum(slept) == grace + 30
    assert result.kill_wait_polls == 30


def test_a_group_holding_only_zombies_after_term_does_not_hold_the_grace(monkeypatch):
    harness = _KillWaitHarness(after_kill=[[]], after_term=ZOMBIES)
    clock = Fuse(start=0, fuse=1000)

    result = _stall_cleanup(monkeypatch, harness, clock)

    assert result.code == "terminated_after_term"
    assert result.kill_sent is False
    assert clock.t == 0


def test_a_zombie_leader_with_live_threads_still_counts_before_kill(monkeypatch):
    # A process whose main thread exited while others run also shows Z.
    harness = _KillWaitHarness(after_kill=[[]], after_term=[("4242", "Z", 12)])
    clock = Fuse(start=0, fuse=1000)

    result = _stall_cleanup(monkeypatch, harness, clock, grace_seconds=10, poll_seconds=5)

    assert result.code == "killed"
    assert "kill -KILL -- -4242" in harness.commands
    assert clock.t == 10


def test_a_member_listing_that_cannot_be_read_counts_the_group_as_live(monkeypatch):
    # No GROUP_SCAN line: the listing proves nothing, so `kill -0` decides.
    harness = _DiagnosticHarness()
    clock = Fuse(start=0, fuse=1000)
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, now=clock.now, sleep=clock.sleep
    )

    assert result.code == "killed"
    assert clock.t == 120


def test_the_cancel_path_kills_a_group_whose_leader_exited_in_its_session():
    harness = _LeaderExitHarness(["4300 4242 4242", "4311 4242 4242"])

    result = cancel_registered_process_group(
        harness.execute, _stall_job(), grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "killed_after_leader_exit"
    assert (result.term_sent, result.kill_sent, result.group_live) == (True, True, False)
    assert harness.commands.index(GROUP_LISTING) < harness.commands.index("kill -KILL -- -4242")


def test_the_cancel_path_keeps_the_refusal_for_a_member_in_another_session():
    harness = _LeaderExitHarness(["4300 4242 4242", "4311 4242 9000"])

    result = cancel_registered_process_group(
        harness.execute, _stall_job(), grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "identity_changed_before_kill"
    assert "kill -KILL -- -4242" not in harness.commands


def test_the_member_listing_names_proc_entries_and_never_runs_ps():
    command = stall_diagnostics._group_member_command(4242)

    assert "/proc/" in command
    assert "ps " not in command and "ps -" not in command
    assert "GROUP_SCAN" in command
    syntax = subprocess.run(["bash", "-n", "-c", command], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr


# --- the engine: a measurement that could not be made ends nothing ----------


IDENTITY = {
    "pid": 4711,
    "pgid": 4711,
    "pid_path": f"/tmp/sag_jobs/{JOB}.pid",
    "pgid_path": f"/tmp/sag_jobs/{JOB}.pgid",
    "identity_path": f"/tmp/sag_jobs/{JOB}.identity",
    "process_identity_token": "a" * 64,
}


def _engine_progress(*, log_size, artifact="artifact-a", artifact_complete=1, state="running"):
    return "\n".join(
        [
            f"JOB_ID:{JOB}",
            "PGID:4711",
            f"PROCESS_STATE:{state}",
            f"LOG_SIZE:{log_size}",
            "CPU_TICKS_DELTA:31",
            "PROCESS_COUNT:4",
            "CHILD_COUNT:3",
            "IDENTITY_COMPLETE:1",
            f"ARTIFACT_COMPLETE:{artifact_complete}",
            "REPORT_COMPLETE:1",
            f"PROCESS_IDENTITY_SHA256:{_sha('identity')}",
            f"ARTIFACT_SHA256:{_sha(artifact)}",
            f"REPORT_SHA256:{_sha('report')}",
        ]
    )


# iotdb's seven probes (main.log 70611-70830): log sizes as recorded; the
# build-output listing failed in 1, 6 and 7 and printed the same hash each time.
IOTDB = [
    (442_353_128, "0599480e", 0),
    (457_378_376, "81dda87f", 1),
    (472_549_784, "f603c58f", 1),
    (487_716_320, "bc8cacc9", 1),
    (502_756_184, "5dccd345", 1),
    (517_844_768, "0599480e", 0),
    (533_011_304, "0599480e", 0),
]


class _ScriptedGroup:
    """The control executor the barrier gets: scripted probes, the rest to the ledger."""

    def __init__(self, orchestrator, probes, *, live=True):
        self.orchestrator = orchestrator
        self.probes = list(probes)
        self.live = live
        self.commands = []

    def __call__(self, command, **kwargs):
        if "sag-job-progress" in command:
            self.commands.append("probe")
            if not self.probes:
                raise AssertionError("more probes than scripted")
            return _ok(self.probes.pop(0))
        if command.startswith("kill -"):
            self.commands.append(command)
            if command == "kill -0 -- -4711":
                return {"exit_code": 0 if self.live else 1, "output": ""}
            raise AssertionError(f"no signal is legal here: {command}")
        if "GROUP_SCAN" in command:
            self.commands.append("members")
            return _ok(_members([("4711", "S", 30)]).replace(" 4242 ", " 4711 "))
        return self.orchestrator.execute_control_command(command, **kwargs)


def _barrier_engine(monkeypatch, probes, *, after_probes=None, handoff_reason="window", live=True):
    orchestrator = _with_obligation(
        _orchestrator(exit_code=None), **IDENTITY, handoff_reason=handoff_reason
    )
    engine = _engine([NativeTurn(text="finished", tool_calls=(), model_used="m")], max_iterations=1)
    engine.orchestrator = orchestrator
    engine.config.max_wall_clock_seconds = 7_200
    engine._run_started_at = 0.0
    engine._wall_clock_cap = 7_200.0
    events = []
    engine._emit_control_event = lambda kind, payload: events.append((kind, payload))
    group = _ScriptedGroup(orchestrator, probes, live=live)
    monkeypatch.setattr("sag.runtime.container_io.resolve_control_execute", lambda _o: group)
    clock = Fuse(start=0, fuse=20_000)
    total = len(probes)

    def sleep(seconds):
        clock.sleep(seconds)
        if after_probes is not None and group.commands.count("probe") >= total:
            after_probes(orchestrator)

    return engine, events, group, clock, sleep


def _finish(orchestrator, exit_code=0):
    orchestrator.set_detached_terminal_state(DOCKER_EXEC_ID, "finished", exit_code)


def _waits(events):
    return [payload for kind, payload in events if kind == "job_barrier_wait"]


def test_iotdb_a_progressing_build_whose_listing_failed_three_times_is_waited_on(monkeypatch):
    probes = [
        _engine_progress(log_size=size, artifact=artifact, artifact_complete=complete)
        for size, artifact, complete in IOTDB
    ]
    engine, events, group, clock, sleep = _barrier_engine(monkeypatch, probes, after_probes=_finish)

    status = engine._drain_job_barrier(now=clock.now, sleep=sleep)

    assert status == "cleared"
    assert group.commands.count("probe") == 7
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts
    assert not any(kind == "job_barrier_integrity_failure" for kind, _payload in events)
    assert not getattr(engine, "_fatal_harness_control_failure", "")
    assert engine.run_evidence_state.conflicts == () or not any(
        conflict.startswith("job_") for conflict in engine.run_evidence_state.conflicts
    )
    waits = _waits(events)
    assert len(waits) == 7
    assert [wait["probe_code"] for wait in waits] == [
        "progress_probe_incomplete",
        "observed",
        "observed",
        "observed",
        "observed",
        "progress_probe_incomplete",
        "progress_probe_incomplete",
    ]
    # Progress at every sample that had a predecessor: the log grew each time.
    assert [wait["progressing"] for wait in waits] == [None, True, True, True, True, True, True]
    for wait in waits:
        ControlEvent(sequence=1, kind="job_barrier_wait", payload=wait)


def test_progress_is_seen_across_a_blind_sample_at_engine_level(monkeypatch):
    probes = [
        _engine_progress(log_size=10, artifact="a1"),
        _engine_progress(log_size=10, artifact_complete=0),
        _engine_progress(log_size=10, artifact="a2"),
    ]
    engine, events, _group, clock, sleep = _barrier_engine(
        monkeypatch, probes, after_probes=_finish
    )

    assert engine._drain_job_barrier(now=clock.now, sleep=sleep) == "cleared"
    assert [wait["progressing"] for wait in _waits(events)] == [None, None, True]


def test_a_measure_blind_since_the_start_cannot_mature_the_stall_clock(monkeypatch):
    # The build-output listing is blind for 700 s, then reads for the first
    # time: its first value starts its own window, so nothing is due yet.
    blind = [_engine_progress(log_size=10, artifact_complete=0) for _ in range(24)]
    probes = [*blind, _engine_progress(log_size=10, artifact="a1")]
    engine, events, group, clock, sleep = _barrier_engine(
        monkeypatch, probes, after_probes=_finish
    )
    engine.config.dispatch_stall_seconds = 600
    monkeypatch.setattr(
        react_engine_module,
        "control_stalled_job",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no confirmation is due")),
    )

    assert engine._drain_job_barrier(now=clock.now, sleep=sleep) == "cleared"
    assert group.commands.count("probe") == 25


def test_a_frozen_job_whose_probe_never_completes_is_live_at_the_deadline(monkeypatch):
    probes = [_engine_progress(log_size=10, artifact_complete=0) for _ in range(400)]
    engine, events, group, clock, sleep = _barrier_engine(monkeypatch, probes)

    status = engine._drain_job_barrier(now=clock.now, sleep=sleep)

    assert status == "live_at_deadline"
    assert clock.t >= engine._hold_deadline()
    assert not any(command.startswith("kill -TERM") for command in group.commands)
    assert not any(command.startswith("kill -KILL") for command in group.commands)
    live = [payload for kind, payload in events if kind == "job_live_at_close"]
    assert len(live) == 1 and live[0]["job_id"] == JOB
    assert not any(kind == "job_barrier_integrity_failure" for kind, _payload in events)
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts
    assert not getattr(engine, "_fatal_harness_control_failure", "")


def test_a_probe_that_failed_outright_is_a_wait_too(monkeypatch):
    engine, events, group, clock, sleep = _barrier_engine(monkeypatch, [], after_probes=None)
    calls = []

    def failed(_execute, _job, **_kwargs):
        calls.append(1)
        if len(calls) >= 5:
            _finish(engine.orchestrator)
        return stall_diagnostics.ProgressObservation(
            stall_diagnostics.JobProgressSnapshot(), code="progress_probe_failed"
        )

    monkeypatch.setattr(react_engine_module, "probe_job_progress", failed)

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "cleared"
    assert len(calls) == 5
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts
    assert [wait["probe_code"] for wait in _waits(events)] == ["progress_probe_failed"]


@pytest.mark.parametrize(
    "code", ["progress_probe_identity_mismatch", "invalid_registered_job_identity"]
)
def test_identity_codes_still_end_the_run_after_two_tries(monkeypatch, code):
    engine, _events, _group, clock, _sleep = _barrier_engine(monkeypatch, [])
    monkeypatch.setattr(
        react_engine_module,
        "probe_job_progress",
        lambda *_a, **_k: stall_diagnostics.ProgressObservation(
            stall_diagnostics.JobProgressSnapshot(), code=code
        ),
    )

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "integrity_failure"
    failures = engine.run_evidence_state.fact_value("job_barrier_integrity_failure")["failures"]
    assert failures == [f"{JOB}:stall_control_progress_unobservable:{code}"]


def _diagnostic_failure(code):
    def control(_execute, job, **kwargs):
        bundle = stall_diagnostics._invalid_bundle(job, code)
        return StallControlResult(
            job_id=JOB, code="diagnostic_unpersisted", diagnostic=bundle, trigger=kwargs["trigger"]
        )

    return control


def test_a_diagnostic_that_could_not_be_measured_is_a_wait(monkeypatch):
    engine, events, _group, clock, sleep = _barrier_engine(
        monkeypatch, [], handoff_reason="stalled"
    )
    attempts = []
    inner = _diagnostic_failure("diagnostic_probe_failed")

    def control(execute, job, **kwargs):
        attempts.append(kwargs["trigger"])
        if len(attempts) == 4:
            _finish(engine.orchestrator)
        return inner(execute, job, **kwargs)

    monkeypatch.setattr(react_engine_module, "control_stalled_job", control)

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "cleared"
    assert attempts == ["stall_confirmation"] * 4
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts


def _seal_failure(code):
    def control(_execute, job, **kwargs):
        seal = stall_diagnostics.EvidenceSeal(
            job_id=JOB,
            pgid=4711,
            process_identity_token="a" * 64,
            evidence_ref=diagnostic_seal_ref(JOB),
            diagnostic_ref=stall_diagnostics.diagnostic_bundle_ref(JOB),
            diagnostic_fingerprint="f" * 64,
            persisted=False,
            code=code,
        )
        return StallControlResult(
            job_id=JOB, code="seal_unpersisted", seal=seal, trigger=kwargs["trigger"]
        )

    return control


@pytest.mark.parametrize(
    "result_code, code",
    [
        ("diagnostic_unpersisted", "diagnostic_identity_conflict"),
        ("diagnostic_unpersisted", "diagnostic_existing_raw_mismatch"),
        ("diagnostic_unpersisted", "diagnostic_existing_invalid"),
        ("seal_unpersisted", "seal_existing_raw_mismatch"),
        ("seal_unpersisted", "seal_identity_conflict"),
        ("seal_unpersisted", "seal_existing_invalid"),
    ],
)
def test_a_record_that_was_changed_still_ends_the_run_after_two_tries(
    monkeypatch, result_code, code
):
    engine, _events, _group, clock, _sleep = _barrier_engine(
        monkeypatch, [], handoff_reason="stalled"
    )
    inner = _diagnostic_failure(code) if result_code == "diagnostic_unpersisted" else _seal_failure(code)
    calls = []

    def control(execute, job, **kwargs):
        calls.append((kwargs["trigger"], clock.t))
        return inner(execute, job, **kwargs)

    monkeypatch.setattr(react_engine_module, "control_stalled_job", control)
    monkeypatch.setattr(
        react_engine_module,
        "probe_job_progress",
        lambda *_a, **_k: stall_diagnostics.ProgressObservation(
            stall_diagnostics.JobProgressSnapshot(process_state="running", log_size=1)
        ),
    )
    engine.config.dispatch_stall_seconds = 600

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "integrity_failure"
    failures = engine.run_evidence_state.fact_value("job_barrier_integrity_failure")["failures"]
    assert failures == [f"{JOB}:stall_control_{result_code}:{code}"]
    # Two stall-control steps, the handed-off one and the next one due, and the
    # run ends then: well before the deadline, never by the wall guard.
    assert [trigger for trigger, _at in calls] == ["stall_confirmation"] * 2
    assert calls[0][1] == 0
    assert clock.t < engine._hold_deadline() - 3000


def test_the_close_wait_waits_on_iotdb_too(monkeypatch):
    probes = [
        _engine_progress(log_size=size, artifact=artifact, artifact_complete=complete)
        for size, artifact, complete in IOTDB
    ]
    engine, events, group, clock, sleep = _barrier_engine(monkeypatch, probes, after_probes=_finish)

    engine._await_open_obligations(EvidenceCloseReason.TEST_TERMINATED, now=clock.now, sleep=sleep)

    assert group.commands.count("probe") == 7
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts
    body = json.loads(engine.orchestrator.filesystem.files[f"{OBLIGATION_DIR}/{JOB}.json"])
    assert body["settlement_state"] == "settled"


# --- amoro at engine level: the real kill sequence, then the model hears it ---


AMORO_TOKEN = "a" * 64


def _amoro_diagnostic():
    raw = {
        "process": "\n".join(
            [
                "34138 1 34138 34138 1800 0.0 S - bash /bin/bash -c mvn verify",
                "78590 78586 34138 34138 700 0.0 Sl - java java -jar surefirebooter.jar",
                "95534 78590 34138 34138 689 0.0 Z - chmod [chmod] <defunct>",
            ]
        ),
        "fd": "PID 78590",
        "socket": "",
        "artifact": "1.0\t10\t/workspace/amoro/target/a.class",
        "report": "",
        "jvm": "78590:",
        "log_tail": "[INFO] Running org.apache.amoro.TestX",
    }
    lines = [
        f"JOB_ID:{JOB}",
        "PGID:4711",
        "PROCESS_STATE:running",
        "LOG_SIZE:4701564",
        "CPU_TICKS_DELTA:0",
        "PROCESS_COUNT:3",
        "CHILD_COUNT:2",
        f"PROCESS_IDENTITY_SHA256:{_sha('identity')}",
        "JVM_ATTEMPTED:1",
    ]
    lines += [f"{name.upper()}_SHA256:{_sha(content)}" for name, content in raw.items()]
    lines += [
        f"RAW_{name.upper()}_B64:{base64.b64encode(content.encode()).decode()}"
        for name, content in raw.items()
    ]
    return "\n".join(lines)


class _AmoroGroup:
    """amoro's group: TERM ends the leader, the JVM lives on, KILL leaves zombies.

    The record: 25 `kill -0` polls answered during the TERM grace, the leader's
    `ps -o` row was gone, the four members were the JVM and three `chmod`
    zombies, and the group was gone 3.2 s after KILL (here: at the fourth poll).
    """

    def __init__(self, orchestrator):
        self.orchestrator = orchestrator
        self.files = {
            f"/tmp/sag_jobs/{JOB}.pid": "4711",
            f"/tmp/sag_jobs/{JOB}.pgid": "4711",
            f"/tmp/sag_jobs/{JOB}.identity": AMORO_TOKEN,
        }
        self.commands = []
        self.term_sent = False
        self.kill_sent = False
        self.post_kill_checks = 0
        # The log's size as the barrier's probes see it, by time.
        self.log_size_at = lambda _t: 4_701_564
        self.clock = None

    def writer(self, _execute, path, content, **_kwargs):
        self.files[path] = content
        return ContainerWriteResult(True, "persisted", len(content.encode()), _sha(content))

    def cas_writer(self, _execute, path, content, *, expected_content, **_kwargs):
        if self.files.get(path) != expected_content:
            return ContainerWriteResult(False, "compare_conflict")
        self.files[path] = content
        return ContainerWriteResult(True, "persisted", len(content.encode()), _sha(content))

    def _after_kill_rows(self, index=None):
        # The check right after KILL and polls 1-3 still see the dying JVM;
        # poll 4 sees only the zombies, which no longer count; then nothing.
        index = self.post_kill_checks if index is None else index
        if index < 4:
            return [("78590", "D", 30), *ZOMBIES]
        if index == 4:
            return list(ZOMBIES)
        return []

    def execute(self, command, **kwargs):
        self.commands.append(command)
        if command.startswith("if [ ! -e "):
            path = command.rsplit("cat ", 1)[-1].strip("'")
            if path in self.files:
                return _ok(self.files[path])
            return {"exit_code": 44, "output": ""}
        if command.startswith("cat /tmp/sag_jobs/"):
            path = command.removeprefix("cat ").removesuffix(" 2>/dev/null").strip("'")
            if path in self.files:
                return _ok(self.files[path])
            return {"exit_code": 1, "output": ""}
        if "sag-job-progress" in command:
            now = self.clock.t if self.clock is not None else 0
            return _ok(_engine_progress(log_size=self.log_size_at(now)))
        if "sag-job-diagnostic" in command:
            return _ok(_amoro_diagnostic())
        if command == "kill -TERM -- -4711":
            self.term_sent = True
            return _ok()
        if command == "kill -KILL -- -4711":
            self.kill_sent = True
            return _ok()
        if command == "kill -0 -- -4711":
            if self.kill_sent:
                rows = self._after_kill_rows()
                self.post_kill_checks += 1
                return {"exit_code": 0 if rows else 1, "output": ""}
            return _ok()
        if "GROUP_SCAN" in command:
            if self.kill_sent:
                rows = self._after_kill_rows(self.post_kill_checks - 1)
            elif self.term_sent:
                rows = [("78590", "S", 40), *ZOMBIES]
            else:
                rows = [("4711", "S", 1), ("78590", "S", 40), *ZOMBIES]
            return _ok(_members(rows).replace(" 4242 ", " 4711 "))
        if command == "ps -o pid=,pgid=,sid= -p 4711":
            if self.term_sent:
                return {"exit_code": 1, "output": ""}
            return _ok("4711 4711 4711")
        if command.startswith('stat_line="$(cat /proc/4711/stat'):
            if self.term_sent:
                return {"exit_code": 1, "output": ""}
            return _ok(AMORO_TOKEN)
        if command.startswith("set -o pipefail; ps -eo pid=,pgid=,sid="):
            return _ok("78590 4711 4711\n95534 4711 4711\n95759 4711 4711\n95761 4711 4711")
        return self.orchestrator.execute_control_command(command, **kwargs)


def _amoro_engine(monkeypatch, turns, *, handoff_reason="stalled", events=None):
    orchestrator = _with_obligation(
        _orchestrator(exit_code=None), **IDENTITY, handoff_reason=handoff_reason
    )
    engine = _engine(turns, max_iterations=1)
    if events is not None:
        engine._emit_control_event = lambda kind, payload: events.append((kind, payload))
    engine.orchestrator = orchestrator
    engine.config.max_wall_clock_seconds = 7_200
    engine._run_started_at = 0.0
    engine._wall_clock_cap = 7_200.0
    engine.steps = []
    group = _AmoroGroup(orchestrator)
    monkeypatch.setattr(stall_diagnostics, "write_container_text_atomic", group.writer)
    monkeypatch.setattr(
        stall_diagnostics, "compare_publish_container_text_atomic", group.cas_writer
    )
    # A bound method: the cleanup record's exact readback finds `group.files`.
    monkeypatch.setattr(
        "sag.runtime.container_io.resolve_control_execute", lambda _o: group.execute
    )
    clock = Fuse(start=0, fuse=20_000)
    group.clock = clock
    real_control = control_stalled_job

    def control(execute, job, **kwargs):
        kwargs["now"] = clock.now
        kwargs["sleep"] = clock.sleep
        result = real_control(execute, job, **kwargs)
        if group.term_sent:
            # The leader died on TERM; Docker's exec record holds its status.
            _finish(orchestrator, 15)
        return result

    monkeypatch.setattr(react_engine_module, "control_stalled_job", control)
    return engine, orchestrator, group, clock


def _controller_line(text):
    return [line for line in text.splitlines() if line.startswith("[controller ended]")]


@pytest.mark.parametrize("handoff_reason", ["stalled", "window"])
def test_amoro_the_kill_settles_and_the_model_hears_what_the_controller_did(
    monkeypatch, handoff_reason
):
    events = []
    engine, orchestrator, group, clock = _amoro_engine(
        monkeypatch,
        [NativeTurn(text="finished", tool_calls=(), model_used="m")],
        handoff_reason=handoff_reason,
        events=events,
    )
    if handoff_reason == "window":
        # amoro's own path: the barrier's probes saw the log grow at t=60 and
        # nothing after; with a 100 s window the confirmation starts at t=180.
        engine.config.dispatch_stall_seconds = 100
        group.log_size_at = lambda t: 4_701_000 if t < 60 else 4_701_564

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "cleared"
    assert group.kill_sent is True
    assert group.post_kill_checks == 5  # gone at the fifth check, after four polls
    body = json.loads(orchestrator.filesystem.files[f"{OBLIGATION_DIR}/{JOB}.json"])
    assert body["settlement_state"] == "settled"
    assert not any(
        conflict.startswith(("job_live_at_close", "job_barrier_integrity_failure"))
        for conflict in engine.run_evidence_state.conflicts
    )
    record = json.loads(group.files[stall_diagnostics.diagnostic_cleanup_ref(JOB)])
    assert record["code"] == "killed_after_leader_exit"
    assert record["kill_wait_polls"] == 4
    guidance = "\n".join(step.content for step in engine.steps)
    [line] = _controller_line(guidance)
    observed = "no log growth, build-output change, test-report change or process change"
    if handoff_reason == "window":
        # Quiet from the last progress (t=60) to the confirmation (t=180),
        # then the confirmation's own 30 s.
        assert line.startswith(f"[controller ended] job {JOB}: {observed} for 150 s;")
        # The barrier's own waits came first, and one of them saw the growth.
        waits = [payload for kind, payload in events if kind == "job_barrier_wait"]
        assert waits and True in [wait["progressing"] for wait in waits]
    else:
        # The barrier observed only its own two samples; the hold's window is
        # the hold's report, not the barrier's observation.
        assert line.startswith(
            f"[controller ended] job {JOB}: the dispatch hold handed it over reporting no "
            f"observable progress, and two samples 30 s apart then showed {observed};"
        )
        assert " s;" not in line.split("then showed")[0]
    assert "the controller ended it (TERM, then KILL)" in line
    assert f"its diagnostic is at {stall_diagnostics.diagnostic_bundle_ref(JOB)}" in line
    assert "Its exit status 15 is the signal's, not the build's." in line
    assert "hung" not in line.lower()


def test_amoro_the_model_s_next_messages_carry_the_controller_line(monkeypatch):
    engine, _orchestrator_, _group, _clock = _amoro_engine(
        monkeypatch, [NativeTurn(text="finished", tool_calls=(), model_used="m")]
    )
    engine._OBLIGATION_POLL_SECONDS = 0

    engine._run_native_loop("go", max_iterations=1, completion_mode="build")

    assert engine.llm_client.requests, "the model got a turn"
    rendered = json.dumps(engine.llm_client.requests[0])
    assert "[controller ended] job " in rendered
    assert "is the signal's, not the build's." in rendered


def test_the_close_wait_settles_amoro_too(monkeypatch):
    engine, orchestrator, group, clock = _amoro_engine(
        monkeypatch, [NativeTurn(text="finished", tool_calls=(), model_used="m")]
    )

    engine._await_open_obligations(
        EvidenceCloseReason.TEST_TERMINATED, now=clock.now, sleep=clock.sleep
    )

    body = json.loads(orchestrator.filesystem.files[f"{OBLIGATION_DIR}/{JOB}.json"])
    assert body["settlement_state"] == "settled"
    assert "job_barrier_integrity_failure" not in engine.run_evidence_state.conflicts


def test_a_job_the_cancel_path_ended_is_named_to_the_model(monkeypatch):
    engine, orchestrator, _group, _clock = _amoro_engine(monkeypatch, [])
    monkeypatch.setattr(
        react_engine_module,
        "cancel_registered_process_group",
        lambda _execute, job, **_kwargs: stall_diagnostics.CleanupResult(
            job["job_id"], 4711, "terminated_after_term", term_sent=True
        ),
    )

    engine._terminate_open_jobs(EvidenceCloseReason.CANCELLED)
    _finish(orchestrator, 15)
    engine._drain_job_barrier(
        reason=EvidenceCloseReason.CANCELLED, now=lambda: 0.0, sleep=lambda _s: None
    )

    guidance = "\n".join(step.content for step in engine.steps)
    [line] = _controller_line(guidance)
    assert f"job {JOB}: the controller ended it (TERM)" in line
    assert "Its exit status 15 is the signal's, not the build's." in line


# --- records: the new optional field and keys -------------------------------


def test_a_wait_row_without_a_probe_code_still_validates():
    payload = {
        "job_id": JOB,
        "obligation_ref": f"{OBLIGATION_DIR}/{JOB}.json",
        "waits": 1,
        "waited_seconds": 0,
        "remaining_seconds": 60,
        "process_state": "running",
        "log_size": 1,
        "cpu_ticks_delta": 0,
    }
    assert ControlEvent(sequence=1, kind="job_barrier_wait", payload=payload)
    assert ControlEvent(
        sequence=2,
        kind="job_barrier_wait",
        payload={**payload, "probe_code": "progress_probe_incomplete"},
    )


def test_a_snapshot_read_from_an_old_bundle_is_complete():
    old = {
        "process_state": "running",
        "log_size": 5,
        "process_identity_sha256": "a" * 64,
        "artifact_sha256": "b" * 64,
        "report_sha256": "c" * 64,
        "cpu_ticks_delta": 0,
        "process_count": 1,
        "child_count": 0,
    }
    snapshot = stall_diagnostics.JobProgressSnapshot.from_mapping(old)
    assert snapshot.complete is True
    assert snapshot.as_dict() == old


# --- after review -------------------------------------------------------------


def _strict_sleep(clock):
    """`time.sleep`'s own contract: a negative length is a ValueError."""

    def sleep(seconds):
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        clock.sleep(seconds)

    return sleep


class _ClockedGroup(_ScriptedGroup):
    """A group whose probe answer depends on the time, with a chosen `kill -0` status."""

    def __init__(self, orchestrator, clock, probe_at, *, kill0_exit=0, on_gone=None, cost=None):
        super().__init__(orchestrator, [])
        self.clock = clock
        self.probe_at = probe_at
        self.kill0_exit = kill0_exit
        self.on_gone = on_gone
        self.cost = cost

    def __call__(self, command, **kwargs):
        if "sag-job-progress" in command:
            self.commands.append("probe")
            if self.cost is not None:
                self.cost(self.clock)
            return _ok(self.probe_at(self.clock.t))
        if command == "kill -0 -- -4711":
            self.commands.append(command)
            if self.kill0_exit == 1 and self.on_gone is not None:
                self.on_gone()
            return {"exit_code": self.kill0_exit, "output": ""}
        return super().__call__(command, **kwargs)


def _deadline_engine(monkeypatch, probe_at, **group_kwargs):
    engine, events, _group, clock, _sleep = _barrier_engine(monkeypatch, [])
    group = _ClockedGroup(engine.orchestrator, clock, probe_at, **group_kwargs)
    monkeypatch.setattr("sag.runtime.container_io.resolve_control_execute", lambda _o: group)
    return engine, events, group, clock


def _growing(t):
    return _engine_progress(log_size=10 + int(t))


def _live_rows(events):
    return [payload for kind, payload in events if kind == "job_live_at_close"]


@pytest.mark.parametrize("caller", ["drain", "close"])
def test_a_poll_that_ends_past_the_deadline_closes_live_and_raises_nothing(monkeypatch, caller):
    # The poll that starts just before the deadline ends after it: the wait
    # that follows must not ask the host to sleep a negative time.
    deadline_box = []

    def cost(clock):
        deadline = deadline_box[0]
        if deadline - 100 <= clock.t < deadline:
            clock.t = deadline + 5

    engine, events, group, clock = _deadline_engine(monkeypatch, _growing, cost=cost)
    deadline_box.append(engine._hold_deadline())
    sleep = _strict_sleep(clock)

    if caller == "drain":
        assert engine._drain_job_barrier(now=clock.now, sleep=sleep) == "live_at_deadline"
    else:
        engine._await_open_obligations(
            EvidenceCloseReason.TEST_TERMINATED, now=clock.now, sleep=sleep
        )
    assert clock.t >= deadline_box[0] + 5
    assert len(_live_rows(events)) == 1
    assert not any(kind == "job_barrier_integrity_failure" for kind, _payload in events)


def _blind_process(t, *, log_size=10):
    return (
        _engine_progress(log_size=log_size, state="unknown")
        .replace("PROCESS_COUNT:4", "PROCESS_COUNT:0")
        + "\nPROCESS_COMPLETE:0\nPROCESS_RC:139"
    )


def test_at_the_deadline_a_blind_probe_asks_the_group_and_a_live_group_is_live(monkeypatch):
    engine, events, group, clock = _deadline_engine(monkeypatch, _blind_process)

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "live_at_deadline"
    assert "kill -0 -- -4711" in group.commands and "members" in group.commands
    assert len(_live_rows(events)) == 1
    assert not any(kind == "job_barrier_integrity_failure" for kind, _payload in events)


def test_at_the_deadline_a_blind_probe_of_a_gone_group_waits_for_the_marker(monkeypatch):
    engine, events, group, clock = _deadline_engine(
        monkeypatch, _blind_process, kill0_exit=1, on_gone=lambda: _finish(engine.orchestrator)
    )

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "cleared"
    assert "kill -0 -- -4711" in group.commands
    assert _live_rows(events) == []
    body = json.loads(engine.orchestrator.filesystem.files[f"{OBLIGATION_DIR}/{JOB}.json"])
    assert body["settlement_state"] == "settled"


def test_at_the_deadline_a_blind_probe_with_no_group_answer_is_integrity(monkeypatch):
    engine, events, group, clock = _deadline_engine(monkeypatch, _blind_process, kill0_exit=2)

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "integrity_failure"
    assert _live_rows(events) == []


def test_at_the_deadline_an_identity_mismatch_of_a_live_group_still_ends_the_run(monkeypatch):
    deadline_box = []

    def probe_at(t):
        if deadline_box and t >= deadline_box[0]:
            return _growing(t).replace(f"JOB_ID:{JOB}", "JOB_ID:another-job")
        return _growing(t)

    engine, events, group, clock = _deadline_engine(monkeypatch, probe_at)
    deadline_box.append(engine._hold_deadline())

    assert engine._drain_job_barrier(now=clock.now, sleep=clock.sleep) == "integrity_failure"
    failures = engine.run_evidence_state.fact_value("job_barrier_integrity_failure")["failures"]
    assert failures == [f"{JOB}:stall_control_progress_unobservable:progress_probe_identity_mismatch"]


def test_at_the_deadline_log_growth_without_a_process_list_asks_the_group(monkeypatch):
    # The log grew since the last sample, but the process list was not read:
    # that does not show the group is alive now. A gone group is not live.
    deadline_box = []

    def probe_at(t):
        if deadline_box and t >= deadline_box[0]:
            return _blind_process(t, log_size=10 + int(t))
        return _growing(t)

    engine, events, group, clock = _deadline_engine(
        monkeypatch, probe_at, kill0_exit=1, on_gone=lambda: _finish(engine.orchestrator)
    )
    deadline_box.append(engine._hold_deadline())

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "cleared"
    assert "kill -0 -- -4711" in group.commands
    assert _live_rows(events) == []


def _growth_then_blind(deadline_box):
    def probe_at(t):
        if deadline_box and t >= deadline_box[0]:
            return _blind_process(t, log_size=10 + int(t))
        return _growing(t)

    return probe_at


def test_at_the_deadline_log_growth_with_no_group_answer_is_live_not_the_end(monkeypatch):
    # The log grew since the last sample; the process list was not read and
    # the group question went unanswered twice. Nothing says the job is gone,
    # and its log says it is working: it is disclosed live, the run goes on.
    deadline_box = []
    engine, events, group, clock = _deadline_engine(
        monkeypatch, _growth_then_blind(deadline_box), kill0_exit=2
    )
    deadline_box.append(engine._hold_deadline())

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "live_at_deadline"
    assert group.commands.count("kill -0 -- -4711") == 2
    assert len(_live_rows(events)) == 1
    assert not any(kind == "job_barrier_integrity_failure" for kind, _payload in events)


def test_at_the_deadline_a_group_question_that_failed_once_is_asked_again(monkeypatch):
    deadline_box = []
    engine, events, group, clock = _deadline_engine(
        monkeypatch, _growth_then_blind(deadline_box), kill0_exit=2
    )
    deadline_box.append(engine._hold_deadline())
    answers = iter([2, 1])
    original = group.__call__

    def kill0_once_unanswered(command, **kwargs):
        if command == "kill -0 -- -4711":
            group.kill0_exit = next(answers, 1)
            if group.kill0_exit == 1:
                group.on_gone = lambda: _finish(engine.orchestrator)
        return original(command, **kwargs)

    monkeypatch.setattr("sag.runtime.container_io.resolve_control_execute", lambda _o: kill0_once_unanswered)

    status = engine._drain_job_barrier(now=clock.now, sleep=clock.sleep)

    assert status == "cleared"
    assert group.commands.count("kill -0 -- -4711") >= 2
    assert _live_rows(events) == []


# --- kill waits: a `kill -0` that did not answer is not "gone" ----------------


def _lost(kind):
    if kind == "raises":
        raise TimeoutError("control exec did not return")
    if kind == "transport":
        return {"exit_code": -1, "output": "clean control transport unavailable"}
    return {"exit_code": 124, "output": ""}


class _LostAnswerHarness(_KillWaitHarness):
    """One `kill -0` in the chosen phase gets no answer; the members live on."""

    def __init__(self, *, phase, lose_at, kind, **kwargs):
        super().__init__(**kwargs)
        self.phase = phase
        self.lose_at = lose_at
        self.kind = kind
        self.seen = 0

    def _phase(self):
        if self.kill_sent:
            return "after_kill"
        return "term" if self.term_sent else "before_term"

    def execute(self, command, **kwargs):
        if command == "kill -0 -- -4242" and self._phase() == self.phase:
            self.seen += 1
            if self.seen == self.lose_at:
                self.commands.append(command)
                return _lost(self.kind)
        return super().execute(command, **kwargs)


JVM = [("78590", "S", 40)]


def _kill_path(monkeypatch, harness, path, clock):
    if path == "stall":
        return _stall_cleanup(monkeypatch, harness, clock, grace_seconds=10, poll_seconds=1)
    return _cancel(harness, clock, grace_seconds=10, poll_seconds=1)


@pytest.mark.parametrize("kind", ["raises", "transport", "timeout"])
@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_an_unanswered_check_after_kill_does_not_clear_a_live_member(monkeypatch, path, kind):
    harness = _LostAnswerHarness(
        phase="after_kill", lose_at=3, kind=kind, after_kill=[JVM], after_term=JVM
    )
    clock = Fuse(start=0, fuse=1000)

    result = _kill_path(monkeypatch, harness, path, clock)

    assert result.code == "job_live_at_close"
    assert result.group_live is True and result.process_group_terminal is False
    assert result.kill_wait_polls == 30
    assert (78590, "S") in result.members_left


@pytest.mark.parametrize("kind", ["raises", "transport", "timeout"])
@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_an_unanswered_check_in_the_term_grace_does_not_end_the_grace(monkeypatch, path, kind):
    harness = _LostAnswerHarness(
        phase="term", lose_at=3, kind=kind, after_kill=[[]], after_term=JVM
    )
    clock = Fuse(start=0, fuse=1000)

    result = _kill_path(monkeypatch, harness, path, clock)

    assert result.code == "killed"
    assert "kill -KILL -- -4242" in harness.commands
    assert clock.t == 10


@pytest.mark.parametrize("path", ["stall", "cancel"])
def test_an_unanswered_first_check_is_not_already_terminal(monkeypatch, path):
    harness = _LostAnswerHarness(
        phase="before_term", lose_at=1, kind="raises", after_kill=[[]], after_term=[]
    )
    clock = Fuse(start=0, fuse=1000)

    result = _kill_path(monkeypatch, harness, path, clock)

    assert result.code != "already_terminal"
    assert "kill -TERM -- -4242" in harness.commands


# --- the member listing, run for real ---------------------------------------


def _proc_tree(root, entries):
    for pid, stat, tasks in entries:
        entry = root / str(pid)
        entry.mkdir(parents=True)
        if stat is not None:
            (entry / "stat").write_text(f"{pid} {stat} 0 -1 4194560 100 0 0 0 5 3\n")
        for task in range(tasks):
            (entry / "task" / str(pid + task)).mkdir(parents=True)


PROC_ENTRIES = [
    (100, "(java) S 1 4242 4242", 2),  # a live member
    (101, "(chmod) Z 100 4242 4242", 1),  # a zombie: one task entry
    (4242, "(bash) Z 1 4242 4242", 3),  # a Z leader whose other threads run
    # A comm holding ") " and a fake group: the real fields say group 7777.
    (103, "(x) Z 1 4242 4242) S 1 7777 7777", 1),
    (200, "(sleep) S 1 7777 7777", 1),  # another group
    (300, None, 0),  # its stat vanished during the walk
]


@pytest.mark.parametrize("shell", ["/bin/bash", "/bin/sh"])
def test_the_member_listing_reads_a_proc_tree_under_a_real_shell(tmp_path, monkeypatch, shell):
    root = tmp_path / "proc"
    _proc_tree(root, PROC_ENTRIES)
    monkeypatch.setattr(stall_diagnostics, "_PROC_ROOT", str(root))

    def execute(command, **_kwargs):
        done = subprocess.run([shell, "-c", command], capture_output=True, text=True, timeout=30)
        return {"exit_code": done.returncode, "output": done.stdout}

    members = stall_diagnostics._group_members(execute, 4242)
    assert sorted(members) == [(100, "S", 2), (101, "Z", 1), (4242, "Z", 3)]

    alive, listed = stall_diagnostics._group_alive(execute, 4242, after_kill=False, answered=True)
    assert alive is True
    assert sorted(listed) == [(100, "S"), (101, "Z"), (4242, "Z")]

    # Without the live member: before KILL the Z leader with threads counts,
    # after KILL nothing left is alive.
    import shutil

    shutil.rmtree(root / "100")
    assert stall_diagnostics._group_alive(execute, 4242, after_kill=False, answered=True)[0] is True
    assert stall_diagnostics._group_alive(execute, 4242, after_kill=True, answered=True)[0] is False


def test_the_refusal_record_names_the_members_as_last_listed(monkeypatch):
    class Listed(_LeaderExitHarness):
        def execute(self, command, **kwargs):
            if "GROUP_SCAN" in command:
                self.commands.append(command)
                return _ok(_members([("4300", "S", 30), ("4311", "S", 1)]))
            return super().execute(command, **kwargs)

    harness = Listed(["4300 4242 4242", "4311 4242 9000"])
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "identity_changed_before_kill"
    assert _cleanup_json(harness)["members_left"] == [
        {"pid": 4300, "state": "S"},
        {"pid": 4311, "state": "S"},
    ]


# --- the probe text: each `ps` retry, the time guard, the log ---------------


def _probe_tools_by_kind(tmp_path, *, pid_failures=0, identity_failures=0):
    bin_dir, state = _probe_tools(tmp_path)
    (bin_dir / "ps").write_text(
        "#!/bin/sh\n"
        f"state={shlex.quote(str(state))}\n"
        'case "$*" in *args=*) kind=identity; limit=' + str(identity_failures) + " ;; "
        "*) kind=pids; limit=" + str(pid_failures) + " ;; esac\n"
        'n=$(cat "$state/ps-$kind" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$state/ps-$kind"\n'
        'if [ "$n" -le "$limit" ]; then echo "ps: emulated crash" >&2; exit 139; fi\n'
        'case "$kind" in\n'
        '  identity) echo "4242 1 4242 4242 java java -jar app.jar" ;;\n'
        '  *) echo "4242 4242"; echo "4300 4242" ;;\n'
        "esac\n"
    )
    return bin_dir, state


def _run_probe_by_kind(tmp_path, *, log=True, **failures):
    bin_dir, state = _probe_tools_by_kind(tmp_path, **failures)
    log_path = tmp_path / "job.log"
    if log:
        log_path.write_text("x" * 123)
    job = _stall_job(log_path=str(log_path), working_directory=str(tmp_path))
    command = stall_diagnostics._progress_command(job_id="job-1", pid=4242, pgid=4242, job=job)
    done = subprocess.run(
        ["/bin/bash", "-c", command],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    sample = probe_job_progress(_DiagnosticHarness(progress=[done.stdout]).execute, job)

    def calls(kind):
        path = state / f"ps-{kind}"
        return int(path.read_text()) if path.exists() else 0

    return done.stdout, sample, calls("pids"), calls("identity")


def test_the_identity_ps_that_failed_once_is_tried_once_more(tmp_path):
    stdout, sample, pids, identity = _run_probe_by_kind(tmp_path, identity_failures=1)

    assert sample.code == "observed", stdout
    assert (pids, identity) == (1, 2)


def test_the_identity_ps_that_failed_twice_leaves_that_part_missing(tmp_path):
    stdout, sample, pids, identity = _run_probe_by_kind(tmp_path, identity_failures=2)

    assert sample.snapshot.missing == ("identity",)
    assert "IDENTITY_RC:139" in stdout and "IDENTITY_ERR:ps: emulated crash" in stdout
    assert (pids, identity) == (1, 2)


def test_no_ps_is_tried_again_once_the_probe_s_time_is_spent(tmp_path, monkeypatch):
    # A limit this small leaves no room for a retry inside it.
    monkeypatch.setattr(stall_diagnostics, "_PROGRESS_PROBE_SECONDS", 4)

    stdout, sample, pids, identity = _run_probe_by_kind(
        tmp_path, pid_failures=1, identity_failures=1
    )

    assert (pids, identity) == (1, 1)
    assert set(sample.snapshot.missing) == {"process", "identity"}


def test_a_log_that_cannot_be_read_is_a_missing_part_not_a_size_of_zero(tmp_path):
    stdout, sample, _pids, _identity = _run_probe_by_kind(tmp_path, log=False)

    assert "LOG_COMPLETE:0" in stdout
    assert sample.snapshot.missing == ("log",)
    assert sample.code == "progress_probe_incomplete"


# --- the identity re-check: every command kind is asked again ---------------


IDENTITY_KINDS = {
    "launcher file": lambda command: command == "cat /tmp/sag_jobs/job-1.pid 2>/dev/null",
    "leader row": lambda command: command == "ps -o pid=,pgid=,sid= -p 4242",
    "kernel identity": lambda command: command.startswith('stat_line="$(cat /proc/4242/stat'),
}


class _FailingKindHarness(_DiagnosticHarness):
    def __init__(self, matches, failures, **kwargs):
        super().__init__(**kwargs)
        self.matches = matches
        self.failures = failures

    def execute(self, command, **kwargs):
        if self.failures and self.matches(command):
            self.failures -= 1
            self.commands.append(command)
            return {"exit_code": 139, "output": ""}
        return super().execute(command, **kwargs)


@pytest.mark.parametrize("kind", sorted(IDENTITY_KINDS))
def test_an_identity_command_of_any_kind_that_failed_once_lets_the_kill_proceed(
    monkeypatch, kind
):
    harness = _FailingKindHarness(IDENTITY_KINDS[kind], 1)
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "killed"


@pytest.mark.parametrize("kind", sorted(IDENTITY_KINDS))
def test_an_identity_command_that_failed_three_times_is_still_unverified(monkeypatch, kind):
    harness = _FailingKindHarness(IDENTITY_KINDS[kind], 3)
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == "registered_identity_unverified"
    assert "kill -TERM -- -4242" not in harness.commands


@pytest.mark.parametrize("failures, code", [(1, "killed_after_leader_exit"), (3, "identity_changed_before_kill")])
def test_the_leader_exit_listing_is_asked_again_too(monkeypatch, failures, code):
    class Flaky(_LeaderExitHarness):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.left = failures

        def execute(self, command, **kwargs):
            if command == GROUP_LISTING and self.left:
                self.left -= 1
                self.commands.append(command)
                return {"exit_code": 139, "output": ""}
            return super().execute(command, **kwargs)

    harness = Flaky(["4300 4242 4242"])
    seal = _sealed(monkeypatch, harness)

    result = cleanup_registered_process_group(
        harness.execute, _stall_job(), seal, grace_seconds=0, sleep=lambda _s: None
    )

    assert result.code == code
    assert ("kill -KILL -- -4242" in harness.commands) is (code == "killed_after_leader_exit")
