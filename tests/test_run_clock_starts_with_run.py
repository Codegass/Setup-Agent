"""SAG's clock starts when the run starts.

The wall-clock cap was counted from the engine loop, which begins after the
survey. On iotdb the harness started SAG at 00:13:30 and SAG's clock at
00:24:11, so SAG's hold deadline fell 41 s after the harness's limit. The cap
now counts from the run command's own start, and the survey is inside it.
"""

import time
from types import SimpleNamespace

import pytest
from test_agent_run_assembly import assembled_agent, prepare_setup  # noqa: F401
from test_barrier_wait_events import _recording_engine
from test_cli_project_exit_codes import RecordingSetupAgent, _invoke_run, invoke_project
from test_pre_close_wait import WaitingContainer
from test_pre_close_wait import _obligation as waiting_obligation

from sag.agent.job_obligations import write_obligation

from sag.agent import agent as agent_module
from sag.agent.react_engine import ReActEngine

CAP = 7200
RESERVE = 600


class _Reached(Exception):
    pass


def _loop_engine():
    engine = ReActEngine.__new__(ReActEngine)
    engine.config = SimpleNamespace(max_wall_clock_seconds=CAP, max_iterations=5)
    engine.max_iterations = 5
    engine.phase_machine = None
    engine.orchestrator = None
    engine.repository_url = None
    engine.repository_ref = None
    engine.agent_logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    engine.orchestrator = SimpleNamespace()
    engine.prompt_builder = SimpleNamespace(build_initial_system_prompt=lambda **kwargs: "system")
    engine._reset_advisor_run_state = lambda: None
    engine._begin_detached_run_scope = lambda: None
    engine._export_token_usage_csv = lambda: None
    engine.drained = []

    def drain():
        # The first step after the cap check: reaching it means the loop
        # believed it still had time.
        engine.drained.append(time.time())
        raise _Reached()

    engine._drain_job_barrier = drain
    return engine


def test_the_cap_counts_from_the_run_command_not_from_the_engine_loop():
    engine = _loop_engine()
    engine._command_started_at = time.time() - CAP - 1

    assert engine._run_native_loop("go", completion_mode="legacy") is False

    assert engine.drained == []


@pytest.mark.parametrize("survey_seconds", [600, 0])
def test_the_hold_deadline_and_the_barrier_remaining_move_with_the_run_start(survey_seconds):
    started = time.time() - survey_seconds
    engine = _loop_engine()
    engine._command_started_at = started
    reference = _loop_engine()

    before = time.time()
    engine._run_native_loop("go", completion_mode="legacy")
    reference._run_native_loop("go", completion_mode="legacy")
    after = time.time()

    assert engine._run_started_at == started
    assert engine._hold_deadline() == pytest.approx(started + CAP - RESERVE)
    # The engine that was given no run start counts from its own loop, as
    # before; with a 600 s survey the deadline moves exactly 600 s earlier.
    assert before <= reference._run_started_at <= after
    shift = reference._hold_deadline() - engine._hold_deadline()
    assert shift == pytest.approx(survey_seconds, abs=after - before + 0.01)
    # The dispatch hold reads the same deadline through the provider the loop
    # installed on the orchestrator.
    assert engine.orchestrator.hold_deadline_provider() == pytest.approx(started + CAP - RESERVE)
    # The barrier's own row, at one and the same instant for both engines.
    now = time.time()
    remaining, reference_remaining = _barrier_remaining((engine, reference), now)
    assert remaining == pytest.approx(int(started + CAP - RESERVE - now), abs=1)
    assert reference_remaining - remaining == pytest.approx(survey_seconds, abs=1)


class _Waited(Exception):
    pass


def _barrier_remaining(clocked_engines, now):
    """The `remaining_seconds` of the barrier's first wait row, once on each
    engine's clock, at one and the same instant, for one running job."""
    container = WaitingContainer(polls_until_exit=10_000)
    write_obligation(container.execute_command, waiting_obligation())
    rows = []
    for clocked in clocked_engines:
        engine, events = _recording_engine(container)
        engine._OBLIGATION_POLL_SECONDS = 30
        engine._run_started_at = clocked._run_started_at
        engine._wall_clock_cap = clocked._wall_clock_cap

        def stop(_seconds):
            raise _Waited()

        with pytest.raises(_Waited):
            engine._drain_job_barrier(now=lambda: now, sleep=stop)
        [wait] = [payload for kind, payload in events if kind == "job_barrier_wait"]
        rows.append(wait["remaining_seconds"])
    return rows


def test_a_run_start_in_the_future_is_never_used():
    engine = _loop_engine()
    engine._command_started_at = time.time() + 3600

    before = time.time()
    engine._run_native_loop("go", completion_mode="legacy")

    assert before <= engine._run_started_at <= time.time()


def test_the_project_command_hands_its_own_start_to_the_agent(monkeypatch, tmp_path):
    RecordingSetupAgent.calls = []
    before = time.time()

    result = invoke_project(monkeypatch, tmp_path, RecordingSetupAgent)

    assert result.exit_code == 0, result.output
    started = RecordingSetupAgent.calls[-1]["run_started_at"]
    assert before <= started <= time.time()


def test_the_agent_hands_the_run_start_to_the_engine():
    agent = agent_module.SetupAgent.__new__(agent_module.SetupAgent)
    agent._command_started_at = 1234.5
    engine = ReActEngine.__new__(ReActEngine)

    agent._hand_run_start_to_engine(engine)

    assert engine._command_started_at == 1234.5


@pytest.mark.parametrize("method", ["setup_project", "run_task", "continue_project"])
def test_every_command_hands_its_own_start_to_the_command_begin(monkeypatch, method):
    agent = agent_module.SetupAgent.__new__(agent_module.SetupAgent)
    recorded = []

    def stop(*args, **kwargs):
        recorded.append(kwargs.get("run_started_at"))
        raise _Reached()

    monkeypatch.setattr(agent, "_begin_command", stop, raising=False)
    monkeypatch.setattr(
        agent_module,
        "create_command_logger",
        lambda *args: (SimpleNamespace(info=lambda *a, **k: None), "logger-id"),
    )
    arguments = {
        "setup_project": dict(project_url="u", project_name="p", goal="g", run_started_at=99.0),
        "run_task": dict(project_name="p", task_description="t", run_started_at=99.0),
        "continue_project": dict(project_name="p", run_started_at=99.0),
    }[method]

    with pytest.raises(_Reached):
        getattr(agent, method)(**arguments)

    assert recorded == [99.0]


def test_the_command_begin_keeps_the_given_start_or_takes_its_own(monkeypatch):
    agent = agent_module.SetupAgent.__new__(agent_module.SetupAgent)
    agent.orchestrator = None
    agent.evidence_publication_authority = None
    monkeypatch.setattr(agent, "_clear_command_state", lambda: None, raising=False)
    monkeypatch.setattr(agent_module, "install_evidence_publication_authority", lambda *a, **k: None)

    agent._begin_command("setup", "p", "logger-id", run_started_at=99.0)
    assert agent._command_started_at == 99.0

    before = time.time()
    agent._begin_command("continue", "p", "logger-id")
    assert before <= agent._command_started_at <= time.time()


def test_the_run_command_hands_its_own_start_to_the_agent(monkeypatch, tmp_path):
    calls = []
    before = time.time()

    result = _invoke_run(monkeypatch, tmp_path, finished=True, calls=calls)

    assert result.exit_code == 0, result.output
    started = calls[-1]["run_started_at"]
    assert before <= started <= time.time()


def test_the_assembled_engine_carries_the_command_start(assembled_agent):  # noqa: F811
    """The production assembly, not the hand-over alone: an engine built for a
    command counts from that command's start."""
    assembled_agent._command_started_at = 1234.5

    prepare_setup(assembled_agent, "clock-run")

    assert assembled_agent.react_engine._command_started_at == 1234.5
