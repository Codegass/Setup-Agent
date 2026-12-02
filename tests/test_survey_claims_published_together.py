"""The survey's claims are published together.

Each policy claim cost eleven container commands (a read, a seven-step staged
write with two python validations, a locked compare-and-replace, and one
mirror append for its publication event): about 0.82 s a claim, 534 s for
iotdb's 648 claims before the model's first turn. The claims are now staged in
as few commands as the command-size bound allows and their publication events
appended in one host write, while the evidence directory the run leaves is the
same, byte for byte, as the one the claim-at-a-time path leaves.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_claim_records import DOC_REF, policy_claim

from sag.agent import claim_records, control_events
from sag.agent.control_events import ControlEventSink
from sag.agent.evidence_publications import (
    EvidencePublicationAuthority,
    install_evidence_publication_authority,
    reset_evidence_publication_authority,
)
from sag.utils.container_io import write_container_text

RUN_ID = "claims-together-run"
CONTAINER_DIR = "/workspace/.setup_agent"
FIXED_CLOCK = "2026-11-19T00:00:00Z"


class LocalContainer:
    """Run the writers' real shell and python commands on a host directory.

    Only `/workspace/.setup_agent` is mapped (into ``root``); claim bodies
    never name it, so the mapping cannot touch the bytes under test. macOS
    `base64` takes no file operand with --decode; a shim on PATH answers the
    two GNU spellings the writers use.
    """

    def __init__(self, root: Path, shim: Path):
        self.root = root
        self.env = {**os.environ, "PATH": f"{shim}:{os.environ.get('PATH', '')}"}
        self.commands = []

    def evidence_store_identity(self):
        return "local:claims-together"

    def execute_control_command(self, command, **kwargs):
        self.commands.append(command)
        mapped = command.replace(CONTAINER_DIR, f"{self.root}{CONTAINER_DIR}")
        done = subprocess.run(["bash", "-c", mapped], capture_output=True, env=self.env, timeout=120)
        stdout = done.stdout.decode("utf-8", "replace").strip()
        stderr = done.stderr.decode("utf-8", "replace").strip()
        return {
            "success": done.returncode == 0,
            "exit_code": done.returncode,
            "output": (stdout + "\n" + stderr).strip() if stderr else stdout,
        }

    execute_command = execute_control_command


def _shim(tmp_path: Path) -> Path:
    shim = tmp_path / "shim"
    shim.mkdir(parents=True)
    base64 = shim / "base64"
    base64.write_text(
        f"#!{sys.executable}\n"
        "import base64, sys\n"
        "args = sys.argv[1:]\n"
        "decode = any(a in ('-d', '-D', '--decode') for a in args)\n"
        "files = [a for a in args if not a.startswith('-')]\n"
        "data = open(files[0], 'rb').read() if files else sys.stdin.buffer.read()\n"
        "sys.stdout.buffer.write(base64.b64decode(data) if decode else base64.b64encode(data))\n"
    )
    base64.chmod(base64.stat().st_mode | stat.S_IEXEC)
    (shim / "python3").symlink_to(sys.executable)
    return shim


class LargeClaim:
    """A claim too large for one batched command: it takes the streaming path."""

    def payload(self):
        return {"claim_id": "large-claim", "detail": "x" * 90_000}


def _claims(count):
    claims = [
        policy_claim(
            typed_value={"tool": f"tool-{index}", "constraint": f"[{index},)"},
            source_ref={**DOC_REF, "source_range": f"L{index}"},
        )
        for index in range(count)
    ]
    return claims


def _survey():
    claims = _claims(40)
    # Order, a duplicate, a claim already on disk with the same body, one on
    # disk with a different body, and one too large to batch.
    return [*claims[:10], LargeClaim(), *claims[10:], claims[3]]


def _pre_state(root: Path, claims):
    directory = root / CONTAINER_DIR.lstrip("/") / "claims"
    directory.mkdir(parents=True, exist_ok=True)
    same = claims[5].payload()
    (directory / f"{same['claim_id']}.json").write_text(
        json.dumps(same, sort_keys=True)
    )
    other = claims[20].payload()
    (directory / f"{other['claim_id']}.json").write_text('{"claim_id": "something else"}')


def _write(
    tmp_path: Path,
    name: str,
    writer,
    claims,
    *,
    fsyncs=None,
    pre_state=False,
    container_class=None,
):
    base = tmp_path / name
    root = base / "container"
    container = (container_class or LocalContainer)(root, _shim(base))
    container.execute_control_command(f"mkdir -p {CONTAINER_DIR}")
    if pre_state:
        _pre_state(root, claims)

    def mirror(line):
        if not write_container_text(
            container, f"{CONTAINER_DIR}/control_events.jsonl", line.rstrip("\n"), append=True
        ):
            raise RuntimeError("mirror append failed")

    host = base / "host" / "control_events.jsonl"
    sink = ControlEventSink(host, mirror=mirror, clock=lambda: FIXED_CLOCK, run_id=RUN_ID)
    authority = EvidencePublicationAuthority(run_id=RUN_ID, sink=sink)
    token = install_evidence_publication_authority(authority, orchestrator=container)
    try:
        container.commands.clear()
        if fsyncs is not None:
            fsyncs.clear()
        result = writer(container.execute_control_command, claims)
    finally:
        reset_evidence_publication_authority(token)
    files = {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
    return result, files, host.read_bytes(), list(container.commands)


def _one_at_a_time(execute, claims):
    """The previous `write_claims`: one full write and one publication per claim."""
    return all([claim_records.write_claim(execute, claim) for claim in claims])


def test_the_evidence_directory_is_the_same_byte_for_byte(tmp_path):
    claims = _survey()

    old = _write(tmp_path, "old", _one_at_a_time, claims, pre_state=True)
    new = _write(tmp_path, "new", claim_records.write_claims, claims, pre_state=True)

    old_result, old_files, old_host, _ = old
    new_result, new_files, new_host, new_commands = new
    # The batch settled every claim but the one too large for it (identical,
    # different and duplicate included): only that one was read claim by claim.
    reads = [c for c in new_commands if c.startswith(f"cat {CONTAINER_DIR}/claims/")]
    assert reads == [f"cat {CONTAINER_DIR}/claims/large-claim.json"]
    # The claim on disk with a different body is refused by both.
    assert old_result is False and new_result is False
    assert sorted(new_files) == sorted(old_files)
    for path in old_files:
        assert new_files[path] == old_files[path], path
    assert new_host == old_host
    published = [
        line for line in new_host.decode().splitlines() if '"record_kind":"policy_claim"' in line
    ]
    # Every claim but the refused one, once each, in survey order.
    assert len(published) == 40


def test_n_claims_cost_a_few_commands_and_one_host_write(tmp_path, monkeypatch):
    fsyncs = []
    real_fsync = control_events.os.fsync

    def counted(descriptor):
        fsyncs.append(descriptor)
        return real_fsync(descriptor)

    monkeypatch.setattr(control_events.os, "fsync", counted)
    claims = _claims(60)

    _, _, _, old_commands = _write(tmp_path, "old", _one_at_a_time, claims, fsyncs=fsyncs)
    old_fsyncs = len(fsyncs)
    _, _, _, new_commands = _write(tmp_path, "new", claim_records.write_claims, claims, fsyncs=fsyncs)
    new_fsyncs = len(fsyncs)

    assert len(old_commands) == 11 * 60
    assert old_fsyncs == 60
    # One staged-write command for the batch and one mirror append.
    assert len(new_commands) == 2
    assert new_fsyncs == 1


def test_a_batch_bigger_than_one_command_is_split_and_stays_in_order(tmp_path):
    claims = [
        policy_claim(
            typed_value={"tool": f"tool-{index}", "constraint": "x" * 900},
            source_ref={**DOC_REF, "source_range": f"L{index}"},
        )
        for index in range(120)
    ]

    old = _write(tmp_path, "old", _one_at_a_time, claims)
    new = _write(tmp_path, "new", claim_records.write_claims, claims)

    assert old[0] is True and new[0] is True
    assert new[1] == old[1]
    assert new[2] == old[2]
    staged = [c for c in new[3] if c.startswith("python3 -c ")]
    assert 2 <= len(staged) < 10
    assert max(map(len, new[3])) <= 60_200



# ---------------------------------------------------------------------------
# Order, lanes and the batch's failures
# ---------------------------------------------------------------------------


class SharedIdClaim:
    """Two claims can share an id with different bodies (the id does not cover
    the value); the first in survey order is written, the later refused."""

    def __init__(self, detail):
        self.detail = detail

    def payload(self):
        return {"claim_id": "shared-id", "detail": self.detail}


def _assert_same(old, new):
    old_result, old_files, old_host, _ = old
    new_result, new_files, new_host, _ = new
    assert new_result == old_result
    assert sorted(new_files) == sorted(old_files)
    for path in old_files:
        assert new_files[path] == old_files[path], path
    assert new_host == old_host


def test_a_claim_too_large_for_a_batch_keeps_its_place_before_a_later_claim_with_its_id(tmp_path):
    claims = [SharedIdClaim("x" * 70_000), *_claims(3), SharedIdClaim("small")]

    old = _write(tmp_path, "old", _one_at_a_time, claims)
    new = _write(tmp_path, "new", claim_records.write_claims, claims)

    _assert_same(old, new)
    written = new[1][f"{CONTAINER_DIR.lstrip('/')}/claims/shared-id.json"]
    assert len(written) > 70_000


class _AlteredBatch(LocalContainer):
    """The batch command runs for real; its answer reaches the writer altered."""

    def alter(self, done):
        raise NotImplementedError

    def execute_control_command(self, command, **kwargs):
        done = super().execute_control_command(command, **kwargs)
        if command.startswith("python3 -c ") and "SAG_CLAIM_BATCH_V1" in command:
            return self.alter(done)
        return done

    execute_command = execute_control_command


class _LostAnswer(_AlteredBatch):
    def alter(self, done):
        return {"success": False, "exit_code": -1, "output": "", "dispatch_status": "lost"}


class _CutAnswer(_AlteredBatch):
    def alter(self, done):
        output = done["output"]
        return {**done, "output": output[: len(output) // 2]}


class _NoEndMarker(_AlteredBatch):
    def alter(self, done):
        lines = done["output"].splitlines()
        return {**done, "output": "\n".join(lines[:-1])}


class _MissingAndDuplicatedLines(_AlteredBatch):
    def alter(self, done):
        lines = done["output"].splitlines()
        # The fourth line lost, the second answered twice, the end marker kept.
        kept = [lines[0], lines[1], lines[1], lines[2], *lines[4:]]
        return {**done, "output": "\n".join(kept)}


@pytest.mark.parametrize(
    "container_class",
    [_LostAnswer, _CutAnswer, _NoEndMarker, _MissingAndDuplicatedLines],
    ids=["answer-lost-after-the-write", "answer-cut", "no-end-marker", "line-missing-or-twice"],
)
def test_a_batch_whose_answer_is_lost_or_damaged_leaves_the_same_directory(
    tmp_path, container_class
):
    claims = _survey()

    old = _write(tmp_path, "old", _one_at_a_time, claims, pre_state=True)
    new = _write(
        tmp_path,
        "new",
        claim_records.write_claims,
        claims,
        pre_state=True,
        container_class=container_class,
    )

    _assert_same(old, new)
    # The claims the batch did not answer for were settled claim by claim.
    reads = [c for c in new[3] if c.startswith(f"cat {CONTAINER_DIR}/claims/")]
    assert len(reads) > 1


class _FinalAppearsDuringTheBatch(LocalContainer):
    """Another writer leaves a claim's final file between the batch's read of
    it and its replace; the batch must not overwrite it."""

    def __init__(self, root, shim, *, body):
        super().__init__(root, shim)
        self.body = body

    def execute_control_command(self, command, **kwargs):
        if command.startswith("python3 -c ") and "SAG_CLAIM_BATCH_V1" in command:
            marker = "            if os.path.lexists(target):"
            assert command.count(marker) == 1
            injected = (
                "            if target.endswith(SAG_RACE_ID):\n"
                "                open(target, \"w\").write(SAG_RACE_BODY)\n" + marker
            )
            command = command.replace(marker, injected).replace(
                "import base64, os, sys, uuid",
                "import base64, os, sys, uuid\n"
                f"SAG_RACE_ID = {self.race_id!r}\n".replace("'", '"')
                + f"SAG_RACE_BODY = {json.dumps(self.body)}",
            )
        return super().execute_control_command(command, **kwargs)

    execute_command = execute_control_command


@pytest.mark.parametrize("same_body", [True, False], ids=["identical", "different"])
def test_a_final_that_appears_during_the_batch_is_decided_as_write_claim_decides_it(
    tmp_path, same_body
):
    claims = _claims(5)
    racing = claims[2].payload()
    body = json.dumps(racing, sort_keys=True) if same_body else '{"claim_id": "raced"}'

    class Racing(_FinalAppearsDuringTheBatch):
        race_id = f"{racing['claim_id']}.json"

        def __init__(self, root, shim):
            super().__init__(root, shim, body=body)

    result, files, host, commands = _write(
        tmp_path, "new", claim_records.write_claims, claims, container_class=Racing
    )

    target = f"{CONTAINER_DIR.lstrip('/')}/claims/{racing['claim_id']}.json"
    assert files[target] == body.encode()
    # The raced claim was settled claim by claim, after the batch.
    assert f"cat {CONTAINER_DIR}/claims/{racing['claim_id']}.json" in commands
    assert result is same_body
    published = [
        json.loads(line)["payload"]["record_id"]
        for line in host.decode().splitlines()
        if '"record_kind":"policy_claim"' in line
    ]
    expected = [claim.payload()["claim_id"] for claim in claims]
    if not same_body:
        expected.remove(racing["claim_id"])
    assert published == expected


class _ProjectLane:
    """An orchestrator whose project lane and control lane differ."""

    def __init__(self, control):
        self.control = control
        self.project_commands = []

    def execute_command(self, command, **kwargs):
        self.project_commands.append(command)
        return {"success": False, "exit_code": 1, "output": ""}

    def execute_control_command(self, command, **kwargs):
        return self.control.execute_control_command(command, **kwargs)

    def evidence_store_identity(self):
        return self.control.evidence_store_identity()


def test_the_batch_writes_on_the_control_lane_even_when_given_the_project_lane(tmp_path):
    claims = _claims(4)
    lanes = {}

    def through_project_lane(execute, claims_):
        lane = _ProjectLane(execute.__self__)
        lanes["lane"] = lane
        return claim_records.write_claims(lane.execute_command, claims_)

    old = _write(tmp_path, "old", _one_at_a_time, claims)
    new = _write(tmp_path, "new", through_project_lane, claims)

    _assert_same(old, new)
    assert not any(c.startswith("python3 -c ") for c in lanes["lane"].project_commands)
    assert any(c.startswith("python3 -c ") for c in new[3])


def test_without_a_control_lane_no_claim_is_batched():
    commands = []

    class ProjectOnly:
        def execute_command(self, command, **kwargs):
            commands.append(command)
            return {"success": False, "exit_code": 1, "output": ""}

    claim_records.write_claims(ProjectOnly().execute_command, _claims(3))

    assert not any(c.startswith("python3 -c ") for c in commands)


def test_a_batch_whose_mirror_append_takes_the_chunked_path_stays_identical(tmp_path):
    claims = _claims(260)

    old = _write(tmp_path, "old", _one_at_a_time, claims)
    new = _write(tmp_path, "new", claim_records.write_claims, claims)

    _assert_same(old, new)
    mirror = new[1][f"{CONTAINER_DIR.lstrip('/')}/control_events.jsonl"]
    assert len(mirror) > 60_000
    # One batch event append larger than one command: the chunked write.
    assert any("base64" in c for c in new[3])


# ---------------------------------------------------------------------------
# One host append for several events
# ---------------------------------------------------------------------------


def _payloads(count, *, start=0):
    from sag.agent.evidence_publications import _immutable_publication_payload

    return [
        _immutable_publication_payload(
            record_kind="policy_claim",
            record_id=f"claim-{index}",
            raw=json.dumps({"index": index}).encode(),
            run_id=RUN_ID,
            contract_id=None,
            contract_hash=None,
        ).model_dump(mode="json", exclude_unset=True)
        for index in range(start, start + count)
    ]


def _sinks(tmp_path, *, mirror_fails=False):
    """Two sinks on one fixed clock: one written per event, one in one call."""
    heard = {"one": [], "many": []}
    mirrored = {"one": [], "many": []}
    sinks = {}
    for name in ("one", "many"):

        def mirror(text, name=name):
            if mirror_fails:
                raise RuntimeError("mirror down")
            mirrored[name].append(text)

        sinks[name] = ControlEventSink(
            tmp_path / f"{name}.jsonl",
            mirror=mirror,
            clock=lambda: FIXED_CLOCK,
            run_id=RUN_ID,
            id_factory=lambda sequence: f"event-{sequence}",
        )
        sinks[name].add_observer(heard[name].append)
    return sinks, heard, mirrored


def test_emit_many_writes_the_lines_and_tells_each_observer_each_line(tmp_path):
    sinks, heard, mirrored = _sinks(tmp_path)
    [first] = _payloads(1, start=100)
    sinks["one"].emit("evidence_publication", first)
    sinks["many"].emit("evidence_publication", first)

    one = [sinks["one"].emit("evidence_publication", payload) for payload in _payloads(4)]
    many = sinks["many"].emit_many("evidence_publication", _payloads(4))

    assert [event.sequence for event in many] == [event.sequence for event in one] == [2, 3, 4, 5]
    assert (tmp_path / "many.jsonl").read_bytes() == (tmp_path / "one.jsonl").read_bytes()
    # Each observer hears each line on its own, in order, as `emit` tells it.
    assert heard["many"] == heard["one"]
    assert len(heard["many"]) == 5
    # The mirror gets the same text in one call.
    assert "".join(mirrored["many"]) == "".join(mirrored["one"])
    assert len(mirrored["many"]) == 2
    assert sinks["many"].emit_many("evidence_publication", []) == []
    assert sinks["many"].sequence == 5


def test_a_failing_mirror_leaves_the_host_ledger_and_the_observers_whole(tmp_path):
    sinks, heard, _ = _sinks(tmp_path, mirror_fails=True)

    for payload in _payloads(3):
        sinks["one"].emit("evidence_publication", payload)
    sinks["many"].emit_many("evidence_publication", _payloads(3))

    assert (tmp_path / "many.jsonl").read_bytes() == (tmp_path / "one.jsonl").read_bytes()
    assert len((tmp_path / "many.jsonl").read_text().splitlines()) == 3
    assert heard["many"] == heard["one"]
    assert len(heard["many"]) == 3


class _FailingAppendSink:
    """A host ledger whose first append fails, then recovers."""

    def __init__(self, real):
        self.real = real
        self.failures = 0

    def emit_many(self, kind, payloads, **kwargs):
        if self.failures:
            self.failures -= 1
            raise OSError("host append failed")
        return self.real.emit_many(kind, payloads, **kwargs)

    def emit(self, kind, payload, **kwargs):
        return self.emit_many(kind, (payload,), **kwargs)[0]

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_a_failed_host_append_publishes_nothing_and_a_retry_publishes_all(tmp_path):
    real = ControlEventSink(tmp_path / "host.jsonl", clock=lambda: FIXED_CLOCK, run_id=RUN_ID)
    authority = EvidencePublicationAuthority(run_id=RUN_ID, sink=_FailingAppendSink(real))
    container = SimpleNamespace(evidence_store_identity=lambda: "local:claims-together")
    token = install_evidence_publication_authority(authority, orchestrator=container)
    try:
        sink = authority._sink
        before = (tmp_path / "host.jsonl").read_text()
        sink.failures = 1
        records = [("claim-a", b'{"a": 1}'), ("claim-b", b'{"b": 2}'), ("claim-a", b'{"a": 1}')]

        failed = authority.publish_bytes_many(record_kind="policy_claim", records=records)

        # Every record, including the one waiting on an earlier one in the same
        # call, shares the append's fate; nothing entered the allowlist.
        assert [attempt.status for attempt in failed] == ["publication_unavailable"] * 3
        assert (tmp_path / "host.jsonl").read_text() == before

        retried = authority.publish_bytes_many(record_kind="policy_claim", records=records)

        assert [attempt.status for attempt in retried] == ["published"] * 3
        lines = (tmp_path / "host.jsonl").read_text().splitlines()
        assert len([line for line in lines if '"record_kind":"policy_claim"' in line]) == 2
    finally:
        reset_evidence_publication_authority(token)
