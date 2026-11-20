"""The environment overlay is read once per stretch in which nothing can change it.

Every project command derives its environment from the overlay file, and read
it from the container first: 8,245 of the six recorded attempts' commands were
that read. Inside a stretch the harness owns, the file is read once; every
later command in the stretch checks inside the container that the file still
holds the same bytes, and runs exactly as it would have without the stretch.
"""

import pytest

from local_docker_shell import local_orchestrator, overlay_reads

from sag.agent.react_engine import ReActEngine
from sag.runtime import env_overlay
from sag.runtime.env_overlay import EnvOverlayStore
from sag.runtime.overlay_stretch import end_overlay_stretches, overlay_stretch

COMMANDS = [
    "echo one",
    "printf 'two\\n'; exit 3",
    "test -d /workspace/missing && echo EXISTS",
    'case ":$PATH:" in *"/jdk/bin:"*) echo has-jdk;; *) echo no-jdk;; esac',
    "echo err >&2; echo out",
]


def _shape(result):
    return {key: result.get(key) for key in ("success", "exit_code", "output", "stdout", "stderr")}


def _run_all(orchestrator):
    return [_shape(orchestrator.execute_command(command)) for command in COMMANDS]


def _register_java(orchestrator, workspace):
    java = workspace / "jdk" / "bin" / "java"
    java.parent.mkdir(parents=True)
    java.write_text("#!/bin/sh\n")
    java.chmod(0o755)
    EnvOverlayStore(orchestrator).register(
        "java", "/workspace/jdk/bin/java", version="17", activate=True
    )


@pytest.mark.parametrize("overlay", ["absent", "present"])
def test_a_stretch_reads_the_overlay_once_and_every_answer_is_the_same(tmp_path, overlay):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    if overlay == "present":
        _register_java(orchestrator, workspace)
    without = _run_all(orchestrator)
    reads_without = overlay_reads(container)

    container.commands.clear()
    with overlay_stretch(orchestrator):
        within = _run_all(orchestrator)

    assert within == without
    assert reads_without >= len(COMMANDS)
    assert overlay_reads(container) == 1
    if overlay == "present":
        assert without[3]["output"] == "has-jdk"


def test_a_reading_is_never_reused_across_two_stretches(tmp_path):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)
    for _ in range(2):
        with overlay_stretch(orchestrator):
            orchestrator.execute_command("true")
            orchestrator.execute_command("true")
    assert overlay_reads(container) == 2


def test_an_overlay_written_by_something_else_between_two_stretches_is_seen(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        assert orchestrator.execute_command("echo first")["success"] is True
    (workspace / ".setup_agent" / "env_overlay.json").write_text('{"tools": {}, "version": 1}')
    with overlay_stretch(orchestrator):
        result = orchestrator.execute_command("echo second")
    assert result["dispatch_status"] == "environment_overlay_unavailable"


@pytest.mark.parametrize("overlay", ["absent", "present"])
def test_a_write_by_something_else_inside_a_stretch_is_seen_by_the_next_command(
    tmp_path, overlay
):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    if overlay == "present":
        _register_java(orchestrator, workspace)
    target = workspace / ".setup_agent" / "env_overlay.json"
    with overlay_stretch(orchestrator):
        assert orchestrator.execute_command("echo before")["success"] is True
        # A process the model left running rewrites the file: no event SAG sees.
        target.write_text('{"tools": {}, "version": 1}\n')
        container.commands.clear()
        within = _shape(orchestrator.execute_command("echo after"))
        # The guarded command stopped before running and the file was read
        # again; the host check then refused the foreign bytes, as it would
        # have without the stretch.
        assert overlay_reads(container) == 1
        # Only the guarded attempt reached the container: the fresh read's host
        # check refused the foreign bytes before the second could run.
        guarded = [c for c in container.commands if "echo after" in c]
        assert len(guarded) == 1 and "__SAG_OVERLAY_CHANGED_" in guarded[0]
    without = _shape(orchestrator.execute_command("echo after"))

    assert within == without
    assert within["exit_code"] == -1


def test_sags_own_overlay_write_ends_the_reading(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        _register_java(orchestrator, workspace)
        container.commands.clear()
        first = orchestrator.execute_command(COMMANDS[3])
        orchestrator.execute_command("true")
    assert first["output"] == "has-jdk"
    assert overlay_reads(container) == 1


def _reads_after(orchestrator, container, event):
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        event()
        container.commands.clear()
        orchestrator.execute_command("true")
        orchestrator.execute_command("true")
    return overlay_reads(container)


def test_each_event_that_may_change_the_overlay_ends_the_reading(tmp_path):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)

    def broken(call):
        try:
            call()
        except Exception:
            pass

    events = {
        "job start": lambda: broken(lambda: orchestrator.execute_command_detached("true")),
        "job poll": lambda: broken(lambda: orchestrator.poll_detached_command({})),
        "job end": lambda: broken(lambda: orchestrator.collect_detached_result({}, {})),
        "explicit end": end_overlay_stretches,
    }
    for name, event in events.items():
        assert _reads_after(orchestrator, container, event) == 1, name
    assert _reads_after(orchestrator, container, lambda: None) == 0


def test_the_models_tool_call_ends_the_reading_when_it_starts_and_ends(tmp_path, monkeypatch):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)
    ends = []
    real = env_overlay.end_overlay_stretches
    monkeypatch.setattr(env_overlay, "end_overlay_stretches", lambda: (ends.append(1), real()))

    class Engine:
        def _execute_tool_call_once(self, call):
            ends.append("call")
            return "done"

    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        assert ReActEngine._execute_tool_call(Engine(), object()) == "done"
        container.commands.clear()
        orchestrator.execute_command("true")
    assert ends == [1, "call", 1]
    assert overlay_reads(container) == 1


def test_an_error_inside_a_stretch_ends_its_reading(tmp_path):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        with pytest.raises(RuntimeError):
            with overlay_stretch(orchestrator):
                raise RuntimeError("inside")
        container.commands.clear()
        orchestrator.execute_command("true")
    assert overlay_reads(container) == 1


def test_a_failed_dispatch_inside_a_stretch_ends_its_reading(tmp_path):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        exec_run = container.exec_run
        container.exec_run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("docker"))
        assert orchestrator.execute_command("true")["exit_code"] == -1
        container.exec_run = exec_run
        container.commands.clear()
        orchestrator.execute_command("true")
    assert overlay_reads(container) == 1


def test_a_changed_file_inside_a_stretch_whose_new_bytes_are_authorized_runs_the_command(
    tmp_path, monkeypatch
):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        assert orchestrator.execute_command(COMMANDS[3])["output"] == "no-jdk"
        # A write the stretch is not told about (the event is switched off):
        # the held bytes no longer pass the host check, so the file is read
        # again before anything is dispatched, and the command runs under the
        # new overlay.
        with monkeypatch.context() as patch:
            patch.setattr(env_overlay, "end_overlay_stretches", lambda: None)
            _register_java(orchestrator, workspace)
        container.commands.clear()
        after = orchestrator.execute_command(COMMANDS[3])
    assert after["output"] == "has-jdk"
    assert overlay_reads(container) == 1
    assert sum("__SAG_OVERLAY_CHANGED_" in c for c in container.commands) == 0


def test_a_command_as_the_project_user_never_reuses_a_reading(tmp_path):
    orchestrator, container, _workspace = local_orchestrator(tmp_path)
    reads = []

    def environment(environment=None, *, reading=None):
        reads.append(reading)
        return orchestrator._control_exec_environment()

    orchestrator._default_exec_environment = environment
    orchestrator._dispatch_project_user = lambda as_project_user: "builder" if as_project_user else None
    with overlay_stretch(orchestrator):
        orchestrator._exec_environment_with_reading(None, None)
    assert reads == [None]


def test_a_decision_read_of_the_overlay_never_uses_a_held_reading(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        container.commands.clear()
        EnvOverlayStore(orchestrator).inspect()
        EnvOverlayStore(orchestrator).active_candidate("java")
    assert overlay_reads(container) == 2
