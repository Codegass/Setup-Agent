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
    orchestrator._dispatch_project_user = lambda as_project_user: (
        "builder" if as_project_user else None
    )
    orchestrator._with_project_user_identity = lambda environment, user: environment
    build_argv = orchestrator._isolated_exec_argv
    # This host has no setpriv: the argv is built as for root, everything
    # before it (the environment and whether a reading is reused) as for the
    # project user.
    orchestrator._isolated_exec_argv = lambda command, **kwargs: build_argv(
        command, **{**kwargs, "project_user": None}
    )
    with overlay_stretch(orchestrator):
        first = orchestrator.execute_command("echo one", as_project_user=True)
        second = orchestrator.execute_command("echo two", as_project_user=True)
    assert (first["output"], second["output"]) == ("one", "two")
    assert overlay_reads(container) == 2
    assert sum("__SAG_OVERLAY_CHANGED_" in c for c in container.commands) == 0


def test_a_decision_read_of_the_overlay_never_uses_a_held_reading(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        container.commands.clear()
        EnvOverlayStore(orchestrator).inspect()
        EnvOverlayStore(orchestrator).active_candidate("java")
    assert overlay_reads(container) == 2


def _project_commands(container):
    return [c for c in container.commands if "env_overlay.json; then printf" not in c]


@pytest.mark.parametrize("overlay", ["absent", "present"])
def test_where_the_checker_cannot_run_a_stretch_costs_at_most_one_command_more(
    tmp_path, overlay
):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    if overlay == "present":
        _register_java(orchestrator, workspace)
    container.commands.clear()
    without = _run_all(orchestrator) + _run_all(orchestrator)
    commands_without = len(container.commands)

    container.checker = str(tmp_path / "no-such-sha256sum")
    container.commands.clear()
    with overlay_stretch(orchestrator):
        within = _run_all(orchestrator) + _run_all(orchestrator)
    commands_within = len(container.commands)
    # A later stretch on the same container does not try again.
    container.commands.clear()
    with overlay_stretch(orchestrator):
        later = _run_all(orchestrator)

    assert within == without and later == without[: len(COMMANDS)]
    # At most one command stopped by a check that could not run; after it,
    # every command reads the file itself, as without a stretch.
    assert commands_within <= commands_without + 1
    if overlay == "present":
        assert sum("__SAG_OVERLAY_CHANGED_" in c for c in container.commands) == 0
        assert overlay_reads(container) == len(COMMANDS)
    else:
        # No file: the check is the shell's own `test -f`, which always runs.
        assert overlay_reads(container) == 1


@pytest.mark.parametrize("capture_stderr", [True, False])
def test_a_file_gone_between_the_checks_two_steps_reads_again_and_runs(tmp_path, capture_stderr):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _register_java(orchestrator, workspace)
    probe = "test -d /workspace/jdk && echo EXISTS"
    expected = _shape(orchestrator.execute_command(probe))
    real = container.exec_run
    overlay = "/workspace/.setup_agent/env_overlay.json"

    def racing(exec_command, **kwargs):
        command = exec_command[-1]
        if "__SAG_OVERLAY_CHANGED_" in command:
            # `test -f` still sees the file; the redirect that follows finds
            # it gone, and the shell says so on stderr.
            command = command.replace(f"< {overlay}", "< /workspace/.setup_agent/gone.json", 1)
            assert "gone.json" in command
            exec_command = [*exec_command[:-1], command]
        return real(exec_command, **kwargs)

    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        container.exec_run = racing
        result = orchestrator.execute_command(probe, capture_stderr=capture_stderr)
    assert sum("gone.json" in c for c in container.commands) == 1
    assert _shape(result) == expected
    assert result["output"] == "EXISTS"


def test_a_stop_is_told_from_stdout_whatever_else_reached_stderr(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _register_java(orchestrator, workspace)
    probe = "test -d /workspace/jdk && echo EXISTS"
    expected = _shape(orchestrator.execute_command(probe))

    def warn(command, stdout, stderr, code):
        # A shell that warns on every start, before anything of the command.
        return stdout, b"bash: warning: setlocale: LC_ALL: cannot change locale\n" + stderr, code

    with overlay_stretch(orchestrator):
        orchestrator.execute_command("true")
        (workspace / ".setup_agent" / "env_overlay.json").write_text('{"tools": {}}\n')
        container.rewrite = warn
        container.commands.clear()
        result = orchestrator.execute_command(probe)
    container.rewrite = None
    assert sum("__SAG_OVERLAY_CHANGED_" in c for c in container.commands) == 1
    # Not the stop's text as a failed command: the file was read again and
    # its foreign bytes refused, exactly as without a stretch.
    assert "__SAG_OVERLAY_CHANGED_" not in (result.get("output") or "")
    assert result["exit_code"] != 86
    assert expected["output"] == "EXISTS"


def _counting_ends(monkeypatch):
    ends = []
    real = env_overlay.end_overlay_stretches

    def counting():
        ends.append("end")
        real()

    monkeypatch.setattr(env_overlay, "end_overlay_stretches", counting)
    return ends


@pytest.mark.parametrize("event", ["start", "poll", "collect"])
def test_a_job_event_ends_the_reading_before_and_after_it(tmp_path, monkeypatch, event):
    orchestrator, _container, _workspace = local_orchestrator(tmp_path)
    ends = _counting_ends(monkeypatch)
    inner = {
        "start": "_execute_command_detached_once",
        "poll": "_poll_detached_command_once",
        "collect": "_collect_detached_result_once",
    }[event]
    monkeypatch.setattr(orchestrator, inner, lambda *a, **k: ends.append(event) or {})
    call = {
        "start": lambda: orchestrator.execute_command_detached("true"),
        "poll": lambda: orchestrator.poll_detached_command({}),
        "collect": lambda: orchestrator.collect_detached_result({}, {}),
    }[event]
    call()
    assert ends == ["end", event, "end"]

    def raising(*a, **k):
        ends.append(event)
        raise RuntimeError("inside")

    monkeypatch.setattr(orchestrator, inner, raising)
    ends.clear()
    with pytest.raises(RuntimeError):
        call()
    assert ends == ["end", event, "end"]


def test_sags_own_write_and_bootstrap_each_end_the_reading(tmp_path, monkeypatch):
    orchestrator, _container, _workspace = local_orchestrator(tmp_path)
    store = EnvOverlayStore(orchestrator)
    ends = _counting_ends(monkeypatch)
    monkeypatch.setattr(store, "_write_overlay_once", lambda overlay: ends.append("write") or {})
    store._write_overlay({})
    assert ends == ["write", "end"]

    def failing(overlay):
        ends.append("write")
        raise RuntimeError("write failed")

    monkeypatch.setattr(store, "_write_overlay_once", failing)
    ends.clear()
    with pytest.raises(RuntimeError):
        store._write_overlay({})
    assert ends == ["write", "end"]

    (_workspace / ".setup_agent" / "env_overlay.json").write_text('{"foreign": true}\n')
    monkeypatch.setattr(
        store, "_bootstrap_replace", lambda payload, previous: ends.append("bootstrap") or "reset"
    )
    ends.clear()
    assert store.bootstrap_current_run() == "reset"
    assert ends == ["bootstrap", "end"]


# --- the places that own a stretch --------------------------------------------


class _RecordingOrchestrator:
    """Answers every command with a failure and notes whether a stretch was open."""

    def __init__(self):
        self.open = []

    def execute_command(self, command, **kwargs):
        from sag.runtime.overlay_stretch import _open

        self.open.append(_open(self) is not None)
        return {"success": False, "exit_code": 1, "output": "", "stdout": "", "stderr": ""}

    def execute_control_command(self, command, **kwargs):
        return self.execute_command(command, **kwargs)


def _owners():
    from sag.agent.physical_validator import PhysicalValidator
    from sag.tools.internal.project_analyzer import ProjectAnalyzerTool
    from sag.tools.report_tool import ReportTool

    return {
        "validate_build_status": lambda o: PhysicalValidator(o).validate_build_status("proj"),
        "validate_test_status": lambda o: PhysicalValidator(o).validate_test_status("proj"),
        "validate_project_analysis_status": lambda o: PhysicalValidator(
            o
        ).validate_project_analysis_status("proj"),
        "survey": lambda o: ProjectAnalyzerTool(docker_orchestrator=o).execute(
            project_path="/workspace/proj"
        ),
        "report": lambda o: ReportTool(docker_orchestrator=o).execute(),
    }


@pytest.mark.parametrize("owner", sorted(_owners()))
def test_each_marked_owner_runs_its_commands_inside_one_stretch(owner):
    orchestrator = _RecordingOrchestrator()
    try:
        _owners()[owner](orchestrator)
    except Exception:
        pass
    assert orchestrator.open and all(orchestrator.open)


def test_the_graph_walk_and_a_toolchain_resolution_each_run_inside_a_stretch(monkeypatch):
    from sag.agent import forced_build_graph
    from sag.runtime.overlay_stretch import _open
    from sag.tools.internal.toolchain_manager import ToolchainManager, ToolchainSpec

    orchestrator = _RecordingOrchestrator()
    seen = []
    monkeypatch.setattr(
        forced_build_graph,
        "verify_forced_candidate_build_graph",
        lambda o, **kwargs: seen.append(_open(o) is not None) or None,
    )
    try:
        forced_build_graph.BuildGraphProofs().prove(
            orchestrator,
            project_root="/workspace/proj",
            candidate_root="/workspace/proj",
            system="maven",
        )
    except Exception:
        pass
    assert seen == [True]

    manager = ToolchainManager(orchestrator)
    monkeypatch.setattr(manager, "_env_overlay_snapshot", lambda: None)
    manager.resolve(ToolchainSpec(name="maven", executable="mvn", prefer_wrapper=False))
    assert orchestrator.open and all(orchestrator.open)


@pytest.mark.parametrize(
    "owner", ["validate_build_status", "validate_test_status", "validate_project_analysis_status"]
)
def test_a_phase_close_gives_the_same_verdict_on_one_overlay_read(tmp_path, monkeypatch, owner):
    import test_batched_container_reads as trees
    from sag.agent.physical_validator import PhysicalValidator
    from sag.runtime import overlay_stretch as stretches

    def run(reuse):
        orchestrator, container, workspace = local_orchestrator(tmp_path / str(reuse))
        trees._modules(workspace)
        validator = PhysicalValidator(docker_orchestrator=orchestrator, project_path="/workspace")
        with monkeypatch.context() as patch:
            if not reuse:
                patch.setattr(stretches, "hold_reading", lambda *a, **k: None)
            result = getattr(validator, owner)("proj")
        return result, overlay_reads(container), len(container.commands)

    without, reads_without, _ = run(False)
    within, reads_within, commands = run(True)

    def stable(result):
        return {k: v for k, v in result.items() if "time" not in k and k != "timestamp"}

    assert stable(within) == stable(without)
    assert reads_within == 1 < reads_without
