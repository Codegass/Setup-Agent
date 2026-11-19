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


def _write(tmp_path: Path, name: str, writer, claims, *, fsyncs=None, pre_state=False):
    base = tmp_path / name
    root = base / "container"
    container = LocalContainer(root, _shim(base))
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
