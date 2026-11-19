"""A forced test action its fresh module-graph proof refuses is never reported as run.

The question that decides to force may be answered from a reused proof; the
action itself is decided by a fresh, full walk made right before it runs. When
that walk no longer passes the candidate, the requirement is decided again from
the fresh proof, exactly as a deciding question that had seen it would have
decided it: usually the bounded survey refresh, which then runs instead. When
the fresh proof leaves nothing to run, nothing runs, and every caller says so
instead of telling the model "The harness executed the required action".
"""

from types import SimpleNamespace

import pytest
from test_gate_one_word_fence import _claim, _gate, _terminal_step
from test_gate_one_word_fence import _engine as _fence_engine
from test_terminal_claim_convergence import _engine as _convergence_engine
from test_terminal_claim_convergence import _rejected_test
from test_test_attempt_policy import _ready_state

from sag.agent import forced_build_graph
from sag.agent.attempt_policy import TestAttemptRequirement as AttemptRequirement
from sag.agent.attempt_policy import TestCandidateResolution as CandidateResolution
from sag.agent.evidence_state import RunEvidenceState
from sag.agent.phase_machine import PhaseMachine, PhaseOutcome
from sag.agent.react_engine import ReActEngine
from sag.agent.react_types import ReActStep, StepType
from sag.agent.tool_orchestration import ToolExecution
from sag.tools.base import ToolResult

EXECUTED = "The harness executed the required action"
NOT_RUN = "The harness did not run the required action"

REQUIREMENT = AttemptRequirement(
    root="/workspace/demo",
    system="gradle",
    required_action={
        "tool": "build",
        "params": {"action": "test", "working_directory": "/workspace/demo"},
    },
)


def _resolution(status):
    available = status == "available"
    return CandidateResolution(
        status=status,
        candidates=(REQUIREMENT,) if available else (),
        project_root="/workspace/demo",
        workspace_root="/workspace",
        primary=REQUIREMENT if available else None,
    )


@pytest.fixture
def fresh(monkeypatch):
    """The fresh proof's answer, settable per test; records every question."""
    state = SimpleNamespace(status="unsafe_coordinates", asked=[])

    def resolve(orchestrator, **kwargs):
        state.asked.append(kwargs)
        return _resolution(state.status)

    monkeypatch.setattr("sag.agent.react_engine.resolve_survey_test_candidates", resolve)
    return state


def _wire(engine, *, unready=True):
    """Give an engine the record set every production engine has, a deciding
    question that says "build", and a recording executor."""
    engine.phase_machine = PhaseMachine(start_phase="test")
    if unready:
        # No test entry: the fresh proof leaves nothing to run.
        engine.run_evidence_state = RunEvidenceState(run_id="refused-forced")
    engine.orchestrator = object()
    engine._build_graph_proofs = forced_build_graph.BuildGraphProofs()
    engine._missing_required_test_attempt = lambda survey=None: REQUIREMENT
    engine._last_test_candidate_resolution = _resolution("available")
    engine.steps = getattr(engine, "steps", None) or []
    engine.tools = getattr(engine, "tools", None) or {}
    engine.current_iteration = getattr(engine, "current_iteration", 7)
    engine._get_timestamp = lambda: "2026-11-19T00:00:00Z"
    engine.successful_states = getattr(engine, "successful_states", None) or {}
    engine.executed = []
    engine.events = []
    engine._emit_control_event = lambda kind, payload: engine.events.append(kind)
    engine.control_event_sink = SimpleNamespace(sequence=0)

    def execute(call):
        engine.executed.append(call)
        result = ToolResult.completed_success(output="analyzed", metadata={})
        return ToolExecution(
            call=call,
            result=result,
            status="success",
            raw_params=call.raw_params,
            validated_params=dict(call.raw_params),
            observation_text="analyzed",
            attempted_execution=True,
        )

    engine._execute_tool_call = execute
    engine._mark_forced_test_refusals = lambda execution, requirement: None
    engine._record_execution_bundle = lambda execution, call: (execution.result, "exec-1", [])
    engine._emit_control_tool_result = lambda **kwargs: None
    engine._apply_tool_execution_loop_effects = lambda execution: None

    def add_observation_step(observation):
        step = ReActStep(
            step_type=StepType.OBSERVATION,
            content=observation,
            timestamp="2026-11-19T00:00:00Z",
        )
        engine.steps.append(step)
        return step

    engine._add_observation_step = add_observation_step
    return engine


def _guidance_texts(engine):
    texts = [step.content for step in engine.steps if step.step_type is StepType.SYSTEM_GUIDANCE]
    texts += [text for _, text in getattr(engine, "guidance", [])]
    return texts


def _floor_engine():
    engine = ReActEngine.__new__(ReActEngine)
    engine.config = SimpleNamespace(max_iterations=150, phase_min_floors={}, verbose=False)
    engine._run_max_iterations = 150
    _wire(engine)
    _, reserved, _ = engine._phase_budget_numbers("test")
    engine.current_iteration = 150 - reserved - 1  # within two turns of the floor
    return engine


def test_the_floor_says_a_refused_action_did_not_run_and_corrects_itself_when_it_runs(fresh):
    engine = _floor_engine()

    assert engine._enforce_phase_floors() is False

    assert fresh.asked == [{"proofs": engine._build_graph_proofs, "fresh": True}]
    assert engine.executed == []
    assert engine.events == []
    [said] = _guidance_texts(engine)
    assert NOT_RUN in said and EXECUTED not in said
    assert "unsafe_coordinates" in said

    # The next turn the candidate passes again: the action runs, and the floor
    # says so even though the requirement's own text did not change.
    fresh.status = "available"
    assert engine._enforce_phase_floors() is False

    assert [call.name for call in engine.executed] == ["build"]
    assert EXECUTED in _guidance_texts(engine)[-1]


def test_a_refused_build_becomes_the_survey_refresh_when_the_fresh_proof_asks_for_it(fresh):
    """Before the reuse, the one deciding walk would have seen the unprovable
    graph and required `project(action='analyze')`; it still does."""
    engine = _floor_engine()
    engine.run_evidence_state = _ready_state()

    assert engine._enforce_phase_floors() is False

    assert [(call.name, call.raw_params) for call in engine.executed] == [
        ("project", {"action": "analyze"})
    ]
    assert engine.events[0] == "forced_action"
    [said] = _guidance_texts(engine)
    assert said.endswith(f"{EXECUTED}: project(action='analyze')")


def test_terminal_metadata_says_a_refused_action_did_not_run(tmp_path, fresh):
    engine = _wire(_fence_engine(tmp_path, start_phase="test"))
    engine._cap_unresolved_test_gate = lambda claim, gate, **_: gate
    claim = _claim(PhaseOutcome.SUCCESS, phase="test")
    delivered = _gate(PhaseOutcome.SUCCESS, claim=claim)

    assert engine._handle_phase_signals([_terminal_step(claim, delivered)]) is None

    assert engine.executed == []
    assert engine.phase_machine.current_phase == "test"
    said = [text for text in _guidance_texts(engine) if "TEST_ATTEMPT_REQUIRED" in text]
    assert len(said) == 1
    assert NOT_RUN in said[0] and EXECUTED not in said[0]


def test_the_loop_close_says_a_refused_action_did_not_run(fresh):
    engine = ReActEngine.__new__(ReActEngine)
    _wire(engine)
    engine.guidance = []
    engine._add_system_guidance = lambda text, priority=0: engine.guidance.append((priority, text))
    execution = SimpleNamespace(
        result=ToolResult.completed_failure(output="refused", error="refused"),
    )

    assert engine._close_phase_for_loop(SimpleNamespace(failure_ref=None), execution) is False

    assert engine.executed == []
    [said] = _guidance_texts(engine)
    assert said.startswith("TEST_ATTEMPT_REQUIRED: repeated pre-execution failures")
    assert NOT_RUN in said and EXECUTED not in said


def test_the_no_tool_correction_says_a_refused_action_did_not_run_and_may_try_again(fresh):
    engine = ReActEngine.__new__(ReActEngine)
    _wire(engine)
    engine.orchestrator = None
    engine._pending_repair_context = None
    engine._no_tool_corrected_states = set()
    engine._no_tool_floor_attempts = set()

    first, _ = engine._no_tool_continuation()
    assert NOT_RUN not in first
    text, stop = engine._no_tool_continuation()

    assert stop is False
    assert engine.executed == []
    assert NOT_RUN in text and "attempted" not in text
    # Nothing ran, so the once-per-action guard was not spent.
    assert engine._no_tool_floor_attempts == set()

    fresh.status = "available"
    text, stop = engine._no_tool_continuation()
    assert stop is False
    assert [call.name for call in engine.executed] == ["build"]
    assert "attempted the required test-floor action" in text


def test_the_no_op_convergence_keeps_the_phase_open_when_the_action_did_not_run(fresh):
    engine = _convergence_engine()
    engine.phase_machine = PhaseMachine(start_phase="test")
    prepared = None
    for _ in range(3):
        prepared = engine._prepare_rejected_completion(_rejected_test())
    claim, gate, _, decision = prepared
    _wire(engine)
    recorded = {}
    engine._emit_control_gate = lambda honest_claim, honest_gate, **_k: recorded.update(
        gate=honest_gate
    )
    engine._record_gate_facts = lambda phase, honest_gate: None
    engine._apply_phase_decision = lambda record, route: recorded.update(record=record)

    assert engine._close_phase_for_agent_no_progress(claim, gate, decision) is False

    assert engine.executed == []
    assert "record" not in recorded
    said = [text for text in _guidance_texts(engine) if "TEST_ATTEMPT_REQUIRED" in text]
    assert len(said) == 1
    assert NOT_RUN in said[0] and EXECUTED not in said[0]


BUILD_TEXT = REQUIREMENT.action_text()
ANALYZE_TEXT = "project(action='analyze')"


def _converged_engine(*, unready):
    """An engine at its third no-op test claim, wired to record a close."""
    engine = _convergence_engine()
    engine.phase_machine = PhaseMachine(start_phase="test")
    prepared = None
    for _ in range(3):
        prepared = engine._prepare_rejected_completion(_rejected_test())
    _wire(engine, unready=unready)
    # This engine has no tool registry; the forced action is taken as given.
    engine._canonicalize_tool_action = lambda tool, params: (tool, dict(params))
    if not unready:
        engine.run_evidence_state = _ready_state()
    recorded = {}
    engine._emit_control_gate = lambda honest_claim, honest_gate, **_k: recorded.update(
        gate=honest_gate
    )
    engine._record_gate_facts = lambda phase, honest_gate: None
    engine._apply_phase_decision = lambda record, route: recorded.update(record=record)
    claim, gate, _, decision = prepared
    return engine, recorded, (claim, gate, decision)


@pytest.mark.parametrize("first", ["refused", "survey_refresh"])
def test_the_next_no_op_convergence_forces_the_build_that_did_not_run(fresh, first):
    """Whatever the first convergence ran instead of the build, the build is
    still owed: when the tree proves again, the next convergence runs it and
    does not close the phase as no progress."""
    engine, recorded, args = _converged_engine(unready=(first == "refused"))

    assert engine._close_phase_for_agent_no_progress(*args) is False
    ran_first = [call.name for call in engine.executed]
    assert ran_first == ([] if first == "refused" else ["project"])
    said = [text for text in _guidance_texts(engine) if "TEST_ATTEMPT_REQUIRED" in text]
    assert len(said) == 1
    if first == "survey_refresh":
        # The model is told what ran, not that the build is about to.
        assert f"{EXECUTED}: {ANALYZE_TEXT}" in said[0]
        assert BUILD_TEXT not in said[0]

    fresh.status = "available"
    assert engine._close_phase_for_agent_no_progress(*args) is False

    assert [call.name for call in engine.executed] == ran_first + ["build"]
    assert "record" not in recorded
    assert engine.phase_machine.current_phase == "test"


def test_the_no_tool_correction_after_a_survey_refresh_names_it_and_still_forces_the_build(
    fresh,
):
    engine = ReActEngine.__new__(ReActEngine)
    _wire(engine, unready=False)
    engine.run_evidence_state = _ready_state()
    engine.orchestrator = None
    engine._pending_repair_context = None
    engine._no_tool_corrected_states = set()
    engine._no_tool_floor_attempts = set()

    engine._no_tool_continuation()
    text, stop = engine._no_tool_continuation()

    assert stop is False
    assert [call.name for call in engine.executed] == ["project"]
    assert ANALYZE_TEXT in text and BUILD_TEXT not in text
    # Only the action that ran spent its once-per-action guard.
    assert engine._no_tool_floor_attempts == {("test-1", ANALYZE_TEXT)}

    fresh.status = "available"
    text, stop = engine._no_tool_continuation()

    assert stop is False
    assert [call.name for call in engine.executed] == ["project", "build"]
    assert BUILD_TEXT in text
