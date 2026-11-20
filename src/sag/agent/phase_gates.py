"""Evidence-backed validation for model-authored phase outcome claims.

The validator describes evidence.  It never mutates ``PhaseMachine`` and never
selects the next phase; routing belongs to ``PhaseTransitionPolicy``.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Iterable, Literal, Mapping, Optional

from loguru import logger

from sag.verdict_rates import (
    DEFICIENCY_MARKERS,
    EXECUTION_SENTENCE_PREFIX,
    STALE_CONFLICT,
    execution_sentence,
    no_execution_sentence,
)

from .control_ownership import BlockerOwner
from .evidence_records import EvidencePublicationBinding, read_live_published_json_records
from .invocation_receipts import RECEIPT_DIR, RECEIPT_SCHEMA_VERSION, validate_receipt_v2
from .phase_machine import PhaseClaim, PhaseOutcome


class ValidatorState(str, Enum):
    GREEN = "green"
    PARTIAL = "partial"
    RED = "red"
    UNAVAILABLE = "unavailable"


class ClaimDisposition(str, Enum):
    CONFIRMED = "confirmed"
    CONTRADICTED = "contradicted"
    PESSIMISTIC = "pessimistic"
    UNVERIFIABLE = "unverifiable"
    REFINED = "refined"


class GateControlDisposition(str, Enum):
    """What the controller may do after this gate observation.

    This is deliberately orthogonal to :class:`ClaimDisposition`.  The latter
    compares a model claim with project evidence; a running controller-owned
    job or a broken evidence transport is not project evidence and must not be
    encoded as a new kind of claim contradiction.
    """

    TERMINAL_CLAIMABLE = "terminal_claimable"
    WAIT_REQUIRED = "wait_required"
    HARNESS_RECOVERY_REQUIRED = "harness_recovery_required"
    REPAIR_REQUIRED = "repair_required"
    TERMINAL_BLOCKED = "terminal_blocked"


_VALIDATED_OUTCOMES = {
    ValidatorState.GREEN: PhaseOutcome.SUCCESS,
    ValidatorState.PARTIAL: PhaseOutcome.PARTIAL,
    ValidatorState.RED: PhaseOutcome.FAILED,
    ValidatorState.UNAVAILABLE: PhaseOutcome.UNKNOWN,
}

_OUTCOME_RANK = {
    PhaseOutcome.FAILED: 0,
    PhaseOutcome.PARTIAL: 1,
    PhaseOutcome.SUCCESS: 2,
}

# Plan 5 Stage C (P0-F). The one validator state each terminal claim maps to,
# so an upgrade can be capped AT the claim without inventing a state the
# claim/outcome invariant would reject.
_CLAIM_VALIDATOR_STATE = {
    PhaseOutcome.FAILED: ValidatorState.RED,
    PhaseOutcome.PARTIAL: ValidatorState.PARTIAL,
    PhaseOutcome.SUCCESS: ValidatorState.GREEN,
}

# Domain rollup contract (plan §"Binding notes (Stage C)"): the sealed value is
# ``{"<root>": {"state": ..., "blocker": "<detail>"?}}``. A domain in any of
# these states has NOT closed, so no gate may refine a claim upward past it.
_UNCLOSED_DOMAIN_STATES = frozenset({"failed", "blocked", "untried"})

# Stable storage-path compatibility for historical/forensic tooling.  Live
# gate reads import the strict assessment-ledger API rather than trusting this
# container directory directly.
ASSESSMENT_DIR = "/workspace/.setup_agent/evidence_assessments"

# Plan 8 §3.2/§3.3: the job ids of every obligation the ledger still has open
# when this phase was graded. Present ONLY when something is open, so a run
# that never detached anything seals byte-identical facts — and a transcript
# recorded before Plan 8 carries no such key, which is why the cap below reads
# the fact rather than the container (replay must reproduce a gate offline).
OPEN_OBLIGATIONS_FACT = "run.open_job_obligations"
# Schema-v2 lifecycle facts.  ``OPEN_OBLIGATIONS_FACT`` remains the compact
# compatibility cap/replay basis; these orthogonal facts say WHY a job has no
# durable terminal receipt so control never confuses waiting, harness recovery,
# and project repair.
JOB_BARRIER_FACT = "run.job_controller_barrier"
TERMINAL_UNPERSISTED_FACT = "run.job_terminal_unpersisted"
JOB_INTEGRITY_FACT = "run.job_integrity_failures"
# The state the PHYSICAL inspection returned, recorded beside the obligations
# that cap it. The cap rewrites the validator state, so the gate result alone
# cannot say whether a PARTIAL came from the physical oracle or from the cap on
# a GREEN one — and two consumers need that distinction (the untried-islands
# rule and the blocked-on-green guard, both of which keyed on `success` being
# reachable). Written by `_inspect_phase` under the same presence rule as the
# obligations fact — only when something is open — so a run that never detached
# anything seals byte-identical facts and a pre-Plan-8 transcript carries
# neither key.
PHYSICAL_STATE_FACT = "run.physical_validator_state"
# Whether the run's evidence was already sealed when this phase was graded. A
# sealed run settles nothing (§3.2), so an obligation it names can never be
# discharged; see `settled_validator_state`.
EVIDENCE_SEALED_FACT = "run.evidence_sealed"
ANALYSIS_RECOVERY_FACT = "run.analysis_recovery"
# The conflict the controller records when it discloses a job as still live at
# the report reserve (`_record_live_jobs_at_close`). It is the durable, replayed
# form of that disclosure, which is why the gate reads it from run state rather
# than from an engine-held set: a resumed run must release the same jobs.
LIVE_AT_CLOSE_CONFLICT_PREFIX = "job_live_at_close:"
# How many job ids a capped reason spells out before it says "+N more". The
# count itself is never dropped: a bound on a message is not a bound on a fact.
_MAX_NAMED_JOBS = 3

# Receipt/assessment schema versions this reader understands. v1 wrote no
# ``schema_version`` guarantee beyond the constant 1 and the live schema
# (``RECEIPT_SCHEMA_VERSION``) only ADDS keys to it, so both derive
# identically; any other version is skipped rather than coerced (spec §C4: no
# silent coercion).

# Failure-class typed codes (spec §C4/§C5). ONLY these turn a receipt
# semantically failed, overriding its own exit 0. Deliberately small and
# explicit: per §C5 a mismatch is not automatically a contradiction, so
# unknown/blocked/diagnostic codes leave the raw exit standing and a typed code
# nobody writes yet cannot silently acquire failure authority.
#   compile_no_source_mismatch — the gradle NO-SOURCE downgrade migrated off
#       the deleted ``mark_semantic_failure`` receipt rewrite.
#   semantic_failure — the generic successor of that same field, for any runner
#       that condemns its own zero-exit invocation.
_FAILURE_CLASS_ASSESSMENT_CODES = frozenset(
    {
        "compile_no_source_mismatch",
        "semantic_failure",
    }
)

_ANALYSIS_STATUS_PROJECTIONS = {
    "analysis_trunk_missing": (
        "Project survey facts are not persisted on the trunk.",
        (),
    ),
    "analysis_static_count_missing": (
        "Project survey facts exist, but no static test-count fact was observed.",
        (),
    ),
    "analysis_facts_missing": (
        "No persisted project survey facts were observed.",
        (),
    ),
}
_ANALYSIS_HARNESS_FAILURE_CODES = frozenset(
    {
        "analysis_trunk_missing",
        "analysis_facts_missing",
        "analysis_unavailable",
    }
)
ANALYSIS_FACTS_RECOVERY_CODES = frozenset({"analysis_trunk_missing", "analysis_facts_missing"})


GATE_DECISION_ID_PREFIX = "gate-"
_GATE_DECISION_ID_CHARS = 32

# A repair assessment's SUBJECT is the gate it was made about, not the grading
# itself — a different namespace, and it shared the `gate-` prefix with
# `decision_id`. Only their digest lengths kept them apart, so a reader (or any
# fence keyed on the prefix) could not tell a decision from a thing assessed.
# Deliberately not `gate-`-prefixed: telling them apart must not require
# counting characters.
GATE_ASSESSMENT_SUBJECT_PREFIX = "gate_assessment-"


def _gate_identity(fields: Mapping[str, Any]) -> str:
    """Name one grading by what it says, never by when it was constructed.

    A content digest — not a uuid — because the same statement has to carry the
    same name in the live stream, in the embedded copy, and in an offline replay
    of bytes recorded before this field existed. ``default=str`` keeps an
    unserializable fact from turning identity into an exception.
    """
    body = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()
    return f"{GATE_DECISION_ID_PREFIX}{digest[:_GATE_DECISION_ID_CHARS]}"


def claim_identity(claim: PhaseClaim) -> str:
    """Name one claim by what it asserts (spec §3.4).

    A delivered word and the decision that seals it pair by this name — live in
    ``_delivered_gates`` and offline in replay. Adjacency in the stream is not
    the pairing: a second grading of the SAME claim must supersede the word the
    model read, while a close of a different claim owes it nothing.
    """
    body = json.dumps(claim.to_metadata(), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()


@dataclass(frozen=True)
class GateResult:
    accepted: bool
    validated_outcome: PhaseOutcome | str
    claim_disposition: ClaimDisposition | str
    validator_state: ValidatorState | str
    control_disposition: GateControlDisposition | str = GateControlDisposition.TERMINAL_CLAIMABLE
    blocker_owner: BlockerOwner | str = BlockerOwner.NONE
    reason: str = ""
    evidence_refs: tuple[str, ...] = ()
    suggestions: tuple[str, ...] = ()
    code: str = ""
    validated_facts: Mapping[str, Any] = field(default_factory=dict)
    claim: PhaseClaim | None = None
    # Spec 2026-08-14 §3.3. `supersedes` names the grading this one replaces, so
    # two gradings in sequence can never be read as one statement.
    supersedes: str = ""
    # DERIVED, never supplied: the identity is a function of what the grading
    # says, so any `replace` that changes a word necessarily renames the
    # decision, and no caller can hold an id over content it no longer matches.
    decision_id: str = field(init=False, default="", compare=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.accepted, bool):
            raise TypeError("gate accepted flag must be boolean")
        validated_outcome = PhaseOutcome(self.validated_outcome)
        claim_disposition = ClaimDisposition(self.claim_disposition)
        validator_state = ValidatorState(self.validator_state)
        control_disposition = GateControlDisposition(self.control_disposition)
        blocker_owner = BlockerOwner(self.blocker_owner)
        object.__setattr__(self, "validated_outcome", validated_outcome)
        object.__setattr__(self, "claim_disposition", claim_disposition)
        object.__setattr__(self, "validator_state", validator_state)
        object.__setattr__(self, "control_disposition", control_disposition)
        object.__setattr__(self, "blocker_owner", blocker_owner)
        if validated_outcome is not _VALIDATED_OUTCOMES[validator_state]:
            raise ValueError("validated outcome must match the validator state")
        # Spec §2.3, at the ONE place every producer passes through: an
        # upgrading word may not arrive wearing a sentence that says the
        # evidence fell short. `_GradedDecision` held this for `_inspect_test`
        # alone while the four engine closes hand-write their reasons and the
        # build gate assembles its own — so ignite's pairing stayed
        # constructible everywhere the fence was not looking.
        refuse_direction_contradiction(validator_state, self.reason, self.code)
        expected_accepted = claim_disposition is not ClaimDisposition.CONTRADICTED
        if self.accepted is not expected_accepted:
            raise ValueError("gate acceptance conflicts with the claim disposition")
        object.__setattr__(self, "evidence_refs", tuple(dict.fromkeys(self.evidence_refs)))
        object.__setattr__(self, "suggestions", tuple(self.suggestions))
        if not isinstance(self.validated_facts, Mapping):
            raise TypeError("validated facts must be a mapping")
        object.__setattr__(self, "validated_facts", dict(self.validated_facts))
        object.__setattr__(self, "supersedes", str(self.supersedes or ""))
        object.__setattr__(self, "decision_id", _gate_identity(self._graded_body()))

    def _graded_body(self) -> dict[str, Any]:
        """Everything this grading asserts, and nothing about where it landed."""
        return {
            "accepted": self.accepted,
            "validated_outcome": PhaseOutcome(self.validated_outcome).value,
            "claim_disposition": ClaimDisposition(self.claim_disposition).value,
            "validator_state": ValidatorState(self.validator_state).value,
            "control_disposition": GateControlDisposition(self.control_disposition).value,
            "blocker_owner": BlockerOwner(self.blocker_owner).value,
            "reason": self.reason,
            "evidence_refs": list(self.evidence_refs),
            "suggestions": list(self.suggestions),
            "code": self.code,
            "validated_facts": dict(self.validated_facts),
            "supersedes": self.supersedes,
        }

    @property
    def disposition(self) -> ClaimDisposition:
        return ClaimDisposition(self.claim_disposition)

    def with_claim(self, claim: PhaseClaim) -> "GateResult":
        if self.claim is not None and self.claim != claim:
            raise ValueError("gate result already belongs to a different phase claim")
        return replace(self, claim=claim)

    def superseding(self, prior: "GateResult") -> "GateResult":
        """Name the grading this one replaces, and take a new identity for it."""
        if not prior.decision_id:
            raise ValueError("a superseded gate result must carry a decision id")
        return replace(self, supersedes=prior.decision_id)

    def to_metadata(self) -> dict[str, Any]:
        """THE serialization of this grading. Every sink writes this dict.

        polaris S10 embedded one shape in the tool result and assembled another
        for the control event; the two disagreed on the outcome word on adjacent
        lines. There is one producer now, so the copies cannot drift.
        """
        body = self._graded_body()
        body["decision_id"] = self.decision_id
        # Absent stays absent: an archived v1/v2 gate superseded nothing, and a
        # first grading superseded nothing either.
        if not self.supersedes:
            body.pop("supersedes")
        return body

    @classmethod
    def from_metadata(
        cls,
        value: dict[str, Any],
        *,
        claim: PhaseClaim | None = None,
    ) -> "GateResult":
        if not isinstance(value, Mapping):
            raise TypeError("gate metadata must be a mapping")
        accepted = value.get("accepted")
        if not isinstance(accepted, bool):
            raise TypeError("gate metadata accepted flag must be boolean")
        facts = value.get("validated_facts") or {}
        if not isinstance(facts, Mapping):
            raise TypeError("gate metadata validated facts must be a mapping")
        return cls(
            accepted=accepted,
            validated_outcome=value.get("validated_outcome", PhaseOutcome.UNKNOWN),
            claim_disposition=value.get("claim_disposition", ClaimDisposition.UNVERIFIABLE),
            validator_state=value.get("validator_state", ValidatorState.UNAVAILABLE),
            control_disposition=value.get(
                "control_disposition", GateControlDisposition.TERMINAL_CLAIMABLE
            ),
            blocker_owner=value.get("blocker_owner", BlockerOwner.NONE),
            reason=str(value.get("reason") or ""),
            evidence_refs=tuple(value.get("evidence_refs") or ()),
            suggestions=tuple(value.get("suggestions") or ()),
            code=str(value.get("code") or ""),
            validated_facts=dict(facts),
            claim=claim,
            supersedes=str(value.get("supersedes") or ""),
        )


GateObservationOrigin = Literal["terminal_claim", "engine_close", "outcome_revision"]


def gate_observation_text(
    gate: "GateResult",
    *,
    phase: str,
    origin: GateObservationOrigin = "terminal_claim",
    superseded: "GateResult | None" = None,
) -> str:
    """The one renderer of the word a gate states to the model.

    camel §0.7 read *"validated outcome 'failed'"* while the record read
    `unknown` because the sentence the model saw was written in one file and the
    sealed decision in another. Every sink that states a word calls this, so the
    text and the record cannot come from different objects.
    """
    outcome = PhaseOutcome(gate.validated_outcome).value
    compilation = (
        phase == "build"
        and gate.validated_facts.get("build.validation_scope") == "compilation_evidence"
    )
    label = "compilation-evidence outcome" if compilation else "outcome"
    if origin == "terminal_claim":
        text = (
            f"Phase '{phase}' terminal claim accepted with validated {label} "
            f"'{outcome}'. Awaiting engine routing."
        )
    elif origin == "engine_close":
        text = (
            f"PHASE_CLOSED: the harness closed phase '{phase}' with validated {label} "
            f"'{outcome}' ({gate.code or 'phase_closed'}): {gate.reason}"
        )
    else:
        if superseded is None:
            raise ValueError("an outcome revision must name the grading it supersedes")
        prior = PhaseOutcome(superseded.validated_outcome).value
        text = (
            f"GATE_OUTCOME_REVISED: phase '{phase}' was answered with validated outcome "
            f"'{prior}', and the sealed {label} is '{outcome}' "
            f"({gate.code or 'gate_outcome_revised'}): {gate.reason}"
        )
    if compilation:
        ready = gate.validated_facts.get("build.test_entry_ready")
        coverage = gate.validated_facts.get("build.artifact_coverage_complete")
        text += (
            "\nScope: observed compilation evidence only; compiled output can cover "
            "part of the project while the required command still fails. "
            f"Test entry ready: {str(ready).lower() if isinstance(ready, bool) else 'unknown'}. "
            "Filesystem artifact coverage diagnostic: "
            f"{('complete' if coverage else 'incomplete') if isinstance(coverage, bool) else 'unknown'}. "
            "This phase signal does not establish whole-task completion or CI attainment."
        )
        if origin == "terminal_claim":
            text += f"\nEvidence: {gate.reason}"
    completion = gate.validated_facts.get("task_completion")
    if completion is not None:
        from sag.agent.acceptance_task import render_task_completion_lines

        text += "\n" + "\n".join(render_task_completion_lines(completion))
    elif phase == "build":
        text += (
            "\nRequired task completion: unassessed here; inspect the required command receipts."
        )
    return text


def _unclosed_domains(validated_facts: Mapping[str, Any]) -> tuple[str, ...]:
    """``<root>=<state>`` for every surveyed domain that has not closed.

    Reads the rollup the gate sealed: the build fact first, the test rollup as
    the fallback for a run that only reached the test gate. No surveyed
    domains means an empty tuple, which is the single-domain (cli/tvm) path and
    keeps the claim ladder byte-identical to its pre-Stage-C behavior.
    """
    states = validated_facts.get("build.domain_states")
    if not isinstance(states, Mapping):
        rollup = validated_facts.get("test.stats")
        states = rollup.get("domain_states") if isinstance(rollup, Mapping) else None
    if not isinstance(states, Mapping):
        return ()
    unclosed: list[str] = []
    for root, entry in states.items():
        raw = entry.get("state") if isinstance(entry, Mapping) else entry
        state = str(raw or "").strip().lower()
        if state in _UNCLOSED_DOMAIN_STATES:
            unclosed.append(f"{root}={state}")
    return tuple(unclosed)


def _open_obligations(validated_facts: Mapping[str, Any]) -> tuple[str, ...]:
    """The job ids this phase was graded with still unsettled.

    Read from the sealed fact, never from the container: replay re-runs this
    gate offline, long after the job and its ledger are gone, and a gate that
    probed would grade a different world each time. A shape this reader does
    not understand states nothing — a corrupt key must not invent a blocker.
    """
    raw = validated_facts.get(OPEN_OBLIGATIONS_FACT)
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in raw if str(item or "").strip()))


def _structured_fact_entries(
    validated_facts: Mapping[str, Any], key: str
) -> tuple[Mapping[str, Any], ...]:
    raw = validated_facts.get(key)
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(dict(item) for item in raw if isinstance(item, Mapping))


def _barrier_job_ids(validated_facts: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(item.get("job_id") or "").strip()
            for item in _structured_fact_entries(validated_facts, JOB_BARRIER_FACT)
            if str(item.get("job_id") or "").strip()
        )
    )


def _terminal_unpersisted_job_ids(validated_facts: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(item.get("job_id") or "").strip()
            for item in _structured_fact_entries(validated_facts, TERMINAL_UNPERSISTED_FACT)
            if str(item.get("job_id") or "").strip()
        )
    )


def _job_integrity_failures(validated_facts: Mapping[str, Any]) -> tuple[str, ...]:
    raw = validated_facts.get(JOB_INTEGRITY_FACT)
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in raw if str(item or "").strip()))


def _unsettled_clause(
    open_jobs: tuple[str, ...], *, terminal_unpersisted: tuple[str, ...] = ()
) -> str:
    """`job <id>` / `jobs <id>, <id>` — bounded, and the count is never lost."""
    from .job_obligations import LEDGER_UNREADABLE

    if open_jobs == (LEDGER_UNREADABLE,):
        # §6.8 fence 1: the cap held because the LEDGER could not be read, not
        # because a named job is open — say that, or the model hunts for a job
        # id that does not exist.
        return "the job obligations ledger could not be read"
    if terminal_unpersisted:
        named = terminal_unpersisted[:_MAX_NAMED_JOBS]
        subject = "job" if len(terminal_unpersisted) == 1 else "jobs"
        listed = ", ".join(named)
        if len(terminal_unpersisted) > len(named):
            listed += f" (+{len(terminal_unpersisted) - len(named)} more)"
        if len(terminal_unpersisted) == 1:
            return f"{subject} {listed} is terminal but its receipt was not persisted"
        return f"{subject} {listed} are terminal but their receipts were not persisted"
    named = open_jobs[:_MAX_NAMED_JOBS]
    subject = "job" if len(open_jobs) == 1 else "jobs"
    listed = ", ".join(named)
    if len(open_jobs) > len(named):
        listed += f" (+{len(open_jobs) - len(named)} more)"
    verb = "has" if len(open_jobs) == 1 else "have"
    return f"{subject} {listed} {verb} no terminal receipt"


def _evidence_sealed(validated_facts: Mapping[str, Any]) -> bool:
    """Whether the run had closed its evidence when this phase was graded."""
    return validated_facts.get(EVIDENCE_SEALED_FACT) is True


def settled_validator_state(
    validator_state: ValidatorState | str,
    validated_facts: Mapping[str, Any] | None = None,
) -> ValidatorState:
    """The strongest state this evidence supports once open books are counted.

    GREEN with an obligation still open is at most PARTIAL (§3.3: success
    requires settled books). Every other state is returned unchanged — the cap
    only ever removes strength, and it is a pure function of the state and the
    facts, with no view of any claim.

    This is the ONE computation of that cap (P3). `validate_phase_claim` applies
    it when it grades a claim, `check_phase_done` when it projects the same
    question for a nudge, and a caller that DERIVES its claim from validator
    evidence rather than from a model must derive it from THIS state, or it
    states a claim the same gate is about to contradict. The engine's phase
    floor is exactly such a caller: it is the safety net for a starved attempt,
    it has no second move, and a contradiction there is a ValueError out of
    `PhaseMachine.close_attempt` that aborts the whole run.

    A cap is a hold on a verdict until the evidence arrives, so it lives exactly
    as long as the evidence can arrive. After evidence-close the run settles
    NOTHING (§3.2: the sealed verdict has already recorded the job as
    `job_unsettled`, and evidence-close is immutable), so the obligation it
    still names can never be discharged — and a hold nothing can discharge is
    not a cap, it is a dead end. It cost the report phase its own claim: a
    delivered report was CONTRADICTED on a build job's books, with no move that
    could ever change the answer, and a job that DID terminate before the report
    claim recorded `partial` where the evidence was complete. Removing the cap
    here removes no evidence (P4): the unsettled job is on the verdict as a
    conflict, at a strictly higher fidelity than a phase outcome, and the OTHER
    half of §3.3 — no refinement above the claim while an obligation is open —
    is not scoped by the seal, so a sealed gate still cannot upgrade a claim.
    """
    state = ValidatorState(validator_state)
    facts = dict(validated_facts or {})
    if state is ValidatorState.GREEN and _open_obligations(facts) and not _evidence_sealed(facts):
        return ValidatorState.PARTIAL
    return state


def settled_observation(
    validator_state: ValidatorState | str,
    reason: str = "",
    validated_facts: Mapping[str, Any] | None = None,
) -> tuple[ValidatorState, str]:
    """The capped state AND the sentence that says why — one determination.

    P3 is a rule about pairs as much as about deciders: a state whose reason does
    not mention the cap is the same two computations again, one deciding and one
    decorating. Both the gate and the read-only probe the engine nudges from take
    their state and their sentence from here.
    """
    state = ValidatorState(validator_state)
    facts = dict(validated_facts or {})
    capped = settled_validator_state(state, facts)
    if capped is state:
        return state, reason
    terminal_unpersisted = _terminal_unpersisted_job_ids(facts)
    clause = _unsettled_clause(_open_obligations(facts), terminal_unpersisted=terminal_unpersisted)
    clause += (
        " — success requires durable terminal evidence"
        if terminal_unpersisted
        else " — success requires settled books"
    )
    return capped, " · ".join(part for part in (reason, clause) if part)


def claimable_outcome(
    validator_state: ValidatorState | str,
    validated_facts: Mapping[str, Any] | None = None,
) -> PhaseOutcome:
    """The outcome a machine-derived claim may state on this evidence.

    The floor's claim is not a model's opinion: it is a projection of the same
    evidence the gate is about to grade, so it is the gate's own validated
    outcome by construction.
    """
    return _VALIDATED_OUTCOMES[settled_validator_state(validator_state, validated_facts)]


def settlement_capped_outcome(
    validated_facts: Mapping[str, Any] | None = None,
) -> PhaseOutcome | None:
    """The outcome the §3.3 cap leaves in place of `success`, or None.

    PARTIAL exactly when the physical inspection was GREEN and the cap fired on
    it — the one state where `success` is unavailable while the physical oracle
    saw a complete phase. Every caller that keyed on `success` being the top of
    the ladder needs this and not the capped state: the capped PARTIAL and a
    physically partial build are different facts, and the gate result alone
    cannot tell them apart.

    Absent basis is not a green light (P2): a fact dict with no recorded physical
    state states nothing about it, so this returns None rather than assuming the
    inspection was green. The conservative answer keeps every guard armed.
    """
    facts = dict(validated_facts or {})
    physical = str(facts.get(PHYSICAL_STATE_FACT) or "").strip().lower()
    if physical != ValidatorState.GREEN.value:
        return None
    capped = settled_validator_state(ValidatorState.GREEN, facts)
    if capped is ValidatorState.GREEN:
        return None
    return _VALIDATED_OUTCOMES[capped]


def reason_asserts_deficiency(reason: str) -> bool:
    """Does this sentence GRADE the evidence below, insufficient or missing?

    Spec §2.3's deficiency classes, as :data:`DEFICIENCY_MARKERS` states them —
    predicates, not bare words, so an inventory clause naming what remains and a
    sentence naming a repaired absence both read as the facts they are. Prose is
    checked ONLY to refuse a contradiction, never to decide one: every green
    decision renders its own sentence, so this predicate can fire only on a
    programming error inside one of them.
    """

    lowered = str(reason or "").lower()
    return any(marker in lowered for marker in DEFICIENCY_MARKERS)


def refuse_direction_contradiction(
    state: ValidatorState | str,
    reason: str,
    code: str = "",
) -> None:
    """Refuse a grading whose sentence points away from its own word (§2.3)."""

    if ValidatorState(state) is not ValidatorState.GREEN:
        return
    if reason_asserts_deficiency(reason):
        raise ValueError(f"a green decision cannot state a deficiency: {code!r} / {reason!r}")


@dataclass(frozen=True)
class _GradedDecision:
    """One branch, three outputs: the state, the code AND the sentence.

    ignite (spec §2) sealed `validator_state: "green"` beside *"Tests below the
    80% pass threshold: 29/37 (78.4%)"* because the upgrade branch chose a state
    and a code while the reason kept whatever an earlier branch had assembled.
    Producing all three here is the load-bearing guarantee; the refusals are the
    construction-time backstop. The green half now lives in
    :class:`GateResult` — a property of the RESULT, so no producer is outside it
    — and this class keeps the half that is about the render: the affirming
    sentence belongs to the branch that earned it.
    """

    state: ValidatorState
    code: str
    reason: str

    def __post_init__(self) -> None:
        refuse_direction_contradiction(self.state, self.reason, self.code)
        if self.state is not ValidatorState.GREEN and self.reason.startswith(
            EXECUTION_SENTENCE_PREFIX
        ):
            raise ValueError(
                "only a green decision states the execution sentence: "
                f"{self.code!r} / {self.reason!r}"
            )


def _test_execution_decision(rollup: Mapping[str, Any]) -> _GradedDecision:
    """The one green test decision, rendered from the counts that earned it."""

    from .skipped_test_goals import gate_reason_clause

    unique = rollup.get("unique") if isinstance(rollup.get("unique"), Mapping) else {}
    reason = execution_sentence(
        executed=int(unique.get("executed") or 0),
        discovered=rollup.get("discovered"),
        passed=int(unique.get("passed") or 0),
        failed=int(unique.get("failed") or 0),
        errors=int(unique.get("errors") or 0),
        skipped=int(unique.get("skipped") or 0),
    )
    # The counts stay as they are; beside them, how many modules that declare
    # tests the run's own test commands switched off, or that this is not
    # known (`skipped_test_goals`). Nothing is added when there is nothing to say.
    clause = gate_reason_clause(rollup.get("switched_off"))
    return _GradedDecision(
        state=ValidatorState.GREEN,
        code="test_execution_observed",
        reason=f"{reason} · {clause}" if clause else reason,
    )


@dataclass(frozen=True)
class _ValidatorObservation:
    state: ValidatorState
    reason: str = ""
    evidence_refs: tuple[str, ...] = ()
    suggestions: tuple[str, ...] = ()
    code: str = ""
    validated_facts: Mapping[str, Any] = field(default_factory=dict)
    control_disposition: GateControlDisposition = GateControlDisposition.TERMINAL_CLAIMABLE
    blocker_owner: BlockerOwner = BlockerOwner.NONE

    def __post_init__(self) -> None:
        # The same §2.3 refusal the gate result makes, made where the physical
        # probes are wrapped: a contradiction assembled from validator prose
        # degrades to `validator_unavailable` (fail closed, harness-visible)
        # instead of escaping the gate call as an unhandled error.
        refuse_direction_contradiction(self.state, self.reason, self.code)


def disclosed_live_job_ids(state: Any) -> tuple[str, ...]:
    """The jobs this run has already disclosed as live at the report reserve.

    A disclosure ends the controller's wait for that job: the barrier stops
    polling it and the gate stops calling it a barrier, so a report phase
    entered at the reserve can be graded at all. It does NOT discharge the
    obligation — the job stays an open obligation and keeps the §3.3 cap, which
    is the whole difference between "the run stopped waiting" and "the job
    finished".
    """
    conflicts = getattr(state, "conflicts", ()) or ()
    disclosed: list[str] = []
    for conflict in conflicts:
        text = str(conflict)
        if not text.startswith(LIVE_AT_CLOSE_CONFLICT_PREFIX):
            continue
        job_id = text[len(LIVE_AT_CLOSE_CONFLICT_PREFIX) :].strip()
        if job_id:
            disclosed.append(job_id)
    return tuple(dict.fromkeys(disclosed))


@dataclass(frozen=True)
class _JobLedgerObservation:
    """The control-relevant result of reconciling the obligation ledger."""

    running_job_ids: tuple[str, ...] = ()
    settlement_pending_job_ids: tuple[str, ...] = ()
    terminal_unpersisted: tuple[Mapping[str, Any], ...] = ()
    integrity_failures: tuple[str, ...] = ()
    #: Open obligations the controller already disclosed at the report reserve.
    #: They are open (they cap the claim) and they are not a wait (they do not
    #: hold the barrier); no other lifecycle state is both.
    disclosed_job_ids: tuple[str, ...] = ()

    @property
    def barrier_entries(self) -> tuple[Mapping[str, str], ...]:
        entries = [{"job_id": job_id, "state": "running"} for job_id in self.running_job_ids]
        entries.extend(
            {"job_id": job_id, "state": "settlement_pending"}
            for job_id in self.settlement_pending_job_ids
        )
        return tuple(entries)

    @property
    def terminal_unpersisted_job_ids(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                str(item.get("job_id") or "").strip()
                for item in self.terminal_unpersisted
                if str(item.get("job_id") or "").strip()
            )
        )

    @property
    def open_job_ids(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                (
                    *self.running_job_ids,
                    *self.settlement_pending_job_ids,
                    *self.terminal_unpersisted_job_ids,
                    *self.disclosed_job_ids,
                )
            )
        )

    def validated_facts(self) -> dict[str, Any]:
        facts: dict[str, Any] = {}
        if self.open_job_ids:
            facts[OPEN_OBLIGATIONS_FACT] = list(self.open_job_ids)
        if self.barrier_entries:
            facts[JOB_BARRIER_FACT] = [dict(item) for item in self.barrier_entries]
        if self.terminal_unpersisted:
            facts[TERMINAL_UNPERSISTED_FACT] = [dict(item) for item in self.terminal_unpersisted]
        if self.integrity_failures:
            facts[JOB_INTEGRITY_FACT] = list(self.integrity_failures)
        return facts


#: The code of the controller's one refusal of a test close whose command
#: switched off a module's tests (``sag.tools.phase_tool``). It refuses a claim
#: the gate accepted, whatever outcome was claimed, so a regrade of its record
#: refuses it again.
SCOPE_REFUSAL_CODE = "TEST_SCOPE_SWITCHED_OFF"


def validate_phase_claim(
    claim: PhaseClaim | PhaseOutcome | str,
    validator_state: ValidatorState | str,
    *,
    reason: str = "",
    evidence_refs: Iterable[str] = (),
    suggestions: Iterable[str] = (),
    code: str = "",
    validated_facts: Mapping[str, Any] | None = None,
    control_disposition: GateControlDisposition | str = (GateControlDisposition.TERMINAL_CLAIMABLE),
    blocker_owner: BlockerOwner | str | None = None,
) -> GateResult:
    """Compare a claim with validator evidence without routing or mutation."""
    state = ValidatorState(validator_state)
    if isinstance(claim, PhaseClaim):
        phase_claim = claim
    else:
        phase_claim = PhaseClaim(phase="", claimed_outcome=PhaseOutcome(claim))
    claimed = PhaseOutcome(phase_claim.claimed_outcome)
    validated = _VALIDATED_OUTCOMES[state]
    facts = dict(validated_facts or {})
    control = GateControlDisposition(control_disposition)
    owner = BlockerOwner(blocker_owner) if blocker_owner is not None else BlockerOwner.NONE

    # These states belong to the controller, not the project oracle.  Do not
    # run the ordinary claim matrix and accidentally turn an unreadable marker
    # or a still-running job into a project-level failed/partial outcome.  The
    # ClaimDisposition remains the legacy-compatible rejection shape while the
    # orthogonal control disposition states the actual owner and next action.
    if code == SCOPE_REFUSAL_CODE:
        return GateResult(
            accepted=False,
            validated_outcome=PhaseOutcome.UNKNOWN,
            claim_disposition=ClaimDisposition.CONTRADICTED,
            validator_state=ValidatorState.UNAVAILABLE,
            control_disposition=control,
            blocker_owner=owner,
            reason=reason,
            evidence_refs=tuple(evidence_refs),
            suggestions=(),
            code=code,
            validated_facts=facts,
            claim=phase_claim,
        )
    integrity_failures = _job_integrity_failures(facts)
    barrier_jobs = _barrier_job_ids(facts)
    if integrity_failures:
        control = GateControlDisposition.HARNESS_RECOVERY_REQUIRED
        owner = BlockerOwner.HARNESS
        details = ", ".join(integrity_failures[:_MAX_NAMED_JOBS])
        if len(integrity_failures) > _MAX_NAMED_JOBS:
            details += f" (+{len(integrity_failures) - _MAX_NAMED_JOBS} more)"
        integrity_reason = (
            "job evidence reconciliation requires harness recovery before the "
            f"project claim can be graded: {details}"
        )
        return GateResult(
            accepted=False,
            validated_outcome=PhaseOutcome.UNKNOWN,
            claim_disposition=ClaimDisposition.CONTRADICTED,
            validator_state=ValidatorState.UNAVAILABLE,
            control_disposition=control,
            blocker_owner=owner,
            reason=" · ".join(part for part in (reason, integrity_reason) if part),
            evidence_refs=tuple(evidence_refs),
            suggestions=(
                "The harness must restore readable lifecycle evidence and reconcile the job; "
                "do not infer a project failure or rerun the project action from this state.",
            ),
            code="job_evidence_integrity",
            validated_facts=facts,
            claim=phase_claim,
        )
    if barrier_jobs:
        control = GateControlDisposition.WAIT_REQUIRED
        owner = BlockerOwner.HARNESS
        barrier_reason = (
            "controller job barrier remains active for "
            f"{', '.join(barrier_jobs[:_MAX_NAMED_JOBS])}; no project claim was graded"
        )
        return GateResult(
            accepted=False,
            validated_outcome=PhaseOutcome.UNKNOWN,
            claim_disposition=ClaimDisposition.CONTRADICTED,
            validator_state=ValidatorState.UNAVAILABLE,
            control_disposition=control,
            blocker_owner=owner,
            reason=" · ".join(part for part in (reason, barrier_reason) if part),
            evidence_refs=tuple(evidence_refs),
            suggestions=(
                "The controller must keep polling and settle every running or pending job; "
                "the model must not dispatch unrelated work.",
            ),
            code="job_controller_barrier",
            validated_facts=facts,
            claim=phase_claim,
        )

    terminal_unpersisted = _terminal_unpersisted_job_ids(facts)
    if terminal_unpersisted:
        control = GateControlDisposition.HARNESS_RECOVERY_REQUIRED
        owner = BlockerOwner.HARNESS

    # A controller failure is not a pessimistic project claim.  In particular,
    # ``done+failed`` must not close an analyze phase merely because the survey
    # manifest could not be read.  The sole closable harness-owned state is a
    # durable terminal-unpersisted job whose underlying physical observation
    # was itself gradable; the missing receipt caps that observation but does
    # not erase it.  Replay receives the post-cap state, so accept either the
    # recorded physical state or its deterministic settled projection here.
    physical_raw = str(facts.get(PHYSICAL_STATE_FACT) or "").strip().lower()
    physical_state = None
    try:
        physical_state = ValidatorState(physical_raw)
    except ValueError:
        pass
    terminal_unpersisted_is_gradable = bool(
        terminal_unpersisted
        and physical_state
        in {
            ValidatorState.GREEN,
            ValidatorState.PARTIAL,
            ValidatorState.RED,
        }
        and state
        in {
            physical_state,
            settled_validator_state(physical_state, facts),
        }
    )
    if (
        control is GateControlDisposition.HARNESS_RECOVERY_REQUIRED
        and not terminal_unpersisted_is_gradable
    ):
        return GateResult(
            accepted=False,
            validated_outcome=PhaseOutcome.UNKNOWN,
            claim_disposition=ClaimDisposition.CONTRADICTED,
            validator_state=ValidatorState.UNAVAILABLE,
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
            reason=reason or "harness evidence recovery is required before this claim can close",
            evidence_refs=tuple(evidence_refs),
            suggestions=(),
            code=code or "harness_recovery_required",
            validated_facts=facts,
            claim=phase_claim,
        )

    # Domain truth table (Plan 5 Stage C, P0-F). Ground-truth review 2026-07-26
    # (§"Partial claims are upgraded"): a global artifact-presence check turned
    # Bigtop's truthful 2/4 partial into validated success, and the per-domain
    # facts were gone before sealing. While ANY surveyed domain is
    # failed/blocked/untried the validated outcome may confirm or downgrade the
    # claim, never refine it upward — a classified blocker is not a green
    # waiver. The cap stops AT the claim: it never manufactures a contradiction
    # the physical oracle did not observe.
    #
    # Plan 8 §3.3 broadens the TRIGGER and leaves the direction alone. The p7d
    # polaris build was graded while its compile job was still running: the
    # model honestly claimed `partial`, the gate said `Built 100% of expected
    # classes … Module coverage: 1/26 built` and upgraded the claim to success.
    # The cap did not fire because polaris's survey reads no Kotlin settings,
    # so its domain list was empty — and an empty domain graph is not evidence
    # that nothing is unfinished. An unsettled obligation is.
    blocking_domains = _unclosed_domains(facts)
    open_jobs = _open_obligations(facts)
    if (
        (blocking_domains or open_jobs)
        and claimed in _OUTCOME_RANK
        and validated in _OUTCOME_RANK
        and _OUTCOME_RANK[claimed] < _OUTCOME_RANK[validated]
    ):
        state = _CLAIM_VALIDATOR_STATE[claimed]
        validated = _VALIDATED_OUTCOMES[state]
        reason = " · ".join(
            part
            for part in (
                reason,
                (
                    "no refinement above the claim while surveyed build domains are "
                    f"unclosed: {', '.join(blocking_domains)}"
                    if blocking_domains
                    else ""
                ),
                (
                    f"{_unsettled_clause(open_jobs, terminal_unpersisted=terminal_unpersisted)} "
                    "— the claim is confirmable at most"
                    if open_jobs
                    else ""
                ),
            )
            if part
        )

    # And success requires settled books: while a job is still out, the run
    # does not yet know what its own dispatch did, so green is not available
    # to it. A downgrade, never an upgrade — a MODEL's success claim capped this
    # way is contradicted by the ordinary truth table below and must be re-made
    # honestly, while a machine-derived claim states the capped outcome from the
    # start (`claimable_outcome`) and is confirmed. The state and its sentence
    # come from `settled_observation`, the one computation of the cap, so the
    # engine's read-only probe cannot answer this question differently.
    capped, reason = settled_observation(state, reason, facts)
    if capped is not state:
        state = capped
        validated = _VALIDATED_OUTCOMES[state]
        # The judge reports the evidence bound without selecting the model's
        # next terminal call. Controller-owned persistence failures expose no
        # project-level recovery action.
        if terminal_unpersisted:
            # This is a harness-owned evidence persistence failure.  Giving
            # the model an exact phase invocation is both a prescription leak
            # and a false recovery action: no model call can restore the
            # missing receipt.  Keep only the typed owner/outcome in the gate
            # result and expose no action suggestion.
            suggestions = ()
        else:
            next_step = (
                f"validated outcome is capped at '{validated.value}' while "
                f"{_unsettled_clause(open_jobs)}; terminal evidence remains unsettled"
            )
            suggestions = (*tuple(suggestions), next_step)

    if claimed is PhaseOutcome.UNKNOWN:
        disposition = (
            ClaimDisposition.CONFIRMED
            if validated is PhaseOutcome.UNKNOWN
            else ClaimDisposition.REFINED
        )
        accepted = True
    elif validated is PhaseOutcome.UNKNOWN:
        if claimed is PhaseOutcome.SUCCESS:
            disposition = ClaimDisposition.CONTRADICTED
            accepted = False
        else:
            disposition = ClaimDisposition.UNVERIFIABLE
            accepted = True
    elif claimed is validated:
        disposition = ClaimDisposition.CONFIRMED
        accepted = True
    elif _OUTCOME_RANK[claimed] < _OUTCOME_RANK[validated]:
        disposition = ClaimDisposition.PESSIMISTIC
        accepted = True
    else:
        disposition = ClaimDisposition.CONTRADICTED
        accepted = False

    if control is GateControlDisposition.TERMINAL_CLAIMABLE:
        if state is ValidatorState.GREEN:
            owner = BlockerOwner.NONE
        elif state in {ValidatorState.RED, ValidatorState.PARTIAL}:
            owner = BlockerOwner.PROJECT
        else:
            owner = BlockerOwner.UNKNOWN
        # A host-pinned task may simply have later commands left to run.
        # Reject an unsupported success claim, but keep ordinary execution
        # available; requiring a repair hypothesis here obstructs that work.
        # Use the same typed facts for live grading and replay.
        unfinished_task = False
        if (
            phase_claim.phase == "test"
            and state is ValidatorState.PARTIAL
            and code in {"required_task_incomplete", "required_task_unavailable"}
        ):
            from .acceptance_task import TaskCompletionSnapshot

            try:
                task = TaskCompletionSnapshot.model_validate(facts.get("task_completion"))
                unfinished_task = (
                    task.status != "complete" and code == f"required_task_{task.status}"
                )
            except (TypeError, ValueError):
                pass
        if not accepted and not unfinished_task:
            control = GateControlDisposition.REPAIR_REQUIRED

    return GateResult(
        accepted=accepted,
        validated_outcome=validated,
        claim_disposition=disposition,
        validator_state=state,
        control_disposition=control,
        blocker_owner=owner,
        reason=reason,
        evidence_refs=tuple(evidence_refs),
        suggestions=tuple(suggestions),
        code="evidence_unpersisted" if terminal_unpersisted else code,
        validated_facts=facts,
        claim=phase_claim,
    )


def check_phase_claim(
    phase: str,
    claim: PhaseClaim,
    validator,
    orchestrator,
    project_name: Optional[str],
    *,
    sealed: bool = False,
    disclosed_job_ids: Iterable[str] = (),
    expected_analysis_attempt_id: str | None = None,
    report_delivery: Mapping | None = None,
) -> GateResult:
    """Inspect physical evidence and validate one terminal phase claim.

    `sealed` is the run's evidence seal: a sealed run accepts no further
    evidence, so the gate grades the ledger it finds without settling it (see
    :func:`_settle_before_grading`).

    `disclosed_job_ids` are the jobs the controller already disclosed as live
    at the report reserve: still open (so still capping this claim), no longer
    a wait (so no longer ungradable).
    """
    if claim.phase != phase:
        raise ValueError(f"claim for {claim.phase!r} cannot validate phase {phase!r}")
    observation = _inspect_phase(
        phase,
        validator,
        orchestrator,
        project_name,
        sealed=sealed,
        disclosed_job_ids=disclosed_job_ids,
        expected_analysis_attempt_id=expected_analysis_attempt_id,
        report_delivery=report_delivery,
    )
    return validate_phase_claim(
        claim,
        observation.state,
        reason=observation.reason,
        evidence_refs=observation.evidence_refs,
        suggestions=observation.suggestions,
        code=observation.code,
        validated_facts=observation.validated_facts,
        control_disposition=observation.control_disposition,
        blocker_owner=observation.blocker_owner,
    )


def check_phase_done(
    phase: str,
    validator,
    orchestrator,
    project_name: Optional[str],
    *,
    sealed: bool = False,
    disclosed_job_ids: Iterable[str] = (),
    expected_analysis_attempt_id: str | None = None,
    report_delivery: Mapping | None = None,
) -> dict[str, Any]:
    """Read-only compatibility projection for engine nudges during WS3.

    Live model claims use :func:`check_phase_claim`; this adapter carries no
    claim and therefore cannot close or advance a phase. It does reach the
    settler at the gate, so it carries the run's evidence seal too.

    `ok` answers "would the completion gate pass", which is the SAME question
    `validate_phase_claim` answers — so it is capped by the same computation
    (§3.3 via `settled_observation`). It was not, and the two answers diverged in
    exactly one state: green physical evidence with a job still out. The
    mid-phase nudge then announced "the completion gate passes on physical
    evidence" and the gate contradicted the success claim it had just invited,
    leaving the model between two harness computations of one question (P3). The
    engine's starved-phase floor reads this same dict, and it closes
    unconditionally, so its probe must carry the cap and the sentence too.
    """
    observation = _inspect_phase(
        phase,
        validator,
        orchestrator,
        project_name,
        sealed=sealed,
        disclosed_job_ids=disclosed_job_ids,
        expected_analysis_attempt_id=expected_analysis_attempt_id,
        report_delivery=report_delivery,
    )
    state, reason = settled_observation(
        observation.state, observation.reason, observation.validated_facts
    )
    return {
        "ok": state is ValidatorState.GREEN,
        "reason": reason,
        "suggestions": list(observation.suggestions),
        "validator_state": state.value,
        "control_disposition": observation.control_disposition.value,
        "blocker_owner": observation.blocker_owner.value,
        "evidence_refs": list(observation.evidence_refs),
        "code": observation.code,
        "validated_facts": dict(observation.validated_facts),
    }


def _terminal_unpersisted_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Stable gate fact for an already-terminal obligation with no receipt."""
    from .job_obligations import OBLIGATION_DIR

    job_id = str(record.get("job_id") or "").strip()
    payload: dict[str, Any] = {
        "job_id": job_id,
        "exit_code": record.get("terminal_exit_code"),
        "attempted_receipt_id": str(record.get("attempted_receipt_id") or ""),
        "persistence_code": str(record.get("receipt_persistence_code") or ""),
        "attempt_count": record.get("settlement_attempts"),
        "obligation_ref": f"{OBLIGATION_DIR}/{job_id}.json",
        "log_ref": str(record.get("log_path") or ""),
    }
    contract_id = str(record.get("contract_id") or "").strip()
    if contract_id:
        payload["contract_id"] = contract_id
    return payload


def _classify_sealed_obligations(
    records: Iterable[Mapping[str, Any]],
    *,
    execute,
) -> _JobLedgerObservation:
    """Classify without writing: evidence-close never resumes settlement."""
    from .job_obligations import (
        PROCESS_TERMINAL,
        SETTLEMENT_SETTLED,
        is_terminal_unpersisted,
        process_is_live,
        settled_receipt_integrity_failure,
        settlement_attempts_integrity_failure,
        settlement_is_pending,
    )

    running: list[str] = []
    pending: list[str] = []
    unpersisted: list[Mapping[str, Any]] = []
    integrity: list[str] = []
    for record in records:
        job_id = str(record.get("job_id") or "").strip()
        if not job_id:
            integrity.append("obligation_missing_job_id")
            continue
        attempt_failure = settlement_attempts_integrity_failure(record)
        if attempt_failure:
            integrity.append(attempt_failure)
            continue
        if is_terminal_unpersisted(record):
            unpersisted.append(_terminal_unpersisted_record(record))
        elif settlement_is_pending(record):
            pending.append(job_id)
        elif process_is_live(record):
            # Schema-v1 records have no process state.  An unsettled one stays
            # conservatively live until a marker is reconciled in an unsealed
            # run; a sealed gate may observe but never mutate it.
            running.append(job_id)
        elif str(record.get("settled_receipt_id") or "").strip():
            failure = settled_receipt_integrity_failure(
                execute,
                record,
                receipt_ledger_readable=callable(execute),
            )
            if failure:
                integrity.append(failure)
        elif (
            str(record.get("process_state") or "").strip() == PROCESS_TERMINAL
            and str(record.get("settlement_state") or "").strip() == SETTLEMENT_SETTLED
        ):
            failure = settled_receipt_integrity_failure(
                execute,
                record,
                receipt_ledger_readable=callable(execute),
            )
            if failure:
                integrity.append(failure)
        else:
            integrity.append(f"{job_id}:illegal_lifecycle_state")
    return _JobLedgerObservation(
        running_job_ids=tuple(sorted(set(running))),
        settlement_pending_job_ids=tuple(sorted(set(pending))),
        terminal_unpersisted=tuple(
            sorted(unpersisted, key=lambda item: str(item.get("job_id") or ""))
        ),
        integrity_failures=tuple(dict.fromkeys(integrity)),
    )


def _settle_before_grading(
    orchestrator,
    *,
    sealed: bool = False,
    disclosed_job_ids: Iterable[str] = (),
) -> _JobLedgerObservation:
    """Settle the job ledger, then classify its control state. Never raises.

    Plan 8 §3.2 trigger 2. The polaris build gate (p7d,
    `session_20260729_111737_22356`) graded a compile job that was still
    running and upgraded an honest `partial` to success on the snapshot it
    saw. A gate may only ever grade settled books, so settlement runs BEFORE
    the physical inspection — the receipts it writes are the evidence the
    inspection is about to read.

    A SEALED run settles nothing. It classifies the durable lifecycle as-is;
    any stale live/pending record remains a controller barrier and any durable
    terminal-unpersisted record remains an evidence-integrity cap.

    A job already DISCLOSED live at the report reserve is settled no further
    either: `job_live_at_close` is the last lifecycle word the run may speak
    about it, so it is classified as an open obligation and nothing else.

    A run that never detached anything costs one glob `cat` that matches no
    file, and states no fact.
    """
    if orchestrator is None:
        return _JobLedgerObservation()
    from .job_obligations import (
        is_terminal_unpersisted,
        read_obligations,
        reconcile_job_obligations,
    )

    disclosed = tuple(
        dict.fromkeys(str(job_id).strip() for job_id in disclosed_job_ids if str(job_id).strip())
    )
    try:
        records = read_obligations(orchestrator)
        if records is None:
            # Missing evidence is not evidence of an empty ledger. Keep the
            # failure typed and controller-owned instead of grading a project.
            return _JobLedgerObservation(integrity_failures=("ledger_unreadable",))
        if not records:
            return _JobLedgerObservation()
        released = tuple(
            job_id
            for job_id in disclosed
            if any(str(record.get("job_id") or "").strip() == job_id for record in records)
        )
        if released:
            records = [
                record
                for record in records
                if str(record.get("job_id") or "").strip() not in set(released)
            ]
            if not records:
                return _JobLedgerObservation(disclosed_job_ids=released)
        if sealed:
            execute = getattr(orchestrator, "execute_command", None)
            if not callable(execute) and callable(orchestrator):
                execute = orchestrator
            return replace(
                _classify_sealed_obligations(records, execute=execute),
                disclosed_job_ids=released,
            )

        existing_unpersisted = {
            str(record.get("job_id") or "").strip(): _terminal_unpersisted_record(record)
            for record in records
            if is_terminal_unpersisted(record)
        }
        reconciliation = reconcile_job_obligations(orchestrator, obligations=records)
        for terminal in reconciliation.terminal_unpersisted:
            existing_unpersisted[terminal.job_id] = terminal.event_payload()
        return _JobLedgerObservation(
            running_job_ids=tuple(reconciliation.running_job_ids),
            settlement_pending_job_ids=tuple(reconciliation.settlement_pending_job_ids),
            terminal_unpersisted=tuple(
                existing_unpersisted[job_id] for job_id in sorted(existing_unpersisted)
            ),
            integrity_failures=tuple(reconciliation.integrity_failures),
            disclosed_job_ids=released,
        )
    except Exception as exc:  # the ledger never becomes a project failure
        logger.warning(f"job obligations were not settled before grading: {exc}")
        return _JobLedgerObservation(
            integrity_failures=(f"ledger_reconciliation_{type(exc).__name__}",)
        )


def _inspect_phase(
    phase,
    validator,
    orchestrator,
    project_name,
    *,
    sealed: bool = False,
    disclosed_job_ids: Iterable[str] = (),
    expected_analysis_attempt_id: str | None = None,
    report_delivery: Mapping | None = None,
) -> _ValidatorObservation:
    jobs = _settle_before_grading(
        orchestrator,
        sealed=sealed,
        disclosed_job_ids=disclosed_job_ids,
    )
    lifecycle_facts = jobs.validated_facts()
    if jobs.integrity_failures:
        return _ValidatorObservation(
            ValidatorState.UNAVAILABLE,
            reason="job evidence lifecycle requires harness recovery; project evidence was not inspected",
            code="job_evidence_integrity",
            validated_facts=lifecycle_facts,
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )
    if jobs.barrier_entries:
        return _ValidatorObservation(
            ValidatorState.UNAVAILABLE,
            reason="controller job barrier is active; project evidence was not inspected",
            code="job_controller_barrier",
            validated_facts=lifecycle_facts,
            control_disposition=GateControlDisposition.WAIT_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )

    if phase == "report":
        observation = _inspect_report(orchestrator, report_delivery)
    elif phase == "analyze":
        observation = _inspect_phase_evidence(
            phase,
            validator,
            orchestrator,
            project_name,
            expected_analysis_attempt_id=expected_analysis_attempt_id,
        )
    else:
        observation = _inspect_phase_evidence(
            phase,
            validator,
            orchestrator,
            project_name,
        )
    if not jobs.terminal_unpersisted:
        if not jobs.disclosed_job_ids:
            return observation
        # A disclosed job stopped being a wait; it did not stop being an open
        # obligation. Carrying its fact here is what keeps the §3.3 cap on a
        # phase the run graded WITHOUT the receipt it is still owed — the
        # difference between "the controller stopped waiting" and "the job
        # finished", stated where the cap can read it.
        return replace(
            observation,
            validated_facts={
                **dict(observation.validated_facts),
                **lifecycle_facts,
                PHYSICAL_STATE_FACT: ValidatorState(observation.state).value,
                EVIDENCE_SEALED_FACT: bool(sealed),
            },
        )

    # A missing receipt may cap a physical observation only when that
    # observation exists.  Never let the lifecycle wrapper rename an analysis
    # survey failure (or any other ungradable harness observation) to the
    # closable ``evidence_unpersisted`` state.
    gradable = ValidatorState(observation.state) in {
        ValidatorState.GREEN,
        ValidatorState.PARTIAL,
        ValidatorState.RED,
    } and observation.control_disposition not in {
        GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
        GateControlDisposition.WAIT_REQUIRED,
    }
    if not gradable:
        return replace(
            observation,
            validated_facts={
                **dict(observation.validated_facts),
                **lifecycle_facts,
                EVIDENCE_SEALED_FACT: bool(sealed),
            },
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )

    # Terminal-unpersisted is no longer a wait: the process result is known and
    # the model may close honestly as partial/failed/unknown.  It is still an
    # evidence-integrity cap, so success is unavailable and replay receives the
    # physical basis plus the exact persistence disposition.
    return replace(
        observation,
        code="evidence_unpersisted",
        validated_facts={
            **dict(observation.validated_facts),
            **lifecycle_facts,
            PHYSICAL_STATE_FACT: ValidatorState(observation.state).value,
            EVIDENCE_SEALED_FACT: bool(sealed),
        },
        control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
        blocker_owner=BlockerOwner.HARNESS,
    )


def _inspect_phase_evidence(
    phase,
    validator,
    orchestrator,
    project_name,
    *,
    expected_analysis_attempt_id: str | None = None,
) -> _ValidatorObservation:
    try:
        if phase == "provision":
            return _inspect_provision(orchestrator, project_name, validator=validator)
        if phase == "analyze":
            return _inspect_analyze(
                validator,
                project_name,
                orchestrator,
                expected_attempt_id=expected_analysis_attempt_id,
            )
        if phase == "build":
            return _inspect_build(validator, project_name, orchestrator=orchestrator)
        if phase == "test":
            return _inspect_test(validator, project_name, orchestrator=orchestrator)
        if phase == "report":
            return _inspect_report(orchestrator)
        return _ValidatorObservation(
            ValidatorState.UNAVAILABLE,
            reason=f"unknown phase: {phase}",
            code="unknown_phase",
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )
    except Exception as exc:
        logger.warning(f"Phase gate '{phase}' evidence unavailable (probe error): {exc}")
        return _ValidatorObservation(
            ValidatorState.UNAVAILABLE,
            reason=f"validator probe unavailable: {exc}",
            code="validator_unavailable",
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )


def _inspect_provision(orchestrator, project_name, validator=None) -> _ValidatorObservation:
    if orchestrator is None:
        raise RuntimeError("no orchestrator available")
    workdir = f"/workspace/{project_name}" if project_name else "/workspace"
    probe = orchestrator.execute_command(
        f"test -d {shlex.quote(workdir)} && echo exists || echo missing",
        workdir=None,
        timeout=30,
    )
    if "exists" not in (probe.get("output") or ""):
        return _ValidatorObservation(
            ValidatorState.RED,
            reason=f"workspace {workdir} does not exist — repository not cloned",
            evidence_refs=(workdir,),
            validated_facts={"provision.workspace_ready": False},
            suggestions=(
                "The expected workspace is absent; no repository evidence can be graded.",
            ),
            code="workspace_missing",
        )
    missing_commit = _unrecorded_checkout_commit(validator, orchestrator, workdir)
    if missing_commit is not None:
        return missing_commit
    return _ValidatorObservation(
        ValidatorState.GREEN,
        reason=f"workspace {workdir} exists",
        evidence_refs=(workdir,),
        code="workspace_present",
        validated_facts={"provision.workspace_ready": True},
    )


def _unrecorded_checkout_commit(validator, orchestrator, workdir) -> _ValidatorObservation | None:
    """The refusal while this run's record names no commit for its checkout.

    Only a gate whose validator is bound to a run id checks this, and only the
    exact ``target_sha_missing`` status: a record that is unreadable or
    belongs to another run stays the harness's problem, handled as before.
    The model can answer this one: a clone answer for the checkout, at the
    run's ref, records the commit. That is stated in the reason, the text the
    model reads, as a fact of how the record is made. The workspace is not
    reported ready, so a provision closed in this state ends the run on its
    evidence instead of building a checkout no result can be tied to.
    """

    run_id = str(getattr(validator, "receipt_run_id", "") or "").strip()
    if not run_id:
        return None
    from sag.agent.attempt_policy import resolve_current_build_receipt_scope

    scope = resolve_current_build_receipt_scope(
        orchestrator,
        run_id=run_id,
        workspace_root=str(getattr(validator, "project_path", "") or "/workspace").strip(),
        project_root=workdir,
    )
    if scope.status != "target_sha_missing":
        return None
    call = checkout_commit_call(orchestrator)
    return _ValidatorObservation(
        ValidatorState.RED,
        reason=(
            f"workspace {workdir} exists, but this run's record names no commit for it, "
            "so no build or test result can be tied to this checkout; the record takes "
            f"its commit from the answer to {call} while {workdir} is at that commit"
        ),
        evidence_refs=(workdir,),
        validated_facts={"provision.workspace_ready": False},
        suggestions=(f"{call} records the checkout's commit in this run's record.",),
        code="target_sha_missing",
    )


def checkout_commit_call(orchestrator) -> str:
    """The clone call, with this run's repository and ref, whose answer pins the commit."""

    repository = getattr(orchestrator, "acceptance_task_repository", None) or "<repository URL>"
    ref = getattr(orchestrator, "checkout_ref", None)
    if not ref:
        ref = getattr(getattr(orchestrator, "acceptance_task", None), "sha", None)
    call = f"project(action='clone', repo_url='{repository}'"
    return call + (f", ref='{ref}')" if ref else ")")


def _state_from_evidence_status(value: Any) -> ValidatorState:
    normalized = str(value or "").strip().lower()
    if normalized in {"success", "green", "verified"}:
        return ValidatorState.GREEN
    if normalized in {"partial", "warning"}:
        return ValidatorState.PARTIAL
    if normalized in {"blocked", "failed", "red", "conflict"}:
        return ValidatorState.RED
    return ValidatorState.UNAVAILABLE


def _status_refs(status: dict[str, Any]) -> tuple[str, ...]:
    explicit = status.get("evidence_refs") or status.get("report_files") or ()
    if isinstance(explicit, str):
        explicit = (explicit,)
    evidence = status.get("evidence") or {}
    samples = (evidence.get("artifact_samples") or ()) if isinstance(evidence, dict) else ()
    return tuple(dict.fromkeys(str(ref) for ref in (*explicit, *samples) if ref))


def _first_nonnegative_int(*values: Any) -> int | None:
    for value in values:
        if value is None:
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed >= 0:
            return parsed
    return None


def _validated_test_rollup(status: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project a physical-validator result onto the sealed snapshot basis.

    The gate is the last read-only physical scan before evidence-close.  Its
    identity-aware raw/unique rollup is therefore authoritative over an actor
    summary or a backend result that could not parse Maven's console totals.
    """
    supplied = status.get("test_stats")
    test_stats = supplied if isinstance(supplied, Mapping) else {}
    unique_errors = _first_nonnegative_int(
        status.get("unique_error_tests"),
        status.get("error_tests"),
        0,
    )
    unique_failed = _first_nonnegative_int(
        status.get("unique_failed_tests"),
        status.get("failed_tests"),
    )
    if unique_failed is None:
        combined = _first_nonnegative_int(test_stats.get("failed"), 0) or 0
        unique_failed = max(combined - (unique_errors or 0), 0)
    unique = {
        "executed": _first_nonnegative_int(
            status.get("unique_tests"),
            test_stats.get("executed"),
            status.get("total_tests"),
            0,
        )
        or 0,
        "passed": _first_nonnegative_int(
            status.get("unique_passed_tests"),
            test_stats.get("passed"),
            status.get("passed_tests"),
            0,
        )
        or 0,
        "failed": unique_failed,
        "errors": unique_errors or 0,
        "skipped": _first_nonnegative_int(
            status.get("unique_skipped_tests"),
            test_stats.get("skipped"),
            status.get("skipped_tests"),
            0,
        )
        or 0,
    }
    if not status.get("has_test_reports") and unique["executed"] == 0:
        return None

    raw = {
        "executed": _first_nonnegative_int(status.get("raw_total_tests"), unique["executed"]) or 0,
        "passed": _first_nonnegative_int(status.get("raw_passed_tests"), unique["passed"]) or 0,
        "failed": _first_nonnegative_int(status.get("raw_failed_tests"), unique["failed"]) or 0,
        "errors": _first_nonnegative_int(status.get("raw_error_tests"), unique["errors"]) or 0,
        "skipped": _first_nonnegative_int(status.get("raw_skipped_tests"), unique["skipped"]) or 0,
    }
    conflicts = list(status.get("conflicts") or ())
    conflicts.extend(status.get("metrics_conflicts") or ())
    if unique["failed"]:
        conflicts.append("test_failures_detected")
    if unique["errors"]:
        conflicts.append("test_errors_detected")
    if status.get("parsing_errors"):
        conflicts.append("test_report_parse_error")
    if status.get("stale_test_reports"):
        conflicts.append(STALE_CONFLICT)
    collection_summary = str(
        status.get("collection_error_summary") or test_stats.get("collection_error_summary") or ""
    ).strip()
    return {
        "discovered": _first_nonnegative_int(
            test_stats.get("discovered"), status.get("static_test_count")
        ),
        "unique": unique,
        "raw": raw,
        "flaky_count": _first_nonnegative_int(status.get("flaky_count"), 0) or 0,
        "conflicts": list(dict.fromkeys(str(item) for item in conflicts if item)),
        **(
            {"driven_modules": list(test_stats["driven_modules"])}
            if isinstance(test_stats.get("driven_modules"), list)
            else {}
        ),
        **(
            {"test_modules": list(test_stats["test_modules"])}
            if isinstance(test_stats.get("test_modules"), list)
            else {}
        ),
        # Plan 4 audit fix: collection facts must survive into the sealed
        # snapshot — dropping them here recreated the projection failure the
        # 2026-07-26 audit diagnosed. Absent facts stay absent keys so
        # pre-Plan-4 rollup shapes (and their exact-dict tests) are unchanged.
        **{
            key: value
            for key, value in {
                # #39: the denominator's basis travels with the denominator.
                # A number sealed without it reads as a complete survey even
                # when twelve of twenty modules were never counted.
                "denominator_basis": (
                    str(
                        status.get("denominator_basis") or test_stats.get("denominator_basis") or ""
                    ).strip()
                    or None
                ),
                "denominator_unmeasured_modules": _first_nonnegative_int(
                    status.get("denominator_unmeasured_modules"),
                    test_stats.get("denominator_unmeasured_modules"),
                ),
                "denominator_module_total": _first_nonnegative_int(
                    status.get("denominator_module_total"),
                    test_stats.get("denominator_module_total"),
                ),
                "denominator_bare_total": _first_nonnegative_int(
                    status.get("denominator_bare_total"),
                    test_stats.get("denominator_bare_total"),
                ),
                "collection_errors": _first_nonnegative_int(
                    status.get("collection_errors"), test_stats.get("collection_errors")
                ),
                "collection_errors_skipped": _first_nonnegative_int(
                    status.get("collection_errors_skipped"),
                    test_stats.get("collection_errors_skipped"),
                ),
                "collection_error_summary": collection_summary or None,
                # Plan 5 Task B2: the receipt-scoped basis travels WITH the
                # counts it produced. Auxiliary reports stay visible next to
                # the primary numerator without ever entering it, and stale
                # (superseded) reports are named rather than silently dropped.
                # `receipt_scoped` states that the counts came from the claim
                # partition (constant for that parser since 2026-08-14); a
                # rollup without it came from the unpartitioned shell fallback.
                "receipt_scoped": True if status.get("receipt_scoped") else None,
                "auxiliary_test_stats": _excluded_report_counts(status.get("auxiliary_test_stats")),
                "stale_test_reports": (
                    [str(item) for item in status.get("stale_test_reports") or ()] or None
                ),
                # The third destination's VOLUME, not just its file names: a
                # superseded-sha claim that names only paths drops its
                # executions out of every disclosure, so a rewritten report
                # reads exactly like a report that never existed.
                "stale_test_stats": _excluded_report_counts(status.get("stale_test_stats")),
                # The fourth destination — attributed, and unmeasured. A receipt
                # claims these bytes and the parser could not open them, so
                # there is nothing to count except HOW MANY reports that is.
                "unmeasured_test_reports": (
                    [str(item) for item in status.get("unmeasured_test_reports") or ()] or None
                ),
                "unmeasured_test_stats": _excluded_report_counts(
                    status.get("unmeasured_test_stats")
                ),
                "execution_state": (str(status.get("test_execution_state") or "").strip() or None),
                "execution_reason": (
                    str(status.get("test_execution_reason") or "").strip() or None
                ),
                "execution_receipt_ids": (
                    [
                        str(item)
                        for item in status.get("test_execution_receipt_ids") or ()
                        if str(item).strip()
                    ]
                    or None
                ),
                "interrupted_receipt_ids": (
                    [
                        str(item)
                        for item in status.get("test_interrupted_receipt_ids") or ()
                        if str(item).strip()
                    ]
                    or None
                ),
                # Which modules that declare tests the test commands switched
                # off, and by what (`skipped_test_goals.switched_off_modules`).
                "switched_off": _switched_off(status.get("test_switched_off")),
            }.items()
            if value is not None
        },
    }


def _switched_off(value: Any) -> dict[str, Any] | None:
    from .skipped_test_goals import validate_switched_off

    if value is None:
        return None
    try:
        return validate_switched_off(value)
    except ValueError:
        return None


def _excluded_report_counts(value: Any) -> dict[str, int] | None:
    """A destination's volume in the primary rollup's count shape.

    Auxiliary (claimed by nobody), stale (claimed, superseded) and unmeasured
    (claimed, unreadable) reports all land here, each under its own key and
    never merged into one another or into the headline. Present only when the
    validator observed that destination at all; an all-zero block still counts
    as observed ("reports existed, no tests ran").

    ``unparseable`` is a count of reports whose volume could not be measured at
    all, carried so an all-zero block can say WHICH zero it is. It is not a
    count field: it never enters an executed/passed/... sum, and it stays an
    absent key when the corpus parsed cleanly.
    """
    if not isinstance(value, Mapping) or not value:
        return None
    counts = {
        name: _first_nonnegative_int(value.get(name), 0) or 0
        for name in ("executed", "passed", "failed", "errors", "skipped")
    }
    unparseable = _first_nonnegative_int(value.get("unparseable"), 0) or 0
    if unparseable:
        counts["unparseable"] = unparseable
    return counts


def _normalized_domain_root(value: Any) -> str:
    raw = str(value or "").strip()
    return raw.rstrip("/") or raw


def _recommendation_fact(requirements: Mapping[str, Any] | None, key: str) -> Any:
    """One recommendation fact, read the way every other rec fact is read.

    The survey manifest projects the recommendation's keys at top level; a
    manifest written before that projection existed carries only the nested
    ``build_recommendation`` (same dual read as ``attempt_policy``'s
    ``build_system`` lookup).
    """
    if not isinstance(requirements, Mapping):
        return None
    value = requirements.get(key)
    if value is None:
        recommendation = requirements.get("build_recommendation")
        if isinstance(recommendation, Mapping):
            value = recommendation.get(key)
    return value


def _surveyed_domain_roots(requirements: Mapping[str, Any] | None) -> tuple[str, ...]:
    """``build_domains`` roots in survey order (Stage C schema v1)."""
    raw = _recommendation_fact(requirements, "build_domains")
    if not isinstance(raw, (list, tuple)):
        return ()
    roots: list[str] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        root = _normalized_domain_root(item.get("root"))
        if root and root not in roots:
            roots.append(root)
    return tuple(roots)


def _domain_blockers(requirements: Mapping[str, Any] | None) -> dict[str, str]:
    """Consumer root -> the incompatible edge's detail, sealed before any attempt."""
    raw = _recommendation_fact(requirements, "domain_edges")
    if not isinstance(raw, (list, tuple)):
        return {}
    blockers: dict[str, str] = {}
    for edge in raw:
        if not isinstance(edge, Mapping):
            continue
        if str(edge.get("status") or "").strip().lower() != "version_incompatible":
            continue
        consumer = _normalized_domain_root(edge.get("consumer"))
        if not consumer or consumer in blockers:
            continue
        blockers[consumer] = str(edge.get("detail") or "").strip()
    return blockers


def _receipt_order(receipt: Mapping[str, Any]) -> tuple[int, str]:
    """Invocation order from the receipt id's process-monotonic sequence."""
    receipt_id = str(receipt.get("receipt_id") or "")
    tail = receipt_id.rsplit("-", 1)[-1]
    try:
        sequence = int(tail)
    except ValueError:
        sequence = -1
    return (sequence, receipt_id)


def _read_invocation_receipts(
    orchestrator,
) -> tuple[tuple[Mapping[str, Any], ...], tuple[str, ...]]:
    """Every current host-authorized live-schema receipt, or one conflict.

    Container files are forensic mirrors, not authority.  Historical v1
    records and fully valid foreign-run live-schema records may remain in a
    reused container, but an unknown/superseded/future/malformed current shape
    cannot be skipped: it may be the later failure that caps any surveyed
    domain.
    """
    if orchestrator is None:
        return (), ()

    def scope(
        payload: Mapping[str, Any], current_run_id: str | None
    ) -> Literal["current", "foreign", "forensic"]:
        version = payload.get("schema_version", 1)
        if version == 1 and not isinstance(version, bool):
            return "forensic"
        if version != RECEIPT_SCHEMA_VERSION or isinstance(version, bool):
            return "current"
        try:
            normalized = validate_receipt_v2(
                payload,
                expected_id=str(payload.get("receipt_id") or ""),
            )
        except (TypeError, ValueError):
            return "current"
        return (
            "foreign"
            if current_run_id and normalized.get("run_id") != current_run_id
            else "current"
        )

    read = read_live_published_json_records(
        orchestrator,
        RECEIPT_DIR,
        record_kind="invocation_receipt",
        validator=lambda payload, expected_id: validate_receipt_v2(
            payload,
            expected_id=expected_id,
        ),
        publication_binding=lambda payload: EvidencePublicationBinding(
            run_id=str(payload["run_id"]),
            contract_id=payload.get("contract_id"),
            contract_hash=payload.get("contract_hash"),
        ),
        record_scope=scope,
    )
    if not read.complete or read.conflict is not None:
        return (), (f"receipt_{read.conflict or 'stream_unreadable'}",)
    receipts = tuple(
        dict(record.payload) for record in read.records if record.payload.get("working_directory")
    )
    return receipts, ()


def _read_evidence_assessments(
    orchestrator,
) -> tuple[tuple[Mapping[str, Any], ...], tuple[str, ...]]:
    """Every readable ReceiptAssessment, plus named read conflicts.

    An assessment is the append-only typed interpretation of ONE receipt
    (``{assessment_id, receipt_id, typed_code, detail}``). Records that name no
    receipt or no typed code carry no interpretation and are not evidence.
    """
    if orchestrator is None:
        return (), ()
    from .evidence_assessments import read_live_assessment_ledger

    read = read_live_assessment_ledger(orchestrator)
    if not read.complete or read.conflict is not None:
        return (), (f"assessment_{read.conflict or 'stream_unreadable'}",)
    assessments = tuple(
        dict(record.payload)
        for record in read.records
        if str(record.payload.get("receipt_id") or "").strip()
        and str(record.payload.get("typed_code") or "").strip()
    )
    return assessments, ()


@dataclass(frozen=True)
class _DomainDerivation:
    """Derived per-domain states plus the named conflicts the read produced.

    ``states`` is ``None`` when no build domains were surveyed; conflicts are
    reported either way, because an unreadable evidence record is a fact about
    the run whether or not the project decomposes into domains.

    ``omissions`` is what the receipts themselves declared they could not
    carry (``<receipt_id>:<field>``). It is not a conflict: the record is
    intact and readable, and it is stating its own hole — but a rollup built
    over a receipt that dropped its testcase rows must not read like a rollup
    over a dispatch that ran no tests.
    """

    states: dict[str, dict[str, str]] | None = None
    conflicts: tuple[str, ...] = ()
    omissions: tuple[str, ...] = ()


def _condemned_receipt_ids(
    receipts: Iterable[Mapping[str, Any]],
    assessments: Iterable[Mapping[str, Any]],
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Receipt ids a failure-class assessment condemns, plus named conflicts.

    A SET, so append-only storage holding the same verdict twice (two
    assessment ids, one receipt) is one state transition and not two. An
    assessment naming a receipt we never read is a named conflict rather than a
    crash or an invented failure: without the receipt there is no working
    directory to attribute it to.
    """
    known = {str(receipt.get("receipt_id") or "").strip() for receipt in receipts}
    condemned: set[str] = set()
    conflicts: list[str] = []
    for record in assessments:
        receipt_id = str(record.get("receipt_id") or "").strip()
        if not receipt_id and isinstance(record.get("event_or_intent_id"), str):
            # A ControlAssessment interprets a pre-dispatch event, not a
            # receipt (spec §C4) — same directory, different subject. It can
            # neither condemn a receipt nor count as a missing reference.
            continue
        if receipt_id not in known:
            logger.warning(
                f"evidence assessment {record.get('assessment_id')!r} names unknown "
                f"receipt {receipt_id!r}"
            )
            conflicts.append("assessment_receipt_missing")
            continue
        if str(record.get("typed_code") or "").strip() in _FAILURE_CLASS_ASSESSMENT_CODES:
            condemned.add(receipt_id)
    return frozenset(condemned), tuple(dict.fromkeys(conflicts))


# Effective actions that PRODUCE something a domain state may rest on.
# Inspection verbs (dependencies/deps, help, tasks, probes) are visible
# evidence but never an attempt (spec §C2 execution law).
_PRODUCTION_ACTION_PREFIXES = (
    "compile",
    "test",
    "package",
    "install",
    "publish",
    "assemble",
    "build",
    "verify",
    "native",
)


def _is_production_action(value: Any) -> bool:
    action = str(value or "").strip().lower()
    if not action:
        # A receipt that states no effective action states an attempt of the
        # requested verb — the pre-Stage-B shape. Counting it preserves the
        # recorded Plan 5 sessions' domain states unchanged.
        return True
    first = action.split()[0].rsplit(":", 1)[-1]
    return any(first.startswith(prefix) for prefix in _PRODUCTION_ACTION_PREFIXES)


def _declared_evidence_omissions(receipts: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """``<receipt_id>:<field>`` for every field a receipt says it could not carry.

    Read from the receipts themselves, not inferred from an absent key: only
    the receipt knows the difference between "this dispatch observed nothing"
    and "this dispatch observed something the receipt could not represent".
    """
    named: list[str] = []
    for receipt in receipts:
        receipt_id = str(receipt.get("receipt_id") or "").strip() or "unidentified_receipt"
        for entry in receipt.get("evidence_omissions") or ():
            if not isinstance(entry, Mapping):
                continue
            field = str(entry.get("field") or "").strip()
            if field:
                named.append(f"{receipt_id}:{field}")
    return tuple(sorted(dict.fromkeys(named)))


def _domain_states(
    requirements: Mapping[str, Any] | None,
    receipts: Iterable[Mapping[str, Any]],
    assessments: Iterable[Mapping[str, Any]] = (),
) -> _DomainDerivation:
    """Per-domain state from the coordinate graph, receipts and assessments.

    ``states`` is ``None`` when no build domains were surveyed — the
    single-domain (cli, tvm) path, where the rollups keep their pre-Stage-C
    shape exactly.

    Semantic failure has TWO immutable sources (spec §C4): the receipt's own
    ``outcome == "failed"`` OR a failure-class ``ReceiptAssessment`` naming it.
    The assessment wins over a raw exit 0 — that is the whole point of deleting
    the ``mark_semantic_failure`` rewrite: the receipt keeps saying what the
    command did, and the append-only assessment says what it means.

    Precedence, strictest first: a FAILED receipt outranks a classified blocker
    (accurate classification never erases an observed failure), a blocker
    outranks both a success receipt and untried (P0-F: "required + blocked
    forbids global success" — a disposition is not success by itself), and a
    domain with neither a receipt nor an edge is untried.

    One invocation belongs to ONE domain: a receipt binds to the NEAREST
    containing domain root. Crediting an aggregator because a nested domain
    built is the overclaim this stage exists to remove.
    """
    receipts = tuple(receipts)
    condemned, conflicts = _condemned_receipt_ids(receipts, assessments)
    omissions = _declared_evidence_omissions(receipts)
    roots = _surveyed_domain_roots(requirements)
    if not roots:
        return _DomainDerivation(None, conflicts, omissions)
    blockers = _domain_blockers(requirements)
    attempted: dict[str, str] = {}
    for receipt in sorted(receipts, key=_receipt_order):
        outcome = str(receipt.get("outcome") or "").strip().lower()
        if outcome not in {"completed", "failed"}:
            continue
        # Live p6v-bigtop-r3: a completed `gradle dependencies` PROBE at the
        # spark root scored the domain green. The edge law deliberately lets
        # dependency probes through so a mismatch can show itself — an
        # inspection is never a production attempt, and only production
        # verbs may settle a domain's state.
        if not _is_production_action(receipt.get("effective_action")):
            continue
        if str(receipt.get("receipt_id") or "").strip() in condemned:
            outcome = "failed"
        # ``working_directory`` is the requested coordinate.  A receipt's
        # authoritative physical binding is ``actual_cwd`` when present (the
        # same field current-run validation already checks); using the request
        # here can credit the wrong island after a legitimate runner redirect.
        directory = _normalized_domain_root(
            receipt.get("actual_cwd") or receipt.get("working_directory")
        )
        if not directory:
            continue
        containing = [
            root for root in roots if directory == root or directory.startswith(f"{root}/")
        ]
        if containing:
            # Retry semantics (same rule the finalizer's observation aggregate
            # uses): the LATEST receipt at a root is that domain's current
            # attempt state.
            nearest = max(containing, key=len)
            attempted[nearest] = "success" if outcome == "completed" else "failed"
    states: dict[str, dict[str, str]] = {}
    for root in roots:
        blocker = blockers.get(root)
        attempt = attempted.get(root)
        if attempt == "failed":
            state = "failed"
        elif blocker is not None:
            state = "blocked"
        elif attempt is not None:
            state = attempt
        else:
            state = "untried"
        entry = {"state": state}
        if blocker:
            entry["blocker"] = blocker
        states[root] = entry
    return _DomainDerivation(states, conflicts, omissions)


def _gate_domain_states(
    orchestrator,
    requirements: Mapping[str, Any] | None = None,
    *,
    receipt_scope: Any = None,
) -> _DomainDerivation:
    """Domain states for one gate pass; never raises, never blocks the gate.

    ``requirements`` lets a caller that already read the survey manifest reuse
    it instead of paying a second container round-trip.

    Replay-safe: the derivation is a pure function of the two record
    directories, so reading the same receipts and assessments twice yields
    byte-identical states and the same named conflicts.
    """
    if orchestrator is None:
        return _DomainDerivation()
    try:
        manifest_conflicts: list[str] = []
        if requirements is None:
            from sag.tools.internal.build_preflight import read_live_build_requirements

            manifest_read = read_live_build_requirements(orchestrator)
            if not manifest_read.complete or manifest_read.conflict is not None:
                manifest_conflicts.append(
                    f"build_requirements_{manifest_read.conflict or 'stream_unreadable'}"
                )
                requirements = {}
            else:
                requirements = manifest_read.payload or {}
        receipts, receipt_conflicts = _read_invocation_receipts(orchestrator)
        assessments, assessment_conflicts = _read_evidence_assessments(orchestrator)
        conflicts = [*manifest_conflicts, *receipt_conflicts, *assessment_conflicts]

        # Live callers pass an immutable run/checkout/root scope.  Historical
        # pure-derivation callers omit it and retain the schema-v1 replay
        # contract.  A foreign receipt is known historical evidence; an
        # assessment naming it is therefore ignored rather than mislabeled as
        # a dangling current-run reference.
        if receipt_scope is not None:
            from sag.agent.attempt_policy import current_run_production_build_receipt

            if not bool(getattr(receipt_scope, "available", False)):
                status = str(getattr(receipt_scope, "status", "unavailable") or "unavailable")
                conflicts.append(f"receipt_binding_{status}")
                receipts = ()
                assessments = ()
            else:
                all_receipt_ids = {
                    str(receipt.get("receipt_id") or "").strip() for receipt in receipts
                }
                current_receipts = tuple(
                    receipt
                    for receipt in receipts
                    if current_run_production_build_receipt(
                        receipt,
                        receipt_id=str(receipt.get("receipt_id") or "").strip(),
                        run_id=str(getattr(receipt_scope, "run_id", "") or ""),
                        target_sha=str(getattr(receipt_scope, "target_sha", "") or ""),
                        project_root=str(getattr(receipt_scope, "project_root", "") or ""),
                    )
                )
                current_ids = {
                    str(receipt.get("receipt_id") or "").strip() for receipt in current_receipts
                }
                historical_ids = all_receipt_ids - current_ids
                receipts = current_receipts
                assessments = tuple(
                    record
                    for record in assessments
                    if str(record.get("receipt_id") or "").strip() not in historical_ids
                )

        # A corrupt assessment could be the failure interpretation of an
        # otherwise green receipt; a corrupt receipt could be a later failure
        # at the same root.  Using the readable prefix would therefore invent
        # success.  Keep surveyed domains visible but derive every one as
        # untried until the evidence stream is readable again.
        hard_conflicts = {
            "receipt_stream_unreadable",
            "receipt_record_malformed",
            "receipt_schema_unsupported",
            "assessment_stream_unreadable",
            "assessment_record_malformed",
            "assessment_schema_unsupported",
        }
        if hard_conflicts.intersection(conflicts):
            receipts = ()
            assessments = ()
        derived = _domain_states(requirements, receipts, assessments)
        return replace(
            derived,
            conflicts=tuple(dict.fromkeys((*conflicts, *derived.conflicts))),
        )
    except Exception as exc:
        logger.debug(f"domain states unavailable at the gate: {exc}")
        return _DomainDerivation()


def _live_receipt_scope(validator, orchestrator, requirements=None):
    """Return the validator's explicit live run scope, or ``None`` for replay.

    Pure/historical callers deliberately omit ``receipt_run_id`` and retain
    the schema-v1 derivation contract.  Production validators are bound to the
    setup run at construction, so their domain rollups may consume only
    receipts that match the container run pin, checkout and surveyed root.
    """

    run_id = str(getattr(validator, "receipt_run_id", "") or "").strip()
    if not run_id or orchestrator is None:
        return None
    from sag.agent.attempt_policy import resolve_current_build_receipt_scope

    workspace_root = str(getattr(validator, "project_path", "") or "/workspace").strip()
    return resolve_current_build_receipt_scope(
        orchestrator,
        run_id=run_id,
        manifest=requirements,
        workspace_root=workspace_root,
    )


def _inspect_analyze(
    validator,
    project_name,
    orchestrator=None,
    *,
    expected_attempt_id: str | None = None,
) -> _ValidatorObservation:
    method = getattr(validator, "validate_project_analysis_status", None)
    if method is None:
        return _ValidatorObservation(
            ValidatorState.UNAVAILABLE,
            reason="project analysis evidence is unavailable",
            code="analysis_unavailable",
            control_disposition=GateControlDisposition.HARNESS_RECOVERY_REQUIRED,
            blocker_owner=BlockerOwner.HARNESS,
        )
    status = method(project_name)
    analysis_code = str(status.get("analysis_status_code") or "")
    state = _state_from_evidence_status(status.get("evidence_status") or status.get("status"))
    if analysis_code in _ANALYSIS_HARNESS_FAILURE_CODES:
        # Category 1 makes survey persistence an engine guarantee. Missing or
        # unreadable survey state therefore indicts the harness, not the
        # project and not the model's choice of another analyze invocation.
        state = ValidatorState.UNAVAILABLE
    elif analysis_code == "analysis_static_count_missing":
        # A denominator can be physically absent.  That is an honest partial
        # survey, not a failed survey and not a reason to prescribe a rerun.
        state = ValidatorState.PARTIAL
    elif state is ValidatorState.UNAVAILABLE:
        if status.get("analyzed") and status.get("has_static_test_count"):
            state = ValidatorState.GREEN
        elif status.get("analyzed"):
            state = ValidatorState.PARTIAL
        elif status.get("success") is True:
            state = ValidatorState.GREEN
        elif status.get("success") is False or analysis_code:
            state = ValidatorState.RED
    projected_reason, projected_suggestions = _ANALYSIS_STATUS_PROJECTIONS.get(
        analysis_code,
        ("", ()),
    )
    analysis_status_facts = status.get("analysis_status_facts")
    if not isinstance(analysis_status_facts, Mapping):
        analysis_status_facts = {}
    harness_failure = analysis_code in _ANALYSIS_HARNESS_FAILURE_CODES
    plan_ready = False
    plan_present = False
    plan_ref = ""
    plan_sha256 = ""
    plan_source_attempt_id = ""
    plan_error = ""
    try:
        from .project_execution_plan import (
            PROJECT_EXECUTION_PLAN_PATH,
            read_sealed_project_execution_plan,
        )

        artifact = read_sealed_project_execution_plan(orchestrator)
        if artifact is not None:
            plan_present = True
            plan_ref = PROJECT_EXECUTION_PLAN_PATH
            plan_sha256 = artifact.authored_plan_sha256
            plan_source_attempt_id = artifact.source_attempt_id
            expected = str(expected_attempt_id or "").strip()
            plan_ready = bool(expected and plan_source_attempt_id == expected)
            if expected and not plan_ready:
                plan_error = (
                    "sealed execution plan belongs to "
                    f"{plan_source_attempt_id!r}, not current Analyze attempt {expected!r}"
                )
    except Exception as exc:
        # Survey truth remains independently gradable.  The missing/corrupt
        # plan only withholds entry into Build; a fresh model-authored candidate
        # may still be submitted and atomically replace it on this attempt.
        plan_error = str(exc)[:1000]
    survey_ready = state in {ValidatorState.GREEN, ValidatorState.PARTIAL}
    evidence_refs = list(_status_refs(status))
    if plan_ref:
        evidence_refs.append(plan_ref)
    return _ValidatorObservation(
        state,
        reason=projected_reason
        or status.get("reason")
        or "project analysis validator returned no conclusion",
        evidence_refs=tuple(dict.fromkeys(evidence_refs)),
        suggestions=projected_suggestions,
        code=analysis_code or f"analysis_{state.value}",
        validated_facts={
            "analysis.build_entry_ready": survey_ready,
            "analysis.status_code": analysis_code or None,
            "analysis.status_facts": dict(analysis_status_facts),
            "analysis.execution_plan_sealed": plan_ready,
            "analysis.execution_plan_artifact_present": plan_present,
            "analysis.execution_plan_ref": plan_ref or None,
            "analysis.execution_plan_sha256": plan_sha256 or None,
            "analysis.execution_plan_source_attempt_id": plan_source_attempt_id or None,
            "analysis.execution_plan_expected_attempt_id": (
                str(expected_attempt_id or "").strip() or None
            ),
            **({"analysis.execution_plan_error": plan_error} if plan_error else {}),
        },
        control_disposition=(
            GateControlDisposition.HARNESS_RECOVERY_REQUIRED
            if harness_failure
            else GateControlDisposition.TERMINAL_CLAIMABLE
        ),
        blocker_owner=BlockerOwner.HARNESS if harness_failure else BlockerOwner.NONE,
    )


def _inspect_build(validator, project_name, orchestrator=None) -> _ValidatorObservation:
    if validator is None:
        raise RuntimeError("no physical validator available")
    status = validator.validate_build_status(project_name)
    from sag.agent.module_coverage import physical_build_judgment

    evidence = status.get("evidence") or {}
    jvm = isinstance(evidence, Mapping) and evidence.get("build_system") in {"maven", "gradle"}
    state = _state_from_evidence_status(status.get("evidence_status"))
    if jvm and (judgment := physical_build_judgment(status)) is not None:
        state = {
            "success": ValidatorState.GREEN,
            "partial": ValidatorState.PARTIAL,
            "failed": ValidatorState.RED,
        }[judgment]
    elif state is ValidatorState.UNAVAILABLE:
        if status.get("success") and status.get("build_complete", True):
            state = ValidatorState.GREEN
        elif status.get("success"):
            state = ValidatorState.PARTIAL
        elif status.get("success") is False:
            state = ValidatorState.RED
    reason = status.get("reason") or "build validator returned no conclusion"
    if jvm and state is ValidatorState.GREEN:
        reason = (
            "JVM compilation evidence observed. Required command receipts determine task "
            "completion. Official-CI evidence determines scope attainment separately."
        )
    suggestions: tuple[str, ...] = ()
    if state is not ValidatorState.GREEN:
        suggestions = (
            "Build evidence is not green; artifact and module-coverage facts identify "
            "the unresolved scope.",
            "An external impediment requires evidence references; project failures "
            "remain project-owned.",
        )

    # Agent-facing coverage checklist (live 2026-07-18: one bigtop run gave up
    # with islands unattempted because the gate only said "evidence is green";
    # another fixated on a broken island while three healthy ones sat
    # untouched). The gate response NAMES what built and what has no output —
    # on acceptance too, not only on rejection. Same computation the finalizer
    # folds at evidence-close (sag.agent.module_coverage): one algorithm, so
    # mid-run guidance can never disagree with the sealed verdict.
    # Plan 8 §3.5: `shared_module_scan` returns the scan `validate_build_status`
    # just decided on, so the checklist half of this sentence and the verdict
    # half cannot come from two different walks of the tree.
    from sag.agent.module_coverage import coverage_checklist_line, shared_module_scan

    requirements: Mapping[str, Any] | None = None
    islands = None
    if orchestrator is not None:
        try:
            from sag.tools.internal.build_preflight import read_live_build_requirements

            manifest_read = read_live_build_requirements(orchestrator)
            if manifest_read.complete and manifest_read.conflict is None:
                requirements = manifest_read.payload or {}
                islands = requirements.get("build_islands")
        except Exception:
            requirements = None
            islands = None
    checklist = coverage_checklist_line(
        shared_module_scan(validator, project_name), islands=islands
    )
    if checklist:
        reason = f"{reason} · {'Filesystem diagnostic: ' if jvm else ''}{checklist}"
        if not jvm and ("no output yet" in checklist or "remaining:" in checklist):
            suggestions = (
                *suggestions,
                "Modules without build output remain (see the coverage line); they "
                "cannot be counted as green terminal evidence.",
            )
    explicit_ready = status.get("test_entry_ready")
    evidence = status.get("evidence") or {}
    if not isinstance(explicit_ready, bool) and isinstance(evidence, dict):
        explicit_ready = evidence.get("test_entry_ready")
    if isinstance(explicit_ready, bool):
        test_entry_ready = explicit_ready
    elif state is ValidatorState.GREEN:
        test_entry_ready = True
    elif state is ValidatorState.PARTIAL and isinstance(evidence, dict):
        test_entry_ready = bool(
            evidence.get("has_artifacts")
            or evidence.get("has_build_fingerprints")
            or evidence.get("test_classpath")
            or evidence.get("test_discovery")
        )
    else:
        test_entry_ready = False
    validated_facts: dict[str, Any] = {"build.test_entry_ready": test_entry_ready}
    if jvm:
        validated_facts["build.validation_scope"] = "compilation_evidence"
        if isinstance(status.get("build_complete"), bool):
            validated_facts["build.artifact_coverage_complete"] = status["build_complete"]
    compiled_classes = _first_nonnegative_int(
        evidence.get("class_count") if isinstance(evidence, Mapping) else None,
        status.get("compiled_classes"),
    )
    if compiled_classes is not None:
        validated_facts["build.compiled_classes"] = compiled_classes
    # Plan 5 Task C2 (P0-B/P0-F): per-domain outcomes ride WITH the build
    # rollup they scope. Absent when no build domains were surveyed, so
    # single-domain projects seal the pre-Stage-C shape byte-identically.
    derived = _gate_domain_states(
        orchestrator,
        requirements,
        receipt_scope=_live_receipt_scope(validator, orchestrator, requirements),
    )
    if derived.states is not None:
        validated_facts["build.domain_states"] = derived.states
    if derived.conflicts:
        # Plan 6 Stage 0: a record we could not read is named, never silently
        # dropped. Absent when the read was clean, so single-domain and
        # recorded-replay runs seal the pre-Plan-6 fact set byte-identically.
        validated_facts["build.evidence_conflicts"] = list(derived.conflicts)
    if derived.omissions:
        # What the receipts declared they could not carry. A hole a receipt
        # STATES is not an integrity failure — the gate keeps grading — but it
        # is the difference between "no rows were observed" and "rows were
        # observed and could not be written down", and only the receipt knows
        # which one this is.
        validated_facts["build.evidence_omissions"] = list(derived.omissions)
    evidence_integrity_failure = any(
        conflict.startswith(("build_requirements_", "receipt_", "assessment_"))
        for conflict in derived.conflicts
    )
    if evidence_integrity_failure:
        state = ValidatorState.UNAVAILABLE
        reason = "build evidence ledger integrity is unavailable: " + ", ".join(derived.conflicts)
    return _ValidatorObservation(
        state,
        reason=reason,
        evidence_refs=_status_refs(status),
        suggestions=suggestions,
        code=(
            "build_evidence_ledger_unavailable"
            if evidence_integrity_failure
            else f"build_{state.value}"
        ),
        validated_facts=validated_facts,
        control_disposition=(
            GateControlDisposition.HARNESS_RECOVERY_REQUIRED
            if evidence_integrity_failure
            else GateControlDisposition.TERMINAL_CLAIMABLE
        ),
        blocker_owner=(BlockerOwner.HARNESS if evidence_integrity_failure else BlockerOwner.NONE),
    )


def _inspect_test(validator, project_name, orchestrator=None) -> _ValidatorObservation:
    if validator is None:
        raise RuntimeError("no physical validator available")
    status = validator.validate_test_status(project_name)
    receipt_error = str(status.get("receipt_error") or "").strip()
    if receipt_error:
        # Plan 5 Task B2 / matrix row "receipt persistence fails": receipts we
        # cannot read leave every scanned report unattributed. RED, not
        # UNAVAILABLE — an unverifiable rollup must block a partial claim too,
        # while an honest failed/blocked claim can still close the phase.
        return _ValidatorObservation(
            ValidatorState.RED,
            reason=f"invocation-receipt evidence is unreadable: {receipt_error}",
            evidence_refs=tuple(str(ref) for ref in status.get("receipt_error_files") or ()),
            suggestions=(
                "The named receipt is unreadable; a truncated or partial write blocks "
                "test closure.",
            ),
            code="test_receipt_unreadable",
            validated_facts={},
        )
    test_stats = status.get("test_stats") or {}
    executed = int(test_stats.get("executed", status.get("total_tests", 0)) or 0)
    discovered = test_stats.get("discovered", status.get("static_test_count"))
    discovered = int(discovered or 0)
    errors = int(status.get("error_tests", 0) or 0)
    total = int(status.get("total_tests", executed) or 0)

    # Every branch below states its own three fields together (spec §2.3). The
    # overriding branches used to keep the validator's sentence, so a RED
    # "collection failed" could arrive narrating a completed execution.
    #
    # The branches DRAFT that triple; the one `_GradedDecision` is built at the
    # end, from the triple that is actually sealed. Grading a draft here failed
    # the whole gate to `validator_unavailable` over a sentence the very next
    # branch throws away — a refusal aimed at a statement no reader would ever
    # have seen (review 2026-08-14).
    if errors == total and total > 0:
        state, code, reason = (
            ValidatorState.RED,
            "test_collection_failed",
            (
                f"every executed test errored: {errors:,} of {total:,} — "
                "the suite produced no test outcome"
            ),
        )
    elif discovered > 0 and executed == 0:
        # The validator's own sentence for this state names the CAUSE when it
        # has one ("Test collection failed for 28 files — 0 tests executed");
        # it is that decision's render of the same physical fact, not a second
        # opinion, so consuming it keeps the cause rather than generalizing it
        # away. The rendered sentence is the floor when it said nothing.
        state, code, reason = (
            ValidatorState.RED,
            "tests_not_executed",
            str(status.get("reason") or "").strip() or no_execution_sentence(discovered),
        )
    else:
        observed = _state_from_evidence_status(
            status.get("evidence_status") or status.get("status")
        )
        if observed is ValidatorState.UNAVAILABLE and not status.get("has_test_reports"):
            detail = str(status.get("reason") or "").strip()
            observed_reason = "no test reports or execution evidence available"
            if detail:
                observed_reason = f"{observed_reason}: {detail}"
        else:
            observed_reason = status.get("reason") or "test validator returned no conclusion"
        state, code, reason = observed, f"test_{observed.value}", observed_reason
    suggestions: tuple[str, ...] = ()
    if state is not ValidatorState.GREEN:
        suggestions = (
            "Test execution or report evidence is not green; the recorded counts and "
            "evidence references define the unresolved scope.",
            "An external impediment requires evidence references; project failures "
            "remain project-owned.",
        )
    rollup = _validated_test_rollup(status)
    if rollup is not None:
        # Plan 5 Task C2: the domain decomposition scopes the test rollup the
        # same way it scopes the build one. Key absent when no domains were
        # surveyed (established absent-when-inapplicable pattern above).
        requirements: Mapping[str, Any] | None = None
        if orchestrator is not None:
            try:
                from sag.tools.internal.build_preflight import read_live_build_requirements

                manifest_read = read_live_build_requirements(orchestrator)
                if manifest_read.complete and manifest_read.conflict is None:
                    requirements = manifest_read.payload or {}
            except Exception:
                requirements = None
        derived = _gate_domain_states(
            orchestrator,
            requirements,
            receipt_scope=_live_receipt_scope(validator, orchestrator, requirements),
        )
        if derived.states is not None:
            rollup["domain_states"] = derived.states
        if derived.conflicts:
            # Plan 6 Stage 0: named evidence-read conflicts ride the rollup's
            # existing conflicts channel into the sealed snapshot.
            rollup["conflicts"] = list(
                dict.fromkeys([*(rollup.get("conflicts") or ()), *derived.conflicts])
            )
        evidence_integrity_failure = any(
            conflict.startswith(("build_requirements_", "receipt_", "assessment_"))
            for conflict in derived.conflicts
        )
        if evidence_integrity_failure:
            state, code, reason = (
                ValidatorState.UNAVAILABLE,
                "test_evidence_ledger_unavailable",
                "test evidence ledger integrity is unavailable: " + ", ".join(derived.conflicts),
            )
        receipt_scoped = rollup.get("receipt_scoped") is True
        if executed > 0 and not receipt_scoped and not evidence_integrity_failure:
            # Universal claim scoping (2026-08-14) made this key constant for
            # the compact in-container parser: a receipt-free run partitions
            # its corpus too, and seals `receipt_scoped: True` with a zero
            # headline. So the key's ABSENCE no longer means "this run had no
            # receipts" — it means these counts did not come out of the claim
            # partition at all (the shell find/cat fallback, reached when the
            # compact parser could not run). Unpartitioned counts stay visible
            # as facts and still may not close the phase.
            evidence_integrity_failure = True
            state, code, reason = (
                ValidatorState.UNAVAILABLE,
                "test_receipt_missing",
                (
                    "test execution counts did not come from the receipt-claim partition; "
                    "unattributable reports cannot close the test phase"
                ),
            )
        elif executed > 0 and receipt_scoped and not evidence_integrity_failure:
            # Counts prove observed results; receipt completion separately
            # proves that the runner finished. Project assertion red remains
            # compatible with a completed execution, while a missing or
            # unknown completion cannot be supplied by a complete fraction.
            execution_state = str(rollup.get("execution_state") or "").strip().lower()
            if execution_state == "partial":
                decision = _GradedDecision(
                    state=ValidatorState.PARTIAL,
                    code="test_execution_interrupted",
                    reason=(
                        str(rollup.get("execution_reason") or "").strip()
                        or f"test execution incomplete after {executed:,} sealed result(s)"
                    ),
                )
            elif execution_state == "failed":
                decision = _GradedDecision(
                    state=ValidatorState.RED,
                    code="test_execution_failed",
                    reason=(
                        str(rollup.get("execution_reason") or "").strip()
                        or "test execution failed before completion"
                    ),
                )
            elif execution_state == "completed":
                decision = _test_execution_decision(rollup)
            else:
                decision = _GradedDecision(
                    state=ValidatorState.UNAVAILABLE,
                    code="test_execution_unavailable",
                    reason=(
                        str(rollup.get("execution_reason") or "").strip()
                        or "test execution completion is unavailable for the observed results"
                    ),
                )
            state, code, reason = decision.state, decision.code, decision.reason
            suggestions = () if state is ValidatorState.GREEN else suggestions
    else:
        evidence_integrity_failure = False
    # THE decision — the only one graded, and the only one that leaves here.
    decision = _GradedDecision(state=state, code=code, reason=reason)
    return _ValidatorObservation(
        decision.state,
        reason=decision.reason,
        evidence_refs=_status_refs(status),
        suggestions=suggestions,
        code=decision.code,
        validated_facts={"test.stats": rollup} if rollup is not None else {},
        control_disposition=(
            GateControlDisposition.HARNESS_RECOVERY_REQUIRED
            if evidence_integrity_failure
            else GateControlDisposition.TERMINAL_CLAIMABLE
        ),
        blocker_owner=(BlockerOwner.HARNESS if evidence_integrity_failure else BlockerOwner.NONE),
    )


def _inspect_report(orchestrator, delivery: Mapping | None = None) -> _ValidatorObservation:
    from .report_delivery import verify_report_delivery

    if not delivery:
        return _ValidatorObservation(
            ValidatorState.RED,
            reason="report phase has no current sealed-snapshot delivery",
            suggestions=("Use report(action='generate', status=...) to render the sealed result.",),
            code="report_missing",
        )
    try:
        verify_report_delivery(orchestrator, delivery)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return _ValidatorObservation(
            ValidatorState.RED,
            reason=f"report delivery is unverified: {exc}",
            code="report_delivery_unverified",
            suggestions=("Regenerate the report from the current sealed snapshot.",),
        )
    return _ValidatorObservation(
        ValidatorState.GREEN,
        reason="persisted report bytes match the current sealed snapshot",
        evidence_refs=(delivery["path"],),
        validated_facts={"report.delivery": dict(delivery)},
        code="report_present",
    )
