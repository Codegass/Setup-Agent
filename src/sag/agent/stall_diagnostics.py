"""Controller-owned diagnostics and cleanup for detached job process groups.

This module deliberately knows nothing about Maven, Gradle, Samza, or any
other project identity.  It receives one already-registered detached-job
handle, records bounded physical observations, and can signal only that
handle's process group after the diagnostic evidence has been sealed.

The model is not involved in any operation here.  The controller barrier is
the caller: it may invoke :func:`control_stalled_job` while model/advisor turns
remain suspended.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from sag.agent.evidence_publications import (
    evidence_publication_authority_for,
    latest_publication_raw_sha256,
    publish_evidence_bytes,
    publish_evidence_revision,
    verify_evidence_bytes,
    verify_latest_evidence_bytes,
)
from sag.runtime.container_io import read_container_text
from sag.runtime.project_user import configured_project_user, drop_privileges_argv
from sag.utils.container_io import (
    WRITE_COMPARE_CONFLICT,
    compare_publish_container_text_atomic,
    write_container_text_atomic,
)

DIAGNOSTIC_SCHEMA_VERSION = 1
DIAGNOSTIC_ROOT = "/workspace/.setup_agent/job_diagnostics"
STALL_CONFIRMATION_GRACE_SECONDS = 30
STALL_CLEANUP_GRACE_SECONDS = 120
STALL_CONFIRMATION_TRIGGER = "stall_confirmation"
WALL_GUARD_TRIGGER = "wall_guard"
CANCEL_CLEANUP_GRACE_SECONDS = 10
# After KILL the group is checked, then checked again after each of up to this
# many one-second sleeps. A killed process takes time to be gone, and its
# zombie until its parent reaps it. The bound is a COUNT of polls, never read
# from a clock: the barrier passes its wall clock in, and a host sleep or a
# clock step must not shorten the wait to nothing.
KILL_WAIT_POLLS = 30
KILL_WAIT_POLL_SECONDS = 1
# Codes that say only "this could not be measured". A sample or a stall-control
# step that ends with one of them is a wait: it ends neither the job nor the
# run. Every other failure code (a record that was changed, or one that belongs
# to another job) keeps its meaning.
UNMEASURED_PROGRESS_CODES = frozenset(
    {
        "progress_probe_incomplete",
        "progress_probe_failed",
        "progress_probe_oversized",
        "progress_probe_malformed",
    }
)
UNMEASURED_DIAGNOSTIC_CODES = frozenset(
    {
        "diagnostic_probe_failed",
        "diagnostic_probe_oversized",
        "diagnostic_probe_malformed",
    }
)
# Identity re-check commands are asked this many times before a failure to
# answer is taken as "cannot verify". Only an answer that was read and differs
# is a mismatch.
_IDENTITY_READ_ATTEMPTS = 3
# Where the member listing reads the process entries.
_PROC_ROOT = "/proc"
_PROGRESS_PROBE_SECONDS = 20
_STALL_SEAL_REASON = "repeated_no_progress"
_SAMPLE_CODES = frozenset({"observed", "progress_probe_incomplete"})

_JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_OBSERVATIONS = frozenset(
    {
        "cpu_active",
        "io_wait",
        "thread_join_wait",
        "deadlock_signature",
        "unknown",
    }
)
_RAW_NAMES = ("process", "fd", "socket", "artifact", "report", "jvm", "log_tail")
_RAW_MAX_BYTES = {
    "process": 131072,
    "fd": 131072,
    "socket": 131072,
    "artifact": 131072,
    "report": 131072,
    "jvm": 262144,
    "log_tail": 65536,
}
_MAX_DIAGNOSTIC_OUTPUT_BYTES = 2 * 1024 * 1024
_MAX_PROGRESS_OUTPUT_BYTES = 65536
# Every JVM in the job's group is thread-dumped, newest first, up to this many.
_JVM_DUMP_LIMIT = 4
# Each dump runs under `timeout --kill-after=2 10`, so up to 12 seconds. The
# probe's budget was 30 seconds with one dump; it grows by the other three.
_DIAGNOSTIC_PROBE_SECONDS = 30 + (_JVM_DUMP_LIMIT - 1) * 12


# The parts of one progress sample that can each be measured or missed.
PROGRESS_MEASURES = ("log", "process", "identity", "artifact", "report")
_MEASURE_FIELDS = {
    "log": ("log_size",),
    "process": ("process_state", "cpu_ticks_delta", "process_count", "child_count"),
    "identity": ("process_identity_sha256",),
    "artifact": ("artifact_sha256",),
    "report": ("report_sha256",),
}


@dataclass(frozen=True)
class JobProgressSnapshot:
    """Bounded physical signals used to compare two controller observations.

    ``missing`` names the parts of :data:`PROGRESS_MEASURES` this sample could
    not measure; their fields hold no value (zero, empty or ``unknown``).
    """

    process_state: str = "unknown"
    log_size: int = 0
    process_identity_sha256: str = ""
    artifact_sha256: str = ""
    report_sha256: str = ""
    cpu_ticks_delta: int = 0
    process_count: int = 0
    child_count: int = 0
    missing: Tuple[str, ...] = ()

    @property
    def cpu_active(self) -> bool:
        return self.cpu_ticks_delta > 0

    @property
    def complete(self) -> bool:
        """Every part was measured. Only a complete sample can show no progress."""

        return not self.missing

    def measured(self, measure: str) -> bool:
        return measure not in self.missing

    def as_dict(self) -> Dict[str, Any]:
        value: Dict[str, Any] = {
            "process_state": self.process_state,
            "log_size": self.log_size,
            "process_identity_sha256": self.process_identity_sha256,
            "artifact_sha256": self.artifact_sha256,
            "report_sha256": self.report_sha256,
            "cpu_ticks_delta": self.cpu_ticks_delta,
            "process_count": self.process_count,
            "child_count": self.child_count,
        }
        # A complete sample keeps the shape every earlier record has.
        if self.missing:
            value["missing"] = list(self.missing)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "JobProgressSnapshot":
        raw_missing = value.get("missing")
        missing = tuple(
            measure
            for measure in PROGRESS_MEASURES
            if isinstance(raw_missing, (list, tuple)) and measure in raw_missing
        )
        return cls(
            process_state=_text(value.get("process_state")) or "unknown",
            log_size=_nonnegative_int(value.get("log_size")),
            process_identity_sha256=_digest(value.get("process_identity_sha256")),
            artifact_sha256=_digest(value.get("artifact_sha256")),
            report_sha256=_digest(value.get("report_sha256")),
            cpu_ticks_delta=_nonnegative_int(value.get("cpu_ticks_delta")),
            process_count=_nonnegative_int(value.get("process_count")),
            child_count=_nonnegative_int(value.get("child_count")),
            missing=missing,
        )


def carry_forward_snapshot(
    known: Optional[JobProgressSnapshot], sample: JobProgressSnapshot
) -> JobProgressSnapshot:
    """The last known value of every measure, after ``sample``.

    A part ``sample`` could not measure keeps the value ``known`` last had, so
    the next sample is compared with that and a blind sample cannot hide a
    change that happened across it. A part that has never been measured stays
    missing.
    """

    if known is None:
        return sample
    values = {name: getattr(sample, name) for name in _snapshot_field_names()}
    missing = []
    for measure in PROGRESS_MEASURES:
        if sample.measured(measure):
            continue
        if not known.measured(measure):
            missing.append(measure)
            continue
        for name in _MEASURE_FIELDS[measure]:
            values[name] = getattr(known, name)
    return JobProgressSnapshot(**values, missing=tuple(missing))


def _snapshot_field_names() -> Tuple[str, ...]:
    return tuple(name for fields in _MEASURE_FIELDS.values() for name in fields)


@dataclass(frozen=True)
class DiagnosticBundle:
    job_id: str
    pid: int
    pgid: int
    process_identity_token: str
    evidence_ref: str
    diagnostic_fingerprint: str
    observation: str
    snapshot: JobProgressSnapshot
    report_delta_count: int = 0
    content_hashes: Mapping[str, str] = field(default_factory=dict)
    persisted: bool = False
    reused: bool = False
    code: str = "capture_failed"


@dataclass(frozen=True)
class ProgressObservation:
    """One progress sample and what it showed against the last known values.

    ``code`` is ``observed`` for a complete sample and
    ``progress_probe_incomplete`` for a partial one (the snapshot then holds
    what was measured); any other code means nothing was measured. ``detail``
    keeps each sub-probe's exit status and last stderr line, as printed.
    """

    snapshot: JobProgressSnapshot
    signals: Tuple[str, ...] = ()
    code: str = "observed"
    detail: Mapping[str, str] = field(default_factory=dict)

    @property
    def progressing(self) -> bool:
        return bool(self.signals)

    @property
    def measured(self) -> bool:
        """Whether this sample measured anything (completely or in part)."""

        return self.code in _SAMPLE_CODES


@dataclass(frozen=True)
class EvidenceSeal:
    job_id: str
    pgid: int
    process_identity_token: str
    evidence_ref: str
    diagnostic_ref: str
    diagnostic_fingerprint: str
    persisted: bool
    code: str


@dataclass(frozen=True)
class CleanupResult:
    job_id: str
    pgid: int
    code: str
    term_sent: bool = False
    kill_sent: bool = False
    group_live: bool = False
    evidence_ref: str = ""
    # The group's members at the last check (pid, state) and how many polls
    # the controller waited after KILL for the group to be gone.
    members_left: Tuple[Tuple[int, str], ...] = ()
    kill_wait_polls: int = 0

    @property
    def process_group_terminal(self) -> bool:
        """Whether the registered group is physically gone, not ledger-settled."""

        return not self.group_live and (
            self.term_sent
            or self.kill_sent
            or self.code == "already_terminal"
            or self.code.startswith("cleanup_record_")
        )

    @property
    def marker_reconciliation_required(self) -> bool:
        """A dead group still needs the supervisor marker and WS2 settlement."""

        return self.process_group_terminal


@dataclass(frozen=True)
class StallControlResult:
    job_id: str
    code: str
    diagnostic: Optional[DiagnosticBundle] = None
    progress: Optional[ProgressObservation] = None
    seal: Optional[EvidenceSeal] = None
    cleanup: Optional[CleanupResult] = None
    trigger: str = STALL_CONFIRMATION_TRIGGER

    @property
    def confirmed_stall(self) -> bool:
        """Repeated complete no-progress samples reached a durable seal."""

        return bool(
            self.trigger == STALL_CONFIRMATION_TRIGGER
            and self.seal
            and self.seal.persisted
            and self.cleanup is not None
        )

    @property
    def marker_reconciliation_required(self) -> bool:
        return bool(self.cleanup and self.cleanup.marker_reconciliation_required)


def diagnostic_bundle_ref(job_id: str) -> str:
    return f"{DIAGNOSTIC_ROOT}/{job_id}/bundle.json"


def diagnostic_seal_ref(job_id: str) -> str:
    return f"{DIAGNOSTIC_ROOT}/{job_id}/seal.json"


def diagnostic_cleanup_ref(job_id: str) -> str:
    return f"{DIAGNOSTIC_ROOT}/{job_id}/cleanup.json"


def collect_stall_diagnostic(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    captured_at: Optional[str] = None,
) -> DiagnosticBundle:
    """Read or create the one bounded diagnostic bundle for ``job``.

    A pre-existing valid bundle is returned byte-semantically rather than
    sampled again.  This is what makes "one first-stall bundle" durable across
    controller retries and restarts.
    """

    identity = _job_identity(job)
    if identity is None:
        return _invalid_bundle(job, "invalid_registered_job_identity")
    job_id, pid, pgid = identity
    process_identity_token = _digest(job.get("process_identity_token"))
    ref = diagnostic_bundle_ref(job_id)
    existing_state, existing, existing_raw = _read_json_state(execute, ref)
    if existing_state == "present" and existing is not None:
        reused = _bundle_from_payload(existing, ref=ref, reused=True)
        if (
            reused is not None
            and reused.pid == pid
            and reused.pgid == pgid
            and reused.process_identity_token == process_identity_token
        ):
            canonical = json.dumps(existing, sort_keys=True, separators=(",", ":"))
            if existing_raw != canonical:
                return _invalid_bundle(job, "diagnostic_existing_raw_mismatch")
            publication_check = verify_evidence_bytes(
                execute,
                record_kind="stall_diagnostic",
                record_id=f"stall-diagnostic-{job_id}",
                raw=existing_raw.encode("utf-8"),
            )
            if not publication_check.authorized:
                return _invalid_bundle(job, f"diagnostic_existing_{publication_check.status}")
            return reused
        return _invalid_bundle(job, "diagnostic_identity_conflict")
    if existing_state != "absent":
        return _invalid_bundle(job, f"diagnostic_existing_{existing_state}")

    # A JDK 8 JVM refuses an attach from root: jcmd/jstack attach as the
    # project user that owns the build when one is configured.
    command = _diagnostic_command(
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        job=job,
        project_user=configured_project_user(getattr(execute, "__self__", None)),
    )
    probe = _execute(
        execute, command, timeout=_DIAGNOSTIC_PROBE_SECONDS, truncate_output=False
    )
    if not _succeeded(probe):
        return _invalid_bundle(job, "diagnostic_probe_failed")
    probe_output = _text(probe.get("output"))
    if len(probe_output.encode("utf-8", "replace")) > _MAX_DIAGNOSTIC_OUTPUT_BYTES:
        return _invalid_bundle(job, "diagnostic_probe_oversized")
    parsed = _parse_probe_output(probe_output)
    if parsed is None:
        return _invalid_bundle(job, "diagnostic_probe_malformed")
    metrics, raw = parsed
    if metrics.get("job_id") != job_id or _as_int(metrics.get("pgid")) != pgid:
        return _invalid_bundle(job, "diagnostic_probe_identity_mismatch")
    if not _valid_snapshot_metrics(metrics):
        return _invalid_bundle(job, "diagnostic_probe_malformed")

    hashes: Dict[str, str] = {}
    for name in _RAW_NAMES:
        content = raw.get(name, "")
        if len(content.encode("utf-8", "replace")) > _RAW_MAX_BYTES[name]:
            return _invalid_bundle(job, f"diagnostic_{name}_oversized")
        actual = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()
        expected = _digest(metrics.get(f"{name}_sha256"))
        if not expected or actual != expected:
            return _invalid_bundle(job, f"diagnostic_{name}_hash_mismatch")
        hashes[name] = actual

    snapshot = JobProgressSnapshot(
        process_state=_text(metrics.get("process_state")) or "unknown",
        log_size=_nonnegative_int(metrics.get("log_size")),
        process_identity_sha256=_digest(metrics.get("process_identity_sha256")),
        artifact_sha256=hashes["artifact"],
        report_sha256=hashes["report"],
        cpu_ticks_delta=_nonnegative_int(metrics.get("cpu_ticks_delta")),
        process_count=_nonnegative_int(metrics.get("process_count")),
        child_count=_nonnegative_int(metrics.get("child_count")),
    )
    raw_before = job.get("before")
    before: Mapping[str, Any] = raw_before if isinstance(raw_before, Mapping) else {}
    report_delta_count = _report_delta_count(before, raw["report"])
    observation = _typed_observation(snapshot, raw["process"], raw["jvm"])
    payload: Dict[str, Any] = {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "job_id": job_id,
        "pid": pid,
        "pgid": pgid,
        "process_identity_token": process_identity_token,
        "captured_at": captured_at or _utc_now(),
        "observation": observation,
        "snapshot": snapshot.as_dict(),
        "report_delta_count": report_delta_count,
        "content_hashes": hashes,
        "raw": raw,
    }
    fingerprint = _canonical_sha256(payload)
    payload["diagnostic_fingerprint"] = fingerprint
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    write = write_container_text_atomic(execute, ref, body, validate_json=True)
    if not write.persisted:
        return DiagnosticBundle(
            job_id=job_id,
            pid=pid,
            pgid=pgid,
            process_identity_token=process_identity_token,
            evidence_ref=ref,
            diagnostic_fingerprint=fingerprint,
            observation=observation,
            snapshot=snapshot,
            report_delta_count=report_delta_count,
            content_hashes=hashes,
            persisted=False,
            code=write.code,
        )
    publication_attempt = publish_evidence_bytes(
        execute,
        record_kind="stall_diagnostic",
        record_id=f"stall-diagnostic-{job_id}",
        raw=body.encode("utf-8"),
    )
    if not publication_attempt.published:
        return DiagnosticBundle(
            job_id=job_id,
            pid=pid,
            pgid=pgid,
            process_identity_token=process_identity_token,
            evidence_ref=ref,
            diagnostic_fingerprint=fingerprint,
            observation=observation,
            snapshot=snapshot,
            report_delta_count=report_delta_count,
            content_hashes=hashes,
            persisted=False,
            code=publication_attempt.status,
        )
    return DiagnosticBundle(
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        process_identity_token=process_identity_token,
        evidence_ref=ref,
        diagnostic_fingerprint=fingerprint,
        observation=observation,
        snapshot=snapshot,
        report_delta_count=report_delta_count,
        content_hashes=hashes,
        persisted=True,
        code="captured",
    )


def probe_job_progress(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    previous: Optional[JobProgressSnapshot] = None,
) -> ProgressObservation:
    """Take one lightweight physical progress sample for a registered PGID."""

    identity = _job_identity(job)
    if identity is None:
        return ProgressObservation(JobProgressSnapshot(), code="invalid_registered_job_identity")
    job_id, pid, pgid = identity
    result = _execute(
        execute,
        _progress_command(job_id=job_id, pid=pid, pgid=pgid, job=job),
        timeout=_PROGRESS_PROBE_SECONDS,
        truncate_output=False,
    )
    if not _succeeded(result):
        return ProgressObservation(JobProgressSnapshot(), code="progress_probe_failed")
    output = _text(result.get("output"))
    if len(output.encode("utf-8", "replace")) > _MAX_PROGRESS_OUTPUT_BYTES:
        return ProgressObservation(JobProgressSnapshot(), code="progress_probe_oversized")
    metrics = _parse_metrics(output)
    detail = {name: metrics[name] for name in _PROBE_DETAIL_KEYS if name in metrics}
    if metrics.get("job_id") != job_id or _as_int(metrics.get("pgid")) != pgid:
        return ProgressObservation(
            JobProgressSnapshot(), code="progress_probe_identity_mismatch", detail=detail
        )
    missing = _missing_measures(metrics)
    snapshot = _partial_snapshot(metrics, missing)
    if snapshot is None:
        return ProgressObservation(
            JobProgressSnapshot(), code="progress_probe_malformed", detail=detail
        )
    signals = _progress_signals(previous, snapshot)
    return ProgressObservation(
        snapshot=snapshot,
        signals=signals,
        code="observed" if snapshot.complete else "progress_probe_incomplete",
        detail=detail,
    )


def stall_control_could_not_measure(result: "StallControlResult") -> bool:
    """Whether a stall-control step ended only because it could not measure.

    Such a step sent no signal and changed nothing; the job stays behind the
    barrier and is probed again at the next poll.
    """

    if result.code == "progress_unobservable":
        return bool(result.progress and result.progress.code in UNMEASURED_PROGRESS_CODES)
    if result.code == "diagnostic_unpersisted":
        return bool(result.diagnostic and result.diagnostic.code in UNMEASURED_DIAGNOSTIC_CODES)
    return False


def process_group_answers(execute: Callable[..., Any], job: Mapping[str, Any]) -> Optional[bool]:
    """Whether the registered group still has a live member, without a signal.

    True: a member is alive. False: ``kill -0`` says no process is in the
    group. None: the question could not be answered.
    """

    identity = _job_identity(job)
    if identity is None:
        return None
    _job_id, _pid, pgid = identity
    live = _process_group_live(execute, pgid)
    if live is not True:
        return live
    alive, _members = _group_alive(execute, pgid, after_kill=False, answered=True)
    return alive


def seal_stall_evidence(
    execute: Callable[..., Any],
    diagnostic: DiagnosticBundle,
    *,
    reason: str = "repeated_no_progress",
    sealed_at: Optional[str] = None,
) -> EvidenceSeal:
    """Seal one persisted diagnostic before any process signal is legal."""

    ref = diagnostic_seal_ref(diagnostic.job_id)
    normalized_reason = _text(reason) or _STALL_SEAL_REASON
    if normalized_reason != _STALL_SEAL_REASON:
        return EvidenceSeal(
            job_id=diagnostic.job_id,
            pgid=diagnostic.pgid,
            process_identity_token=diagnostic.process_identity_token,
            evidence_ref=ref,
            diagnostic_ref=diagnostic.evidence_ref,
            diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
            persisted=False,
            code="invalid_seal_reason",
        )
    if not diagnostic.persisted or not _digest(diagnostic.diagnostic_fingerprint):
        return EvidenceSeal(
            job_id=diagnostic.job_id,
            pgid=diagnostic.pgid,
            process_identity_token=diagnostic.process_identity_token,
            evidence_ref=ref,
            diagnostic_ref=diagnostic.evidence_ref,
            diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
            persisted=False,
            code="diagnostic_not_persisted",
        )
    payload = {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "job_id": diagnostic.job_id,
        "pgid": diagnostic.pgid,
        "process_identity_token": diagnostic.process_identity_token,
        "diagnostic_ref": diagnostic.evidence_ref,
        "diagnostic_fingerprint": diagnostic.diagnostic_fingerprint,
        "reason": normalized_reason,
        "sealed_at": sealed_at or _utc_now(),
    }
    existing_state, existing, existing_raw = _read_json_state(execute, ref)
    if existing_state == "present" and existing is not None:
        if all(existing.get(key) == value for key, value in payload.items() if key != "sealed_at"):
            canonical = json.dumps(existing, sort_keys=True, separators=(",", ":"))
            if existing_raw != canonical:
                return EvidenceSeal(
                    job_id=diagnostic.job_id,
                    pgid=diagnostic.pgid,
                    process_identity_token=diagnostic.process_identity_token,
                    evidence_ref=ref,
                    diagnostic_ref=diagnostic.evidence_ref,
                    diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
                    persisted=False,
                    code="seal_existing_raw_mismatch",
                )
            publication_check = verify_evidence_bytes(
                execute,
                record_kind="stall_seal",
                record_id=f"stall-seal-{diagnostic.job_id}",
                raw=existing_raw.encode("utf-8"),
            )
            return EvidenceSeal(
                job_id=diagnostic.job_id,
                pgid=diagnostic.pgid,
                process_identity_token=diagnostic.process_identity_token,
                evidence_ref=ref,
                diagnostic_ref=diagnostic.evidence_ref,
                diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
                persisted=publication_check.authorized,
                code=(
                    "already_sealed"
                    if publication_check.authorized
                    else f"seal_existing_{publication_check.status}"
                ),
            )
        return EvidenceSeal(
            job_id=diagnostic.job_id,
            pgid=diagnostic.pgid,
            process_identity_token=diagnostic.process_identity_token,
            evidence_ref=ref,
            diagnostic_ref=diagnostic.evidence_ref,
            diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
            persisted=False,
            code="seal_identity_conflict",
        )
    if existing_state != "absent":
        return EvidenceSeal(
            job_id=diagnostic.job_id,
            pgid=diagnostic.pgid,
            process_identity_token=diagnostic.process_identity_token,
            evidence_ref=ref,
            diagnostic_ref=diagnostic.evidence_ref,
            diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
            persisted=False,
            code=f"seal_existing_{existing_state}",
        )
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    write = write_container_text_atomic(execute, ref, body, validate_json=True)
    publication_attempt = (
        publish_evidence_bytes(
            execute,
            record_kind="stall_seal",
            record_id=f"stall-seal-{diagnostic.job_id}",
            raw=body.encode("utf-8"),
        )
        if write.persisted
        else None
    )
    persisted = bool(write.persisted and publication_attempt and publication_attempt.published)
    return EvidenceSeal(
        job_id=diagnostic.job_id,
        pgid=diagnostic.pgid,
        process_identity_token=diagnostic.process_identity_token,
        evidence_ref=ref,
        diagnostic_ref=diagnostic.evidence_ref,
        diagnostic_fingerprint=diagnostic.diagnostic_fingerprint,
        persisted=persisted,
        code=(
            "sealed"
            if persisted
            else publication_attempt.status if publication_attempt else write.code
        ),
    )


def cleanup_registered_process_group(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    seal: EvidenceSeal,
    *,
    now: Optional[Callable[[], float]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    grace_seconds: int = STALL_CLEANUP_GRACE_SECONDS,
    poll_seconds: int = 5,
) -> CleanupResult:
    """TERM -> 120s -> KILL, restricted to the sealed registered negative PGID."""

    identity = _job_identity(job)
    if identity is None:
        return CleanupResult(_text(job.get("job_id")), 0, "invalid_registered_job_identity")
    job_id, _pid, pgid = identity
    expected_token = _digest(job.get("process_identity_token"))
    if (
        not seal.persisted
        or seal.job_id != job_id
        or seal.pgid != pgid
        or seal.process_identity_token != expected_token
        or seal.evidence_ref != diagnostic_seal_ref(job_id)
        or seal.diagnostic_ref != diagnostic_bundle_ref(job_id)
    ):
        return CleanupResult(job_id, pgid, "unsealed_or_mismatched_evidence")
    seal_state, durable, seal_raw = _read_json_state(execute, seal.evidence_ref)
    if (
        seal_state != "present"
        or durable is None
        or seal_raw is None
        or not _seal_matches(durable, seal)
        or not verify_evidence_bytes(
            execute,
            record_kind="stall_seal",
            record_id=f"stall-seal-{job_id}",
            raw=seal_raw.encode("utf-8"),
        ).authorized
    ):
        return CleanupResult(job_id, pgid, "durable_seal_unavailable")
    diagnostic_state, diagnostic_payload, diagnostic_raw = _read_json_state(
        execute, seal.diagnostic_ref
    )
    durable_diagnostic = (
        _bundle_from_payload(diagnostic_payload, ref=seal.diagnostic_ref, reused=True)
        if diagnostic_state == "present" and diagnostic_payload is not None
        else None
    )
    if (
        durable_diagnostic is None
        or durable_diagnostic.job_id != job_id
        or durable_diagnostic.pid != _pid
        or durable_diagnostic.pgid != pgid
        or durable_diagnostic.process_identity_token != seal.process_identity_token
        or durable_diagnostic.diagnostic_fingerprint != seal.diagnostic_fingerprint
        or diagnostic_raw is None
        or not verify_evidence_bytes(
            execute,
            record_kind="stall_diagnostic",
            record_id=f"stall-diagnostic-{job_id}",
            raw=diagnostic_raw.encode("utf-8"),
        ).authorized
    ):
        return CleanupResult(job_id, pgid, "durable_diagnostic_unavailable")

    del now  # Every wait below is counted in polls; see KILL_WAIT_POLLS.
    sleep = sleep or time.sleep
    signalled = _signal_registered_group(
        execute,
        job,
        job_id=job_id,
        pid=_pid,
        pgid=pgid,
        sleep=sleep,
        grace_seconds=grace_seconds,
        poll_seconds=poll_seconds,
    )
    if signalled.code == "registered_identity_unverified":
        # Nothing was signalled and nothing is recorded: today's refusal.
        return signalled
    return _persist_cleanup(execute, signalled, seal)


def cancel_registered_process_group(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    now: Optional[Callable[[], float]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    grace_seconds: int = CANCEL_CLEANUP_GRACE_SECONDS,
    poll_seconds: int = 1,
) -> CleanupResult:
    """Terminate one explicitly cancelled registered process group.

    Operator cancellation is termination authority; it is not evidence that a
    progressing job stalled.  Keep that distinction by skipping the stall
    diagnostic/seal path while retaining its exact safety boundary: only the
    launcher-recorded PID == PGID whose live kernel identity still matches may
    receive TERM/KILL.  The caller records the returned physical close result.
    """

    identity = _job_identity(job)
    if identity is None:
        return CleanupResult(_text(job.get("job_id")), 0, "invalid_registered_job_identity")
    job_id, pid, pgid = identity
    del now  # Every wait below is counted in polls; see KILL_WAIT_POLLS.
    return _signal_registered_group(
        execute,
        job,
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        sleep=sleep or time.sleep,
        grace_seconds=grace_seconds,
        poll_seconds=poll_seconds,
    )


def _signal_registered_group(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    job_id: str,
    pid: int,
    pgid: int,
    sleep: Callable[[float], None],
    grace_seconds: int,
    poll_seconds: int,
) -> CleanupResult:
    """TERM, a grace, KILL and a bounded wait, for one registered group.

    The one sequence both kill paths share (the stall cleanup after its seal,
    the cancellation without one). Only the launcher-recorded PID == PGID whose
    live kernel identity still matches may receive TERM; after TERM, a group
    whose leader exited may receive KILL when every member is still in the
    session the launcher's ``setsid`` created. Both waits are counted in
    polls. Only members that are alive count: a zombie is not alive after KILL,
    nor before it unless its ``task`` directory holds more than one entry.
    """

    grace = max(0, int(grace_seconds))
    interval = max(1, int(poll_seconds))
    members: Tuple[Tuple[int, str], ...] = ()

    def check(*, after_kill: bool) -> bool:
        # A poll whose `kill -0` did not answer keeps the members last listed.
        nonlocal members
        alive, listed = _group_alive(execute, pgid, after_kill=after_kill)
        if listed is not None:
            members = listed
        return alive

    alive = check(after_kill=False)
    if not alive:
        return CleanupResult(
            job_id, pgid, "already_terminal", group_live=False, members_left=members
        )
    if not _registered_identity_matches(execute, job, job_id=job_id, pid=pid, pgid=pgid):
        return CleanupResult(job_id, pgid, "registered_identity_unverified", group_live=True)

    # The double dash and explicit leading minus are the safety boundary.  No
    # caller-owned command text or process name enters either signal command.
    term = _execute(execute, f"kill -TERM -- -{pgid}", timeout=15)
    if not _succeeded(term):
        return CleanupResult(job_id, pgid, "term_failed", group_live=True)
    remaining = grace
    alive = check(after_kill=False)
    while alive and remaining > 0:
        step = min(interval, remaining)
        sleep(float(step))
        remaining -= step
        alive = check(after_kill=False)
    if not alive:
        return CleanupResult(
            job_id,
            pgid,
            "terminated_after_term",
            term_sent=True,
            group_live=False,
            members_left=members,
        )

    killed_code = "killed"
    if not _registered_identity_matches(execute, job, job_id=job_id, pid=pid, pgid=pgid):
        # TERM often ends the session leader (the job's shell) while a forked
        # child in its group, such as a surefire JVM, lives on. The leader can
        # then no longer be re-identified, but the group is still this job's
        # when every member is in the session the launcher's setsid created.
        if not _leader_exited_with_group_in_its_session(
            execute, job, job_id=job_id, pid=pid, pgid=pgid
        ):
            return CleanupResult(
                job_id,
                pgid,
                "identity_changed_before_kill",
                term_sent=True,
                group_live=True,
                members_left=members,
            )
        killed_code = "killed_after_leader_exit"
    killed = _execute(execute, f"kill -KILL -- -{pgid}", timeout=15)
    kill_sent = _succeeded(killed)
    polls = 0
    alive = check(after_kill=kill_sent)
    # A signal that was not delivered is not waited on: nothing is dying.
    while kill_sent and alive and polls < KILL_WAIT_POLLS:
        sleep(float(KILL_WAIT_POLL_SECONDS))
        polls += 1
        alive = check(after_kill=True)
    # A group still alive after the bound keeps today's code and meaning: a
    # real survivor that can still write into the workspace.
    return CleanupResult(
        job_id,
        pgid,
        killed_code if kill_sent and not alive else "job_live_at_close",
        term_sent=True,
        kill_sent=kill_sent,
        group_live=alive,
        members_left=members,
        kill_wait_polls=polls,
    )


def control_stalled_job(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    now: Optional[Callable[[], float]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    trigger: str = STALL_CONFIRMATION_TRIGGER,
    previous: Optional[JobProgressSnapshot] = None,
    confirmation_grace_seconds: int = STALL_CONFIRMATION_GRACE_SECONDS,
    cleanup_grace_seconds: int = STALL_CLEANUP_GRACE_SECONDS,
) -> StallControlResult:
    """One controller-barrier hook for a quiet-window or wall-guard event.

    ``stall_confirmation`` may diagnose and clean only after two complete
    no-progress samples.  ``wall_guard`` is a close-budget observation: it
    never upgrades elapsed time to a stall or signal authority.  In either
    mode, a progressing job returns before a diagnostic bundle is created.
    A terminal or terminal-unpersisted ledger state spends no process wait.
    """

    job_id = _text(job.get("job_id"))
    if trigger not in {STALL_CONFIRMATION_TRIGGER, WALL_GUARD_TRIGGER}:
        return StallControlResult(job_id, "invalid_trigger", trigger=trigger)
    if _text(job.get("process_state")) == "terminal":
        return StallControlResult(job_id, "terminal_no_wait", trigger=trigger)

    first = probe_job_progress(execute, job, previous=previous)
    if not first.measured:
        return StallControlResult(job_id, "progress_unobservable", progress=first, trigger=trigger)
    if _sample_terminal(first.snapshot):
        return StallControlResult(job_id, "terminal_no_wait", progress=first, trigger=trigger)
    if first.progressing:
        # A partial sample may prove progress: what it measured moved.
        code = "wall_guard_progressing" if trigger == WALL_GUARD_TRIGGER else "progress_observed"
        return StallControlResult(job_id, code, progress=first, trigger=trigger)
    if not first.snapshot.complete:
        # ...and may never prove no-progress.
        return StallControlResult(job_id, "progress_unobservable", progress=first, trigger=trigger)
    if trigger == WALL_GUARD_TRIGGER:
        # Elapsed budget plus one quiet sample is not a repeated stall
        # signature.  The barrier caller may record an honest live-at-close,
        # but it receives no evidence seal and no signal authority here.
        return StallControlResult(
            job_id,
            "wall_guard_no_progress_unconfirmed",
            progress=first,
            trigger=trigger,
        )

    diagnostic = collect_stall_diagnostic(execute, job)
    if not diagnostic.persisted:
        return StallControlResult(
            job_id,
            "diagnostic_unpersisted",
            diagnostic=diagnostic,
            progress=first,
            trigger=trigger,
        )
    sleeper = sleep or time.sleep
    sleeper(max(0.0, float(confirmation_grace_seconds)))
    second = probe_job_progress(
        execute, job, previous=carry_forward_snapshot(previous, first.snapshot)
    )
    if not second.measured:
        return StallControlResult(
            job_id,
            "progress_unobservable",
            diagnostic=diagnostic,
            progress=second,
            trigger=trigger,
        )
    if _sample_terminal(second.snapshot):
        return StallControlResult(
            job_id,
            "terminal_no_wait",
            diagnostic=diagnostic,
            progress=second,
            trigger=trigger,
        )
    if second.progressing:
        return StallControlResult(
            job_id,
            "progress_observed",
            diagnostic=diagnostic,
            progress=second,
            trigger=trigger,
        )
    if not second.snapshot.complete:
        return StallControlResult(
            job_id,
            "progress_unobservable",
            diagnostic=diagnostic,
            progress=second,
            trigger=trigger,
        )

    seal = seal_stall_evidence(execute, diagnostic)
    if not seal.persisted:
        return StallControlResult(
            job_id,
            "seal_unpersisted",
            diagnostic=diagnostic,
            progress=second,
            seal=seal,
            trigger=trigger,
        )
    cleanup = cleanup_registered_process_group(
        execute,
        job,
        seal,
        now=now,
        sleep=sleep,
        grace_seconds=cleanup_grace_seconds,
    )
    return StallControlResult(
        job_id,
        cleanup.code,
        diagnostic=diagnostic,
        progress=second,
        seal=seal,
        cleanup=cleanup,
        trigger=trigger,
    )


def _diagnostic_command(
    *,
    job_id: str,
    pid: int,
    pgid: int,
    job: Mapping[str, Any],
    project_user: Optional[str] = None,
) -> str:
    log_path = shlex.quote(_text(job.get("log_path")))
    # The output files stay root's (the shell opens them); only the attaching
    # process changes identity.
    attach_as = (" ".join(drop_privileges_argv(project_user)) + " ") if project_user else ""
    workdir = shlex.quote(_text(job.get("working_directory")) or "/workspace")
    prefix = _probe_prefix(
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        log_path=log_path,
        workdir=workdir,
        limit_seconds=_DIAGNOSTIC_PROBE_SECONDS,
    )
    raw_emit = " ".join(
        f'printf "RAW_{name.upper()}_B64:%s\\n" "$(base64 -w 0 "$tmp/{name}")";'
        for name in _RAW_NAMES
    )
    hash_emit = " ".join(
        f'printf "{name.upper()}_SHA256:%s\\n" "$(sha256sum "$tmp/{name}" | awk \'{{print $1}}\')";'
        for name in _RAW_NAMES
    )
    return (
        "set +e; tmp=$(mktemp -d /tmp/sag-job-diagnostic.XXXXXX) || exit 70; "
        "trap 'rm -r -- \"$tmp\"' EXIT; "
        + prefix
        + f"ps -eo pid=,ppid=,pgid=,sid=,etimes=,pcpu=,stat=,wchan=,comm=,args= "
        f"| awk -v g={pgid} '$3 == g' | head -n 128 | head -c 131072 "
        '> "$tmp/process"; '
        f"awk -v g={pgid} '$3 == g {{print $1, $2, $3, $4, $9, substr($0,index($0,$10))}}' "
        '"$tmp/process" | sha256sum | awk \'{print $1}\' > "$tmp/identity.sha"; '
        "pids=$(awk '{print $1}' \"$tmp/process\"); "
        "bounded_pids=$(printf '%s\\n' $pids | head -n 32); "
        "{ for p in $bounded_pids; do printf 'PID %s\\n' \"$p\"; "
        'ls -l "/proc/$p/fd" 2>/dev/null | head -n 32; done; } '
        '| head -n 128 | head -c 131072 > "$tmp/fd"; '
        '{ if command -v ss >/dev/null 2>&1 && [ -n "$bounded_pids" ]; then '
        "pid_regex=$(printf '%s|' $bounded_pids); pid_regex=${pid_regex%|}; "
        'timeout --kill-after=1 3 ss -tanp 2>/dev/null | grep -E "pid=($pid_regex),"; '
        'fi; } | head -n 128 | head -c 131072 > "$tmp/socket"; '
        f"timeout --kill-after=2 4 find {workdir} \\( -path '*/target/*' "
        "-o -path '*/build/*' "
        "-o -path '*/.setup_agent/pytest-reports/*' \\) -type f "
        "-printf '%T@\\t%s\\t%p\\n' 2>/dev/null | head -n 2048 | sort -nr "
        '| head -n 512 | head -c 131072 > "$tmp/artifact"; '
        f"timeout --kill-after=2 6 find {workdir} -type f "
        "\\( -path '*/surefire-reports/*.xml' "
        "-o -path '*/failsafe-reports/*.xml' -o -path '*/test-results/*/*.xml' "
        "-o -path '*/pytest-reports/*.xml' \\) -exec sha256sum {} + 2>/dev/null "
        '| head -n 512 | head -c 131072 > "$tmp/report"; '
        + _jvm_dump_script(attach_as)
        + f'tail -n 120 {log_path} 2>/dev/null | head -c 65536 > "$tmp/log_tail"; '
        f"printf 'JOB_ID:{job_id}\\nPGID:{pgid}\\n'; "
        "printf 'PROCESS_STATE:%s\\n' \"$process_state\"; "
        "printf 'LOG_SIZE:%s\\n' \"$log_size\"; "
        "printf 'CPU_TICKS_DELTA:%s\\n' \"$cpu_delta\"; "
        "printf 'PROCESS_COUNT:%s\\n' \"$process_count\"; "
        "printf 'CHILD_COUNT:%s\\n' \"$child_count\"; "
        'printf \'PROCESS_IDENTITY_SHA256:%s\\n\' "$(cat "$tmp/identity.sha")"; '
        "printf 'JVM_ATTEMPTED:%s\\n' \"$jvm_attempted\"; " + hash_emit + raw_emit
    )


def _jvm_dump_script(attach_as: str) -> str:
    """Thread-dump every java process in the job's group, newest first.

    Reads the group's ``ps`` rows in ``$tmp/process`` (field 5 is the elapsed
    seconds, field 9 the command name) and dumps at most ``_JVM_DUMP_LIMIT``
    JVMs, the most recently started first: a build tool's forked test JVM
    starts after the build tool's own and is the likelier one to be hung. Each
    dump goes to its own file, ``$tmp/jvm-<pid>``, attached as ``attach_as``
    (the project user, when one is configured) under the same timeout and
    400-line bound the single dump had. The files are joined into the one
    ``jvm`` section, each under a ``==> jvm-<pid> <==`` line, and the section
    keeps its byte cap, so the bundle's shape and hashes are unchanged.
    """

    return (
        "java_pids=$(awk '$9 ~ /(^|\\/)java/ {print $5, $1}' \"$tmp/process\" "
        f"| sort -k1,1n -k2,2nr | head -n {_JVM_DUMP_LIMIT} | awk '{{print $2}}'); "
        'jvm_attempted=0; : > "$tmp/jvm"; '
        "for java_pid in $java_pids; do "
        "if command -v jcmd >/dev/null 2>&1; then "
        f'jvm_attempted=1; timeout --kill-after=2 10 {attach_as}jcmd "$java_pid" Thread.print '
        '> "$tmp/jvm-$java_pid" 2>&1; '
        "elif command -v jstack >/dev/null 2>&1; then jvm_attempted=1; "
        f'timeout --kill-after=2 10 {attach_as}jstack "$java_pid" > "$tmp/jvm-$java_pid" 2>&1; '
        "else break; fi; "
        "printf '==> jvm-%s <==\\n' \"$java_pid\" >> \"$tmp/jvm\"; "
        'head -n 400 "$tmp/jvm-$java_pid" >> "$tmp/jvm"; done; '
        'head -c 262144 "$tmp/jvm" > "$tmp/jvm.bounded"; '
        'mv "$tmp/jvm.bounded" "$tmp/jvm"; '
    )


def _progress_command(*, job_id: str, pid: int, pgid: int, job: Mapping[str, Any]) -> str:
    """One progress sample: five parts, each measured or reported missing.

    Each listing's exit status is printed (``*_RC``) beside its ``*_COMPLETE``
    flag, with the last line of its stderr (``*_ERR``, at most 200 bytes), so a
    part that could not be measured can be explained afterwards. A ``ps`` whose
    status is non-zero is tried once more while time remains inside the
    probe's own limit.
    """

    log_path = shlex.quote(_text(job.get("log_path")))
    workdir = shlex.quote(_text(job.get("working_directory")) or "/workspace")
    prefix = _probe_prefix(
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        log_path=log_path,
        workdir=workdir,
        limit_seconds=_PROGRESS_PROBE_SECONDS,
    )
    identity_ps = (
        "timeout --kill-after=1 3 ps -eo pid=,ppid=,pgid=,sid=,comm=,args= "
        '> "$tmp/identity.ps" 2> "$tmp/identity.err"'
    )
    return (
        "set +e; set -o pipefail; tmp=$(mktemp -d /tmp/sag-job-progress.XXXXXX) || exit 70; "
        "trap 'rm -r -- \"$tmp\"' EXIT; "
        + prefix
        + f"{identity_ps}; identity_rc=$?; "
        f'if [ "$identity_rc" -ne 0 ] && sag_can_retry 4; then {identity_ps}; identity_rc=$?; fi; '
        f"awk -v g={pgid} '$3 == g' \"$tmp/identity.ps\" | sha256sum | awk '{{print $1}}' "
        '> "$tmp/identity.sha"; '
        f"timeout --kill-after=2 8 find {workdir} \\( -path '*/target/*' "
        "-o -path '*/build/*' "
        "-o -path '*/.setup_agent/pytest-reports/*' \\) -type f "
        "-printf '%T@\\t%s\\t%p\\n' 2> \"$tmp/artifact.err\" | sha256sum | awk '{print $1}' "
        '> "$tmp/artifact.sha"; artifact_rc=$?; '
        f"timeout --kill-after=2 4 find {workdir} -type f "
        "\\( -path '*/surefire-reports/*.xml' "
        "-o -path '*/failsafe-reports/*.xml' -o -path '*/test-results/*/*.xml' "
        "-o -path '*/pytest-reports/*.xml' \\) -printf '%T@\\t%s\\t%p\\n' 2> \"$tmp/report.err\" "
        "| sha256sum | awk '{print $1}' > \"$tmp/report.sha\"; report_rc=$?; "
        f"printf 'JOB_ID:{job_id}\\nPGID:{pgid}\\n'; "
        "printf 'PROCESS_STATE:%s\\n' \"$process_state\"; "
        "printf 'LOG_SIZE:%s\\n' \"$log_size\"; "
        "printf 'CPU_TICKS_DELTA:%s\\n' \"$cpu_delta\"; "
        "printf 'PROCESS_COUNT:%s\\n' \"$process_count\"; "
        "printf 'CHILD_COUNT:%s\\n' \"$child_count\"; "
        '[ "$identity_rc" -eq 0 ] && identity_complete=1 || identity_complete=0; '
        '[ "$artifact_rc" -eq 0 ] && artifact_complete=1 || artifact_complete=0; '
        '[ "$report_rc" -eq 0 ] && report_complete=1 || report_complete=0; '
        "printf 'LOG_COMPLETE:%s\\n' \"$log_complete\"; "
        "printf 'PROCESS_COMPLETE:%s\\n' \"$process_complete\"; "
        "printf 'IDENTITY_COMPLETE:%s\\n' \"$identity_complete\"; "
        "printf 'ARTIFACT_COMPLETE:%s\\n' \"$artifact_complete\"; "
        "printf 'REPORT_COMPLETE:%s\\n' \"$report_complete\"; "
        "printf 'PROCESS_RC:%s\\nIDENTITY_RC:%s\\nARTIFACT_RC:%s\\nREPORT_RC:%s\\n' "
        '"$process_rc" "$identity_rc" "$artifact_rc" "$report_rc"; '
        '[ "$process_rc" -eq 0 ] || '
        "printf 'PROCESS_ERR:%s\\n' \"$(sag_last_err \"$tmp/process.err\")\"; "
        '[ "$identity_rc" -eq 0 ] || '
        "printf 'IDENTITY_ERR:%s\\n' \"$(sag_last_err \"$tmp/identity.err\")\"; "
        '[ "$artifact_rc" -eq 0 ] || '
        "printf 'ARTIFACT_ERR:%s\\n' \"$(sag_last_err \"$tmp/artifact.err\")\"; "
        '[ "$report_rc" -eq 0 ] || '
        "printf 'REPORT_ERR:%s\\n' \"$(sag_last_err \"$tmp/report.err\")\"; "
        'printf \'PROCESS_IDENTITY_SHA256:%s\\n\' "$(cat "$tmp/identity.sha")"; '
        'printf \'ARTIFACT_SHA256:%s\\n\' "$(cat "$tmp/artifact.sha")"; '
        'printf \'REPORT_SHA256:%s\\n\' "$(cat "$tmp/report.sha")"'
    )


def _probe_prefix(
    *,
    job_id: str,
    pid: int,
    pgid: int,
    log_path: str,
    workdir: str,
    limit_seconds: int = _PROGRESS_PROBE_SECONDS,
) -> str:
    """The log size, the group's pid list and its CPU ticks, each one checked.

    A failed log read leaves ``log_complete=0`` (never a size of 0). A ``ps``
    that fails twice leaves the process state ``unknown``, never ``terminal``:
    an empty pid list from a dead ``ps`` is not a finished job.
    """

    del pid, workdir
    # `/proc/<pid>/stat` has a parenthesized comm field which may contain
    # spaces.  Strip through the final `)` before selecting original fields
    # 14/15 (now positions 12/13) so CPU activity is based on tick DELTA, not
    # lifetime-average `%CPU`.
    pid_ps = 'timeout --kill-after=1 3 ps -eo pid=,pgid= > "$tmp/pids.ps" 2> "$tmp/process.err"'
    return (
        f"job_id={shlex.quote(job_id)}; pgid={pgid}; sag_limit={int(limit_seconds)}; "
        # A retry is tried only while it can still finish inside the limit.
        'sag_can_retry() { [ $((SECONDS + 1 + $1)) -lt "$sag_limit" ]; }; '
        "sag_last_err() { tail -n 1 \"$1\" 2>/dev/null | head -c 200 | tr -d '\\r\\n'; }; "
        f"if log_size=$(wc -c 2>/dev/null < {log_path}); then log_complete=1; "
        "else log_size=0; log_complete=0; fi; "
        f"{pid_ps}; process_rc=$?; "
        f'if [ "$process_rc" -ne 0 ] && sag_can_retry 4; then {pid_ps}; process_rc=$?; fi; '
        'if [ "$process_rc" -eq 0 ]; then process_complete=1; '
        f"pids=$(awk -v g={pgid} '$2 == g {{print $1}}' \"$tmp/pids.ps\"); "
        'else process_complete=0; pids=""; fi; '
        "sum_ticks() { total=0; for p in $pids; do "
        'line=$(cat "/proc/$p/stat" 2>/dev/null) || continue; '
        "rest=${line##*) }; set -- $rest; u=${12:-0}; s=${13:-0}; "
        "total=$((total + u + s)); done; printf '%s' \"$total\"; }; "
        "ticks_before=$(sum_ticks); sleep 1; ticks_after=$(sum_ticks); "
        'cpu_delta=$((ticks_after - ticks_before)); [ "$cpu_delta" -ge 0 ] || cpu_delta=0; '
        "process_count=$(printf '%s\\n' $pids | awk 'NF {n++} END {print n+0}'); "
        "child_count=$((process_count > 0 ? process_count - 1 : 0)); "
        'if [ "$process_complete" -ne 1 ]; then process_state=unknown; '
        'elif [ "$process_count" -gt 0 ]; then process_state=running; '
        "else process_state=terminal; fi; "
    )


def _group_member_command(pgid: int) -> str:
    """List the group's members with their state, from the proc entries only.

    One shell loop with builtins over ``<proc>/<pid>/stat``: no ``ps``, no
    process per entry. Each member prints ``MEMBER:<pid> <state> <sid>
    <threads>``; the last line, ``GROUP_SCAN:<entries read>``, says the
    listing ran at all (a shell can always read its own entry). The proc
    root is ``_PROC_ROOT``, ``/proc`` everywhere but in tests.
    """

    root = shlex.quote(_PROC_ROOT)
    return (
        f"scanned=0; for d in {root}/[0-9]*; do "
        '{ read -r line < "$d/stat"; } 2>/dev/null || continue; '
        "scanned=$((scanned + 1)); rest=${line##*) }; set -- $rest; "
        f'[ "$3" = "{int(pgid)}" ] || continue; state=$1; sid=$4; '
        'set -- "$d"/task/[0-9]*; threads=$#; [ -e "$1" ] || threads=0; '
        f"printf 'MEMBER:%s %s %s %s\\n' \"${{d#{root}/}}\" \"$state\" \"$sid\" \"$threads\"; "
        "done; printf 'GROUP_SCAN:%s\\n' \"$scanned\""
    )


def _parse_probe_output(output: str) -> Optional[Tuple[Dict[str, str], Dict[str, str]]]:
    metrics = _parse_metrics(output)
    raw: Dict[str, str] = {}
    for name in _RAW_NAMES:
        encoded = metrics.get(f"raw_{name}_b64")
        if encoded is None:
            return None
        try:
            raw[name] = base64.b64decode(encoded, validate=True).decode("utf-8", "replace")
        except (ValueError, UnicodeError):
            return None
    return metrics, raw


def _parse_metrics(output: str) -> Dict[str, str]:
    metrics: Dict[str, str] = {}
    allowed = {
        "job_id",
        "pgid",
        "process_state",
        "log_size",
        "cpu_ticks_delta",
        "process_count",
        "child_count",
        "process_identity_sha256",
        "artifact_sha256",
        "report_sha256",
        "jvm_attempted",
        "identity_complete",
        "artifact_complete",
        "report_complete",
        "log_complete",
        "process_complete",
        *_PROBE_DETAIL_KEYS,
        *(f"{name}_sha256" for name in _RAW_NAMES),
        *(f"raw_{name}_b64" for name in _RAW_NAMES),
    }
    for line in output.splitlines():
        key, separator, value = line.partition(":")
        normalized = key.strip().lower()
        if separator and normalized in allowed and normalized not in metrics:
            metrics[normalized] = value.strip()
    return metrics


_PROBE_DETAIL_KEYS = (
    "process_rc",
    "identity_rc",
    "artifact_rc",
    "report_rc",
    "process_err",
    "identity_err",
    "artifact_err",
    "report_err",
)


def _missing_measures(metrics: Mapping[str, Any]) -> Tuple[str, ...]:
    """Which parts of a progress sample were not measured.

    The three listings must say ``1``. The log and process flags are newer: an
    output without them (every earlier run's) measured both, unless its
    process state is not one a measurement can give.
    """

    missing = []
    if metrics.get("log_complete", "1") != "1":
        missing.append("log")
    if metrics.get("process_complete", "1") != "1" or _text(
        metrics.get("process_state")
    ) not in {"running", "terminal"}:
        missing.append("process")
    for measure in ("identity", "artifact", "report"):
        if metrics.get(f"{measure}_complete") != "1":
            missing.append(measure)
    return tuple(missing)


def _partial_snapshot(
    metrics: Mapping[str, Any], missing: Tuple[str, ...]
) -> Optional[JobProgressSnapshot]:
    """The measured parts of a sample, or None when one of them is malformed."""

    values: Dict[str, Any] = {}
    if "log" not in missing:
        log_size = _as_int(metrics.get("log_size"))
        if log_size is None or log_size < 0:
            return None
        values["log_size"] = log_size
    if "process" not in missing:
        state = _text(metrics.get("process_state"))
        numbers = [
            _as_int(metrics.get(name))
            for name in ("cpu_ticks_delta", "process_count", "child_count")
        ]
        if any(number is None or number < 0 for number in numbers):
            return None
        cpu, count, children = (int(number) for number in numbers if number is not None)
        if children > count or (state == "running") != (count > 0):
            return None
        values.update(
            process_state=state,
            cpu_ticks_delta=cpu,
            process_count=count,
            child_count=children,
        )
    for measure, name in (
        ("identity", "process_identity_sha256"),
        ("artifact", "artifact_sha256"),
        ("report", "report_sha256"),
    ):
        if measure in missing:
            continue
        digest = _digest(metrics.get(name))
        if not digest:
            return None
        values[name] = digest
    return JobProgressSnapshot(**values, missing=missing)


def _sample_terminal(snapshot: JobProgressSnapshot) -> bool:
    """A measured empty group. An unmeasured process state is never terminal."""

    return snapshot.measured("process") and snapshot.process_state == "terminal"


def _valid_snapshot_metrics(metrics: Mapping[str, Any]) -> bool:
    state = _text(metrics.get("process_state"))
    if state not in {"running", "terminal"}:
        return False
    numbers = {
        name: _as_int(metrics.get(name))
        for name in (
            "log_size",
            "cpu_ticks_delta",
            "process_count",
            "child_count",
        )
    }
    if any(value is None or value < 0 for value in numbers.values()):
        return False
    process_count = numbers["process_count"]
    child_count = numbers["child_count"]
    if process_count is None or child_count is None or child_count > process_count:
        return False
    if (state == "running") != (process_count > 0):
        return False
    return all(
        _digest(metrics.get(name))
        for name in (
            "process_identity_sha256",
            "artifact_sha256",
            "report_sha256",
        )
    )


def _typed_observation(snapshot: JobProgressSnapshot, process: str, jvm: str) -> str:
    """Classify only physical bundle content; project identity is unavailable."""

    jvm_lower = jvm.casefold()
    process_lower = process.casefold()
    if "deadlock" in jvm_lower:
        return "deadlock_signature"
    if snapshot.cpu_active:
        return "cpu_active"
    if "thread.join" in jvm_lower and (" waiting" in jvm_lower or "waiting " in jvm_lower):
        return "thread_join_wait"
    if any(marker in process_lower for marker in ("io_schedule", "wait_on_page", "blk_mq")):
        return "io_wait"
    return "unknown"


def _progress_signals(
    previous: Optional[JobProgressSnapshot], current: JobProgressSnapshot
) -> Tuple[str, ...]:
    signals = []
    if previous is not None:
        # Only parts both sides measured can be compared; a missing hash is
        # empty and `_changed` never counts it.
        if (
            current.measured("log")
            and previous.measured("log")
            and current.log_size > previous.log_size
        ):
            signals.append("log_growth")
        if _changed(previous.artifact_sha256, current.artifact_sha256):
            signals.append("artifact_delta")
        if _changed(previous.report_sha256, current.report_sha256):
            signals.append("report_delta")
        if _changed(previous.process_identity_sha256, current.process_identity_sha256):
            signals.append("child_process_transition")
    return tuple(dict.fromkeys(signals))


def _changed(before: str, after: str) -> bool:
    return bool(before and after and before != after)


def _report_delta_count(before: Mapping[str, Any], report_raw: str) -> int:
    current: Dict[str, str] = {}
    for line in report_raw.splitlines():
        digest, separator, path = line.partition("  ")
        digest = digest.strip().lstrip("\\")
        path = path.strip()
        if separator and _digest(digest) and path:
            current[path] = digest
    return sum(1 for path, digest in current.items() if _text(before.get(path)) != digest)


def _bundle_from_payload(
    payload: Mapping[str, Any], *, ref: str, reused: bool
) -> Optional[DiagnosticBundle]:
    try:
        if payload.get("schema_version") != DIAGNOSTIC_SCHEMA_VERSION:
            return None
        job_id = _text(payload.get("job_id"))
        pid = _positive_int(payload.get("pid"))
        pgid = _positive_int(payload.get("pgid"))
        process_identity_token = _digest(payload.get("process_identity_token"))
        fingerprint = _digest(payload.get("diagnostic_fingerprint"))
        observation = _text(payload.get("observation"))
        raw_payload = dict(payload)
        raw_payload.pop("diagnostic_fingerprint", None)
        if (
            not job_id
            or not pid
            or not pgid
            or not process_identity_token
            or observation not in _OBSERVATIONS
            or not _JOB_ID.fullmatch(job_id)
            or pid != pgid
            or ref != diagnostic_bundle_ref(job_id)
        ):
            return None
        if fingerprint != _canonical_sha256(raw_payload):
            return None
        snapshot_value = payload.get("snapshot")
        if not isinstance(snapshot_value, Mapping) or not _valid_snapshot_metrics(snapshot_value):
            return None
        hashes = payload.get("content_hashes")
        if not isinstance(hashes, Mapping) or set(hashes) != set(_RAW_NAMES):
            return None
        raw = payload.get("raw")
        if not isinstance(raw, Mapping) or set(raw) != set(_RAW_NAMES):
            return None
        for name in _RAW_NAMES:
            content = raw.get(name)
            expected = _digest(hashes.get(name))
            if not isinstance(content, str) or not expected:
                return None
            if len(content.encode("utf-8", "replace")) > _RAW_MAX_BYTES[name]:
                return None
            if hashlib.sha256(content.encode("utf-8", "replace")).hexdigest() != expected:
                return None
        return DiagnosticBundle(
            job_id=job_id,
            pid=pid,
            pgid=pgid,
            process_identity_token=process_identity_token,
            evidence_ref=ref,
            diagnostic_fingerprint=fingerprint,
            observation=observation,
            snapshot=JobProgressSnapshot.from_mapping(snapshot_value),
            report_delta_count=_nonnegative_int(payload.get("report_delta_count")),
            content_hashes={str(key): str(value) for key, value in hashes.items()},
            persisted=True,
            reused=reused,
            code="already_captured" if reused else "captured",
        )
    except (TypeError, ValueError):
        return None


def _invalid_bundle(job: Mapping[str, Any], code: str) -> DiagnosticBundle:
    return DiagnosticBundle(
        job_id=_text(job.get("job_id")),
        pid=_positive_int(job.get("pid")) or 0,
        pgid=_positive_int(job.get("pgid")) or 0,
        process_identity_token=_digest(job.get("process_identity_token")),
        evidence_ref=(
            diagnostic_bundle_ref(_text(job.get("job_id")))
            if _JOB_ID.fullmatch(_text(job.get("job_id")))
            else ""
        ),
        diagnostic_fingerprint="",
        observation="unknown",
        snapshot=JobProgressSnapshot(),
        persisted=False,
        code=code,
    )


def _persist_cleanup(
    execute: Callable[..., Any], result: CleanupResult, seal: EvidenceSeal
) -> CleanupResult:
    ref = diagnostic_cleanup_ref(result.job_id)
    payload = {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "job_id": result.job_id,
        "pgid": result.pgid,
        "seal_ref": seal.evidence_ref,
        "code": result.code,
        "term_sent": result.term_sent,
        "kill_sent": result.kill_sent,
        "group_live": result.group_live,
        "members_left": [
            {"pid": member_pid, "state": state} for member_pid, state in result.members_left
        ],
        "kill_wait_polls": result.kill_wait_polls,
        "recorded_at": _utc_now(),
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    logical_artifact_id = f"stall-cleanup-{result.job_id}"
    raw = body.encode("utf-8")
    for _attempt in range(3):
        authority = evidence_publication_authority_for(execute)
        head = authority.latest_head(logical_artifact_id)
        expected_publication = latest_publication_raw_sha256(execute, logical_artifact_id)
        try:
            current = read_container_text(_ExecuteOnly(execute), ref, exact_bytes=True)
        except Exception:
            return _cleanup_persistence_failure(result, ref, "read_failed")
        if head is not None:
            if head.publication_state == "revoked":
                return _cleanup_persistence_failure(result, ref, "revoked")
            current_is_host_head = bool(
                current is not None
                and verify_latest_evidence_bytes(
                    execute,
                    record_kind="stall_cleanup",
                    record_id=logical_artifact_id,
                    logical_artifact_id=logical_artifact_id,
                    raw=current.encode("utf-8"),
                ).authorized
            )
            if not current_is_host_head:
                # Complete only the exact host half of this independently
                # computed write.  Any other unverified body is container
                # tampering, not a base from which a trusted revision may grow.
                if current == body:
                    publication = publish_evidence_revision(
                        execute,
                        record_kind="stall_cleanup",
                        record_id=logical_artifact_id,
                        logical_artifact_id=logical_artifact_id,
                        raw=raw,
                        expected_previous_raw_sha256=expected_publication,
                    )
                    if publication.published:
                        return _cleanup_persisted(result, ref)
                    return _cleanup_persistence_failure(result, ref, publication.status)
                return _cleanup_persistence_failure(result, ref, "not_current")
        write = compare_publish_container_text_atomic(
            execute,
            ref,
            body,
            expected_content=current,
            validate_json=True,
        )
        if not write.persisted:
            if write.code == WRITE_COMPARE_CONFLICT:
                continue
            return _cleanup_persistence_failure(result, ref, write.code)
        publication = publish_evidence_revision(
            execute,
            record_kind="stall_cleanup",
            record_id=logical_artifact_id,
            logical_artifact_id=logical_artifact_id,
            raw=raw,
            expected_previous_raw_sha256=expected_publication,
        )
        if publication.published:
            return _cleanup_persisted(result, ref)
        return _cleanup_persistence_failure(result, ref, publication.status)
    return _cleanup_persistence_failure(result, ref, "compare_retry_exhausted")


def _cleanup_persisted(result: CleanupResult, ref: str) -> CleanupResult:
    return CleanupResult(
        result.job_id,
        result.pgid,
        result.code,
        result.term_sent,
        result.kill_sent,
        result.group_live,
        ref,
        result.members_left,
        result.kill_wait_polls,
    )


def _cleanup_persistence_failure(result: CleanupResult, ref: str, code: str) -> CleanupResult:
    return CleanupResult(
        result.job_id,
        result.pgid,
        f"cleanup_record_{code}",
        result.term_sent,
        result.kill_sent,
        result.group_live,
        ref,
        result.members_left,
        result.kill_wait_polls,
    )


class _ExecuteOnly:
    """Lossless-reader adapter for writers that receive an execute callback."""

    def __init__(self, execute: Callable[..., Any]) -> None:
        self._execute = execute
        owner = getattr(execute, "__self__", None)
        files = getattr(owner, "files", None)
        if isinstance(files, dict):
            self.files = files

    def execute_command(self, command: str, **kwargs: Any) -> Any:
        return self._execute(command, **kwargs)


def _process_group_live(execute: Callable[..., Any], pgid: int) -> Optional[bool]:
    """``kill -0`` on the group: True yes, False no process, None no answer.

    Only exit status 1 read from the command is "no such process". A command
    that raised, timed out or never reached the container said nothing.
    """

    if pgid <= 1:
        return False
    # `kill -0 -- -PGID` carries no signal. It also answers for zombies, so a
    # "yes" is only the start of the question; see `_group_alive`.
    result = _execute(execute, f"kill -0 -- -{pgid}", timeout=15)
    if _succeeded(result):
        return True
    if result.get("exit_code") == 1 and not result.get("dispatch_status"):
        return False
    return None


def _group_alive(
    execute: Callable[..., Any],
    pgid: int,
    *,
    after_kill: bool,
    answered: bool = False,
) -> Tuple[bool, Optional[Tuple[Tuple[int, str], ...]]]:
    """Whether a member of the group is alive, and the members listed.

    ``kill -0`` saying no process is in the group is gone. A ``kill -0`` that
    did not answer proves nothing, so the group counts as alive for this poll
    and no listing is returned (None: the caller keeps the last one). Otherwise
    the member listing decides: the group is gone when no member is alive. A
    listing that could not be read proves nothing either, so the group counts
    as alive. ``answered`` means the caller's own ``kill -0`` already said yes.
    """

    if not answered:
        live = _process_group_live(execute, pgid)
        if live is False:
            return False, ()
        if live is None:
            return True, None
    members = _group_members(execute, pgid)
    if members is None:
        return True, ()
    listed = tuple((member_pid, state) for member_pid, state, _threads in members)
    alive = any(
        _member_alive(state, threads, after_kill=after_kill) for _pid, state, threads in members
    )
    return alive, listed


def _member_alive(state: str, threads: int, *, after_kill: bool) -> bool:
    if state in {"X", "x"}:
        return False
    if state == "Z":
        # A zombie is gone but for its parent's reaping. Before KILL a process
        # whose main thread exited while other threads run also shows Z, so
        # only a Z with a single task entry is taken as a zombie then.
        return False if after_kill else threads != 1
    return True


def _group_members(
    execute: Callable[..., Any], pgid: int
) -> Optional[Tuple[Tuple[int, str, int], ...]]:
    """(pid, state, threads) for each member of the group, or None if unreadable."""

    result = _execute(execute, _group_member_command(pgid), timeout=15, truncate_output=False)
    if not _succeeded(result):
        return None
    members = []
    scanned = None
    for line in _text(result.get("output")).splitlines():
        key, _separator, value = line.partition(":")
        if key == "GROUP_SCAN":
            scanned = _as_int(value)
        elif key == "MEMBER":
            fields = value.split()
            if len(fields) != 4:
                return None
            member_pid, threads = _positive_int(fields[0]), _as_int(fields[3])
            if member_pid is None or threads is None or not fields[1]:
                return None
            members.append((member_pid, fields[1], threads))
    if not scanned or scanned < 1:
        return None
    return tuple(members)


def _registered_identity_matches(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    job_id: str,
    pid: int,
    pgid: int,
) -> bool:
    """Re-read launcher identity files and the live kernel session tuple."""

    expected_token = _digest(job.get("process_identity_token"))
    if not _registered_launcher_files_match(execute, job, job_id=job_id, pid=pid, pgid=pgid):
        return False
    result = _execute_answer(
        execute,
        f"ps -o pid=,pgid=,sid= -p {pid}",
        timeout=15,
    )
    if not _succeeded(result):
        return False
    rows = [line.split() for line in _text(result.get("output")).splitlines() if line.strip()]
    if rows != [[str(pid), str(pgid), str(pid)]]:
        return False
    current = _execute_answer(
        execute,
        (
            f'stat_line="$(cat /proc/{pid}/stat 2>/dev/null)" || exit 1; '
            "stat_rest=${stat_line##*) }; set -- $stat_rest; start_ticks=${20:-}; "
            'boot_id="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" || exit 1; '
            f'printf \'%s:%s:%s:%s\' "$boot_id" {pid} {pgid} "$start_ticks" '
            "| sha256sum | awk '{print $1}'"
        ),
        timeout=15,
    )
    return _succeeded(current) and _digest(current.get("output")) == expected_token


def _leader_exited_with_group_in_its_session(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    job_id: str,
    pid: int,
    pgid: int,
) -> bool:
    """Whether a group whose leader has exited is still provably this job's.

    Used only after TERM, when the leader can no longer be re-identified. The
    launcher's pid/pgid/identity files must still read as registered, the
    leader's pid must no longer exist, and every live member of the group must
    be in the session whose id is the pgid: the one the launcher's ``setsid``
    created. A reused pgid would belong to a different session.
    """

    if not _registered_launcher_files_match(execute, job, job_id=job_id, pid=pid, pgid=pgid):
        return False
    # Rows for the leader's pid (anywhere) and for every member of the group.
    listing = _execute_answer(
        execute,
        (
            "set -o pipefail; ps -eo pid=,pgid=,sid= "
            f"| awk -v p={pid} -v g={pgid} '$1 == p || $2 == g'"
        ),
        timeout=15,
        truncate_output=False,
    )
    if not _succeeded(listing):
        return False
    members = []
    for line in _text(listing.get("output")).splitlines():
        if not line.strip():
            continue
        row = [_positive_int(field) for field in line.split()]
        if len(row) != 3 or None in row:
            return False
        member_pid, member_pgid, member_sid = row
        if member_pid == pid:
            return False  # the leader's pid exists: not an exited leader
        if member_pgid != pgid or member_sid != pgid:
            return False
        members.append(member_pid)
    return bool(members)


def _registered_launcher_files_match(
    execute: Callable[..., Any],
    job: Mapping[str, Any],
    *,
    job_id: str,
    pid: int,
    pgid: int,
) -> bool:
    """Re-read the launcher's pid, pgid and identity files for this job."""

    expected_token = _digest(job.get("process_identity_token"))
    paths = {
        "pid": f"/tmp/sag_jobs/{job_id}.pid",
        "pgid": f"/tmp/sag_jobs/{job_id}.pgid",
        "identity": f"/tmp/sag_jobs/{job_id}.identity",
    }
    return bool(
        expected_token
        and _text(job.get("pid_path")) == paths["pid"]
        and _text(job.get("pgid_path")) == paths["pgid"]
        and _text(job.get("identity_path")) == paths["identity"]
        and _read_positive_integer(execute, paths["pid"]) == pid
        and _read_positive_integer(execute, paths["pgid"]) == pgid
        and _read_digest(execute, paths["identity"]) == expected_token
    )


def _execute_answer(execute: Callable[..., Any], command: str, **kwargs: Any) -> Mapping[str, Any]:
    """Run a read-only identity command until it answers, a few times at most.

    A command that failed said nothing about the identity; only an answer that
    was read can differ from the registered one.
    """

    result: Mapping[str, Any] = {}
    for _attempt in range(_IDENTITY_READ_ATTEMPTS):
        result = _execute(execute, command, **kwargs)
        if _succeeded(result):
            return result
    return result


def _read_positive_integer(execute: Callable[..., Any], path: str) -> Optional[int]:
    result = _execute_answer(execute, f"cat {shlex.quote(path)} 2>/dev/null", timeout=15)
    if not _succeeded(result):
        return None
    lines = [line.strip() for line in _text(result.get("output")).splitlines() if line.strip()]
    return _positive_int(lines[0]) if len(lines) == 1 else None


def _read_digest(execute: Callable[..., Any], path: str) -> str:
    result = _execute_answer(execute, f"cat {shlex.quote(path)} 2>/dev/null", timeout=15)
    if not _succeeded(result):
        return ""
    lines = [line.strip() for line in _text(result.get("output")).splitlines() if line.strip()]
    return _digest(lines[0]) if len(lines) == 1 else ""


def _seal_matches(payload: Optional[Mapping[str, Any]], seal: EvidenceSeal) -> bool:
    return bool(
        payload
        and payload.get("schema_version") == DIAGNOSTIC_SCHEMA_VERSION
        and _text(payload.get("job_id")) == seal.job_id
        and _as_int(payload.get("pgid")) == seal.pgid
        and _digest(payload.get("process_identity_token")) == seal.process_identity_token
        and _text(payload.get("diagnostic_ref")) == seal.diagnostic_ref
        and _text(payload.get("diagnostic_fingerprint")) == seal.diagnostic_fingerprint
        and _text(payload.get("reason")) == _STALL_SEAL_REASON
    )


def _job_identity(job: Mapping[str, Any]) -> Optional[Tuple[str, int, int]]:
    job_id = _text(job.get("job_id"))
    pid = _positive_int(job.get("pid"))
    pgid = _positive_int(job.get("pgid"))
    token = _digest(job.get("process_identity_token"))
    if not _JOB_ID.fullmatch(job_id) or pid is None or pgid is None or not token:
        return None
    # The launcher creates a new session whose leader is both PID and PGID.
    # Refusing any other shape prevents a forged ledger from redirecting a
    # cleanup signal at an unrelated group.
    if pid <= 1 or pgid <= 1 or pid != pgid:
        return None
    if _text(job.get("pid_path")) != f"/tmp/sag_jobs/{job_id}.pid":
        return None
    if _text(job.get("pgid_path")) != f"/tmp/sag_jobs/{job_id}.pgid":
        return None
    if _text(job.get("identity_path")) != f"/tmp/sag_jobs/{job_id}.identity":
        return None
    return job_id, pid, pgid


def _read_json_state(
    execute: Callable[..., Any], path: str
) -> Tuple[str, Optional[Dict[str, Any]], Optional[str]]:
    quoted = shlex.quote(path)
    result = _execute(
        execute,
        f"if [ ! -e {quoted} ]; then exit 44; fi; cat {quoted}",
        timeout=15,
    )
    if not _succeeded(result):
        if result.get("exit_code") == 44 and not result.get("dispatch_status"):
            return "absent", None, None
        return "unreadable", None, None
    raw = result.get("output")
    if not isinstance(raw, str) or not raw:
        return "invalid", None, None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return "invalid", None, raw
    if not isinstance(payload, Mapping):
        return "invalid", None, raw
    return "present", dict(payload), raw


def _execute(execute: Callable[..., Any], command: str, **kwargs: Any) -> Mapping[str, Any]:
    try:
        try:
            result = execute(command, **kwargs)
        except TypeError as exc:
            if not any(name in str(exc) for name in kwargs):
                raise
            result = execute(command)
    except Exception as exc:
        return {"exit_code": -1, "output": type(exc).__name__}
    return result if isinstance(result, Mapping) else {}


def _succeeded(result: Mapping[str, Any]) -> bool:
    return bool(result.get("exit_code") == 0 or result.get("success") is True)


def _canonical_sha256(value: Mapping[str, Any]) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _positive_int(value: Any) -> Optional[int]:
    parsed = _as_int(value)
    return parsed if parsed is not None and parsed > 0 else None


def _nonnegative_int(value: Any) -> int:
    parsed = _as_int(value)
    return parsed if parsed is not None and parsed >= 0 else 0


def _digest(value: Any) -> str:
    text = _text(value).lower()
    return text if _SHA256.fullmatch(text) else ""


__all__ = [
    "CANCEL_CLEANUP_GRACE_SECONDS",
    "KILL_WAIT_POLLS",
    "PROGRESS_MEASURES",
    "UNMEASURED_DIAGNOSTIC_CODES",
    "UNMEASURED_PROGRESS_CODES",
    "carry_forward_snapshot",
    "process_group_answers",
    "stall_control_could_not_measure",
    "CleanupResult",
    "DiagnosticBundle",
    "DIAGNOSTIC_ROOT",
    "EvidenceSeal",
    "JobProgressSnapshot",
    "ProgressObservation",
    "STALL_CLEANUP_GRACE_SECONDS",
    "STALL_CONFIRMATION_GRACE_SECONDS",
    "StallControlResult",
    "cleanup_registered_process_group",
    "cancel_registered_process_group",
    "collect_stall_diagnostic",
    "control_stalled_job",
    "diagnostic_bundle_ref",
    "diagnostic_cleanup_ref",
    "diagnostic_seal_ref",
    "probe_job_progress",
    "seal_stall_evidence",
]
