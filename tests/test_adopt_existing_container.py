"""`sag project` can adopt a running container it did not create.

In the repo-only benchmark the framework builds the container and the
checkout. With `adopt_existing_container` on, SAG works inside that container
and touches nothing else: no create, pull, build, start, stop or remove, no
volume or network. The only Docker calls are inspect of this one container,
exec create/start/inspect in it, archive get/put on it, and ping/version.

The fake Docker client below records every call SAG makes against it, under
the name of the Docker API operation it stands for. Anything it does not
model is recorded as `unexpected:<name>`, so a new call cannot slip past the
pinned set unseen.
"""

import base64
import hashlib
import io
import json
import re
import shlex
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from docker.errors import APIError, NotFound
from rich.console import Console

import sag.config as config_module
import sag.config.logger as logger_module
import sag.main as main_module
from sag.config import get_session_logger
from sag.agent.agent import SetupAgent
from sag.agent.task_provisioning import ProvisionAction, assess_provision_result
from sag.agent.verdict_finalizer import ReportDeliveryStatus, RunTermination, RunTerminationStatus
from sag.config.settings import Config
from sag.docker_orch import orch as orch_module
from sag.docker_orch.orch import DockerOrchestrator
from sag.tools.internal.project_setup_tool import ProjectSetupTool

REPO_URL = "https://github.com/apache/commons-cli.git"
CONTAINER = "sag-commons-cli"
IMAGE_ID = "sha256:" + "a" * 64
COMMIT = "0123456789abcdef0123456789abcdef01234567"

# What the framework lets through for the adopted container.
ALLOWED_DOCKER_CALLS = {
    "ping",
    "version",
    "container_inspect",
    "container_list",
    "exec_create",
    "exec_start",
    "exec_inspect",
    "archive_get",
    "archive_put",
}

# What the adopted path below actually makes, pinned: a call added to the
# path changes this set and fails the test, so it is looked at on purpose.
PINNED_ADOPTED_CALLS = {
    "ping",
    "version",
    "container_inspect",
    "exec_create",
    "exec_start",
    "exec_inspect",
    "archive_get",
}

FORBIDDEN = {
    "container_create",
    "container_start",
    "container_stop",
    "container_restart",
    "container_kill",
    "container_remove",
    "container_stats",
    "container_commit",
    "image_inspect",
    "image_pull",
    "image_build",
    "volume_create",
    "volume_inspect",
    "network_create",
}


# --- a recording fake of the Docker SDK ------------------------------------


class Recorder:
    def __init__(self):
        self.calls = []
        # The environment and container of every exec, beside the call list.
        self.exec_environments = []
        self.exec_containers = []

    def __call__(self, name, detail=None):
        self.calls.append((name, detail))

    @property
    def names(self):
        return {name for name, _ in self.calls}


class _Unexpected:
    """Any attribute the fake does not model is a call the test did not foresee."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*args, **kwargs):
            self._record(f"unexpected:{type(self).__name__}.{name}")
            raise AssertionError(f"unmodelled Docker call {type(self).__name__}.{name}")

        return record


class FakeExecResult:
    def __init__(self, exit_code, output):
        self.exit_code = exit_code
        self.output = output


def default_responder(argv):
    """Every exec succeeds with no output unless a test says otherwise."""

    del argv
    return 0, b"", b""


class FakeContainer(_Unexpected):
    def __init__(self, record, status="running", responder=default_responder):
        self._record = record
        self.id = "c" * 64
        self.name = CONTAINER
        self.status = status
        self.responder = responder
        self.attrs = {
            "Id": self.id,
            "Image": IMAGE_ID,
            "State": {"Status": status, "Running": status == "running"},
            "Config": {"Image": "benchfw/sag-repo-only:test", "Labels": {}},
            "Created": "2026-11-12T00:00:00Z",
            "Mounts": [],
        }
        self.ports = {}

    def set_status(self, status):
        self.status = status
        self.attrs["State"] = {"Status": status, "Running": status == "running"}

    # docker-py's Container.exec_run is exec create + exec start + exec inspect.
    def exec_run(self, cmd, **kwargs):
        self._record("exec_create", cmd)
        self._record.exec_environments.append(kwargs.get("environment"))
        self._record.exec_containers.append(self.id)
        self._record("exec_start", None)
        if kwargs.get("detach"):
            return FakeExecResult(None, b"")
        self._record("exec_inspect", None)
        exit_code, out, err = self.responder(cmd)
        if kwargs.get("demux"):
            return FakeExecResult(exit_code, (out, err))
        return FakeExecResult(exit_code, out + err)

    def get_archive(self, path, *args, **kwargs):
        self._record("archive_get", path)
        # A tar of one small file named after the path, as the daemon sends.
        name = path.rstrip("/").rsplit("/", 1)[-1]
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            data = b"{}"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return iter([buffer.getvalue()]), {"name": name}

    def put_archive(self, path, data):
        self._record("archive_put", path)
        return True

    @property
    def image(self):
        self._record("image_inspect", None)
        return SimpleNamespace(id=IMAGE_ID, tags=["benchfw/sag-repo-only:test"])

    def start(self, *args, **kwargs):
        self._record("container_start", None)

    def stop(self, *args, **kwargs):
        self._record("container_stop", None)

    def restart(self, *args, **kwargs):
        self._record("container_restart", None)

    def kill(self, *args, **kwargs):
        self._record("container_kill", None)

    def remove(self, *args, **kwargs):
        self._record("container_remove", None)

    def stats(self, *args, **kwargs):
        self._record("container_stats", None)
        return {}

    def commit(self, *args, **kwargs):
        self._record("container_commit", None)


class FakeContainers(_Unexpected):
    def __init__(self, record, container):
        self._record = record
        self.container = container

    error = None

    def get(self, name):
        self._record("container_inspect", name)
        if self.error is not None:
            raise self.error
        if self.container is None or name != CONTAINER:
            raise NotFound(f"No such container: {name}")
        return self.container

    def list(self, *args, **kwargs):
        self._record("container_list", kwargs)
        return [self.container] if self.container is not None else []

    def create(self, *args, **kwargs):
        self._record("container_create", kwargs)
        raise AssertionError("SAG created a container")

    def run(self, *args, **kwargs):
        self._record("container_create", kwargs)
        raise AssertionError("SAG ran a container")


class FakeImages(_Unexpected):
    def __init__(self, record):
        self._record = record

    def get(self, name):
        self._record("image_inspect", name)
        return SimpleNamespace(id=IMAGE_ID, tags=[name])

    def pull(self, *args, **kwargs):
        self._record("image_pull", args)

    def build(self, *args, **kwargs):
        self._record("image_build", kwargs)


class FakeVolumes(_Unexpected):
    def __init__(self, record):
        self._record = record

    def get(self, name):
        self._record("volume_inspect", name)

    def create(self, *args, **kwargs):
        self._record("volume_create", kwargs)


class FakeNetworks(_Unexpected):
    def __init__(self, record):
        self._record = record

    def create(self, *args, **kwargs):
        self._record("network_create", kwargs)


class FakeAPI(_Unexpected):
    def __init__(self, record, client):
        self._record = record
        self._client = client
        self._execs = {}

    def exec_create(self, container_id, cmd, **kwargs):
        self._record("exec_create", cmd)
        self._record.exec_environments.append(kwargs.get("environment"))
        self._record.exec_containers.append(container_id)
        exec_id = f"{len(self._execs) + 1:064x}"
        self._execs[exec_id] = (container_id, cmd)
        return {"Id": exec_id}

    def exec_start(self, exec_id, **kwargs):
        self._record("exec_start", exec_id)
        _, cmd = self._execs[exec_id]
        _, out, err = self._client.container.responder(cmd)
        if kwargs.get("detach"):
            return b""
        return iter([(out or None, err or None)])

    def exec_inspect(self, exec_id):
        self._record("exec_inspect", exec_id)
        container_id, cmd = self._execs[exec_id]
        exit_code, _, _ = self._client.container.responder(cmd)
        return {
            "ID": exec_id,
            "ContainerID": container_id,
            "Running": False,
            "ExitCode": exit_code,
            "Pid": 0,
        }

    def pull(self, *args, **kwargs):
        self._record("image_pull", args)
        return iter([])


class FakeDockerClient(_Unexpected):
    def __init__(self, record, container):
        self._record = record
        self.container = container
        self.containers = FakeContainers(record, container)
        self.images = FakeImages(record)
        self.volumes = FakeVolumes(record)
        self.networks = FakeNetworks(record)
        self.api = FakeAPI(record, self)

    def ping(self):
        self._record("ping", None)
        return True

    def version(self):
        self._record("version", None)
        return {"ApiVersion": "1.47"}


@pytest.fixture
def docker_world(monkeypatch):
    """A fake Docker daemon holding (or not holding) the framework's container."""

    record = Recorder()
    world = SimpleNamespace(record=record, container=None, client=None)

    def place(status="running", responder=default_responder):
        world.container = None if status is None else FakeContainer(record, status, responder)
        world.client = FakeDockerClient(record, world.container)
        return world.container

    def from_env(*args, **kwargs):
        # docker.from_env() asks the daemon for its API version first.
        record("version", None)
        return world.client

    world.place = place
    monkeypatch.setattr(orch_module.docker, "from_env", from_env)
    return world


def _reset_config(monkeypatch, tmp_path, *, adopt):
    monkeypatch.setattr(config_module, "_config", None)
    monkeypatch.setattr(logger_module, "_session_logger", None)
    monkeypatch.chdir(tmp_path)
    if adopt is None:
        monkeypatch.delenv("SAG_ADOPT_EXISTING_CONTAINER", raising=False)
    else:
        monkeypatch.setenv("SAG_ADOPT_EXISTING_CONTAINER", "true" if adopt else "false")


def _invoke_project(monkeypatch, agent_type):
    monkeypatch.setattr(main_module, "SetupAgent", agent_type)
    return CliRunner().invoke(main_module.cli, ["project", REPO_URL])


class NeverStartedAgent:
    def __init__(self, *args, **kwargs):
        raise AssertionError("the agent session started")


# --- the setting -----------------------------------------------------------


def test_adoption_is_off_by_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAG_ADOPT_EXISTING_CONTAINER", raising=False)

    assert Config().adopt_existing_container is False
    assert Config.from_env().adopt_existing_container is False


def test_the_environment_turns_adoption_on(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAG_ADOPT_EXISTING_CONTAINER", "true")

    assert Config.from_env().adopt_existing_container is True


# --- the default path is today's -------------------------------------------


@pytest.mark.parametrize("adopt", [None, False])
def test_by_default_an_existing_container_is_reported_and_left_alone(
    monkeypatch, tmp_path, docker_world, adopt
):
    _reset_config(monkeypatch, tmp_path, adopt=adopt)
    docker_world.place("running")

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 0, result.output
    assert f"Container '{CONTAINER}' already exists!" in result.output
    assert docker_world.record.names == {"version", "ping", "container_inspect"}


# --- adoption refuses what it cannot use -----------------------------------


@pytest.mark.parametrize("status", ["exited", "created", "paused", "dead"])
def test_adopting_a_container_that_is_not_running_is_an_error(
    monkeypatch, tmp_path, docker_world, status
):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    docker_world.place(status)

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 1, result.output
    assert CONTAINER in result.output
    assert status in result.output
    assert "not running" in result.output
    assert docker_world.record.names <= {"version", "ping", "container_inspect"}


def test_adopting_a_container_with_no_image_recorded_is_an_error(
    monkeypatch, tmp_path, docker_world
):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    container = docker_world.place("running")
    container.attrs["Image"] = ""

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 1, result.output
    assert "image" in result.output
    assert docker_world.record.names <= {"version", "ping", "container_inspect"}


def test_adopting_a_container_that_does_not_exist_is_an_error(monkeypatch, tmp_path, docker_world):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    docker_world.place(None)

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 1, result.output
    assert f"No container named '{CONTAINER}'" in result.output
    assert "does not create" in result.output
    assert docker_world.record.names <= {"version", "ping", "container_inspect"}


# --- adoption of a running container ---------------------------------------


class AdoptedSessionAgent:
    """Runs SAG's own Docker-facing steps of a setup against the fake daemon.

    The model loop is not run (no model call in tests). What runs is every
    orchestrator path the loop's tools reach: the environment step of
    `setup_project`, the run pin's image digest, the evidence-store
    identity, control and project execs (plain and streamed), an in-container
    file read through the archive API, and the lifecycle calls SAG must refuse.
    """

    sessions = []

    def __init__(self, config, orchestrator):
        self.config = config
        self.orchestrator = orchestrator
        self.console = Console(file=io.StringIO())
        self.agent_logger = SimpleNamespace(warning=lambda *a, **k: None)

    def setup_project(self, **kwargs):
        self.sessions.append(kwargs)
        orchestrator = self.orchestrator
        assert SetupAgent._setup_docker_environment(self, kwargs["project_name"]) is True
        assert SetupAgent._resolve_container_image_digest(self) == IMAGE_ID
        assert orchestrator.evidence_store_identity() == f"docker:{'c' * 64}"
        assert orchestrator.execute_control_command("mkdir -p /workspace/.setup_agent")["success"]
        streamed = orchestrator.execute_control_command_with_monitoring(
            "echo streamed", silent_timeout=30, absolute_timeout=60
        )
        assert streamed["runner_dispatched"] is True
        from sag.agent.context_manager import ContextManager

        ContextManager._load_json_via_docker_api(
            SimpleNamespace(orchestrator=orchestrator), "/workspace/.setup_agent/x.json"
        )
        # Lifecycle calls a tool could still reach are refused.
        assert orchestrator.start_container() is False
        assert orchestrator.stop_container() is False
        assert orchestrator.remove_project() is False
        assert orchestrator.create_and_start_container() is True  # adopts, creates nothing
        return RunTermination(
            termination=RunTerminationStatus.COMPLETED,
            report_delivery_status=ReportDeliveryStatus.DELIVERED,
        )


def test_adopting_a_running_container_starts_the_session_and_creates_nothing(
    monkeypatch, tmp_path, docker_world
):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    docker_world.place("running")
    AdoptedSessionAgent.sessions = []

    result = _invoke_project(monkeypatch, AdoptedSessionAgent)

    assert AdoptedSessionAgent.sessions, result.output
    assert AdoptedSessionAgent.sessions[0]["project_name"] == "commons-cli"
    assert f"Using the running container '{CONTAINER}'" in result.output
    names = docker_world.record.names
    assert names & FORBIDDEN == set(), sorted(names & FORBIDDEN)
    assert not any(name.startswith("unexpected:") for name in names), sorted(names)
    assert names <= ALLOWED_DOCKER_CALLS, sorted(names - ALLOWED_DOCKER_CALLS)
    assert names == PINNED_ADOPTED_CALLS
    # Every inspect and exec is for this one container.
    inspected = {detail for name, detail in docker_world.record.calls if name == "container_inspect"}
    assert inspected == {CONTAINER}


def test_an_adopted_container_that_stops_mid_run_is_not_started_again(docker_world, monkeypatch):
    monkeypatch.setattr(config_module, "_config", Config(adopt_existing_container=True))
    container = docker_world.place("running")
    orchestrator = DockerOrchestrator(project_name="commons-cli")
    assert orchestrator.adopt_existing_container().adopted
    container.set_status("exited")

    with pytest.raises(RuntimeError, match="does not start a container it did not create"):
        orchestrator.execute_control_command("true")

    assert "container_start" not in docker_world.record.names


def test_an_adopted_streamed_command_takes_no_cpu_statistics(docker_world, monkeypatch):
    monkeypatch.setattr(config_module, "_config", Config(adopt_existing_container=True))
    docker_world.place("running")
    orchestrator = DockerOrchestrator(project_name="commons-cli")
    assert orchestrator.adopt_existing_container().adopted
    monitors = []
    monkeypatch.setattr(orchestrator, "_monitor_cpu_usage", lambda *a: monitors.append(a))

    orchestrator.execute_control_command_with_monitoring("echo hi", silent_timeout=30)

    assert monitors == []


# --- what creation sets up inside the container ----------------------------


def _orchestrator(docker_world, monkeypatch, responder=default_responder, **config):
    monkeypatch.setattr(
        config_module, "_config", Config(adopt_existing_container=True, **config)
    )
    docker_world.place("running", responder)
    orchestrator = DockerOrchestrator(project_name="commons-cli")
    assert orchestrator.adopt_existing_container().adopted
    return orchestrator


def _exec_scripts(docker_world):
    return [
        detail[-1]
        for name, detail in docker_world.record.calls
        if name == "exec_create" and isinstance(detail, list)
    ]


def test_preparing_an_adopted_container_installs_and_rewrites_nothing(docker_world, monkeypatch):
    orchestrator = _orchestrator(docker_world, monkeypatch, project_user="sag")

    assert orchestrator.prepare_adopted_container() is True

    scripts = "\n".join(_exec_scripts(docker_world))
    for mutation in ("apt-get", "chown", "chmod", "useradd", "/etc/profile.d", "git clone"):
        assert mutation not in scripts
    # It checks what SAG's later steps rely on.
    for needed in ("git", "python3", "setsid", "sha256sum", "timeout", "base64", "id -u sag"):
        assert needed in scripts


def test_an_adopted_container_missing_a_tool_sag_relies_on_is_refused(docker_world, monkeypatch):
    def responder(argv):
        script = argv[-1] if isinstance(argv, list) else str(argv)
        if "SAG_ADOPT_CHECK" in script:
            return 0, b"MISSING: python3\nMISSING: setsid\n", b""
        return 0, b"", b""

    orchestrator = _orchestrator(docker_world, monkeypatch, responder=responder)

    assert orchestrator.prepare_adopted_container() is False
    assert orchestrator.adoption_problem == (
        f"Container '{CONTAINER}' lacks what SAG needs inside it: python3, setsid"
    )


# --- the framework's checkout is used as it is -----------------------------


class ExistingCheckoutOrchestrator:
    """`/workspace/commons-cli` already holds the framework's checkout."""

    def __init__(self, head=COMMIT, ref_commit=COMMIT, adopted=True):
        self.commands = []
        self.head = head
        self.ref_commit = ref_commit
        self.adopted = adopted

    def execute_command(self, command, workdir=None, **kwargs):
        self.commands.append(command)
        root = "/workspace/commons-cli"
        if command == "which git":
            return {"success": True, "output": "/usr/bin/git\n", "exit_code": 0}
        if command.startswith("git clone "):
            return {
                "success": False,
                "output": "fatal: destination path 'commons-cli' already exists and is not an empty directory.",
                "exit_code": 128,
            }
        if command == f"test -d '{root}/.git' && echo 'HAS_GIT' || echo 'NO_GIT'":
            return {"success": True, "output": "HAS_GIT", "exit_code": 0}
        if "git status" in command:
            return {"success": True, "output": "HEAD detached\nVALID_REPO", "exit_code": 0}
        if command == f"git -C {root} rev-parse HEAD":
            return {"success": True, "output": self.head + "\n", "exit_code": 0}
        if command.startswith(f"git -C {root} rev-parse --verify --quiet "):
            return {"success": True, "output": self.ref_commit + "\n", "exit_code": 0}
        return {"success": True, "output": "", "exit_code": 0}

    def execute_control_command(self, command, workdir=None, **kwargs):
        return self.execute_command(command, workdir=workdir, **kwargs)


def _clone_existing(orchestrator, ref=COMMIT):
    return ProjectSetupTool(orchestrator).execute(
        action="clone", repository_url=REPO_URL, ref=ref
    )


def test_an_existing_checkout_at_the_asked_ref_is_used_as_it_is():
    orchestrator = ExistingCheckoutOrchestrator()

    result = _clone_existing(orchestrator)

    assert result.succeeded, result.error
    assert result.metadata["resolved_commit"] == COMMIT
    assert result.metadata["clone_path"] == "/workspace/commons-cli"
    assert result.metadata["ref"] == COMMIT
    for command in orchestrator.commands:
        for verb in ("fetch", "reset", "clean", "checkout", "chown", "submodule"):
            assert verb not in command, command
    # The harness's pinned-task checkout reads this as done.
    action = ProvisionAction(
        kind="checkout",
        label=f"checkout apache/commons-cli at {COMMIT}",
        params={"action": "clone", "repo_url": REPO_URL, "ref": COMMIT},
        expected_commit=COMMIT,
    )
    ok, line = assess_provision_result(action, result)
    assert ok, line


def test_an_existing_checkout_at_another_commit_is_reported_and_left_as_it_is():
    other = "f" * 40
    orchestrator = ExistingCheckoutOrchestrator(head=other)

    result = _clone_existing(orchestrator)

    assert result.metadata["resolved_commit"] == other
    assert f"is at {other}" in result.output
    for command in orchestrator.commands:
        for verb in ("fetch", "reset", "clean", "checkout"):
            assert verb not in command, command
    action = ProvisionAction(
        kind="checkout",
        label="checkout",
        params={},
        expected_commit=COMMIT,
    )
    ok, line = assess_provision_result(action, result)
    assert not ok
    assert "not the pinned commit" in line


# --- review follow-ups -----------------------------------------------------


def test_a_default_run_cloning_into_an_existing_checkout_says_which_commit_it_is_at():
    """This used to pin main's answer byte for byte, with no commit in it. The
    run pin takes its commit from a clone answer, and the provision gate names
    that call while the pin has none, so the answer for a checkout already
    there carries its commit in every configuration."""

    orchestrator = ExistingCheckoutOrchestrator(adopted=False)

    result = _clone_existing(orchestrator)

    assert result.succeeded, result.error
    assert result.metadata["resolved_commit"] == COMMIT
    assert result.metadata["clone_path"] == "/workspace/commons-cli"
    assert result.metadata["ref_matches"] is True
    for command in orchestrator.commands:
        for verb in ("fetch", "reset", "clean", "checkout", "chown", "submodule"):
            assert verb not in command, command


TAG_OBJECT = "b" * 40  # the id of an annotated tag object, not of a commit


@pytest.mark.parametrize("ref", ["rel/commons-cli-1.9.0", TAG_OBJECT])
def test_an_existing_checkout_at_the_commit_a_tag_names_matches_it(ref):
    orchestrator = ExistingCheckoutOrchestrator(ref_commit=COMMIT)

    result = _clone_existing(orchestrator, ref=ref)

    assert result.metadata["ref_matches"] is True
    assert "is at" not in result.output
    verifies = [c for c in orchestrator.commands if "--verify" in c]
    assert len(verifies) == 1, orchestrator.commands


@pytest.mark.parametrize("ref", ["rel/commons-cli-1.9.0", TAG_OBJECT])
def test_an_existing_checkout_at_another_commit_than_a_tag_names_says_so(ref):
    orchestrator = ExistingCheckoutOrchestrator(ref_commit="f" * 40)

    result = _clone_existing(orchestrator, ref=ref)

    assert result.metadata["ref_matches"] is False
    assert f"is at {COMMIT}" in result.output
    assert len([c for c in orchestrator.commands if "--verify" in c]) == 1


def _pin_agent(adopted):
    agent = object.__new__(SetupAgent)
    agent.orchestrator = SimpleNamespace(adopted=adopted)
    agent.agent_logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    agent._observed_target_repo_sha = None
    agent.pins = []
    agent._write_run_pin = lambda target_repo_sha=None: agent.pins.append(target_repo_sha) or True
    return agent


def test_an_adopted_run_pin_keeps_the_first_commit_it_recorded(monkeypatch):
    import sag.agent.worktree_evidence as worktree_evidence

    boundaries = []
    monkeypatch.setattr(
        worktree_evidence, "record_worktree_boundary", lambda o, name: boundaries.append(name)
    )
    agent = _pin_agent(adopted=True)

    agent._record_target_repo_sha(COMMIT)
    agent._record_target_repo_sha("f" * 40)

    assert agent.pins == [COMMIT]
    assert agent._observed_target_repo_sha == COMMIT
    assert boundaries == ["task_start"]


def test_a_default_run_pin_also_keeps_the_first_commit_it_recorded(monkeypatch):
    """This used to pin the opposite: a default run's pin followed every later
    clone answer. The pin is first-write-wins in every configuration now, so a
    model can never move it to another commit by cloning again."""
    import sag.agent.worktree_evidence as worktree_evidence

    boundaries = []
    monkeypatch.setattr(
        worktree_evidence, "record_worktree_boundary", lambda o, name: boundaries.append(name)
    )
    agent = _pin_agent(adopted=False)

    agent._record_target_repo_sha(COMMIT)
    agent._record_target_repo_sha("f" * 40)

    assert agent.pins == [COMMIT]
    assert agent._observed_target_repo_sha == COMMIT
    assert boundaries == ["task_start"]


def test_adopted_execs_carry_the_environment_container_creation_sets(docker_world, monkeypatch):
    orchestrator = _orchestrator(docker_world, monkeypatch)

    orchestrator.execute_control_command("true")
    orchestrator.execute_control_command_with_monitoring("echo hi", silent_timeout=30)

    environments = docker_world.record.exec_environments
    assert environments
    for environment in environments:
        assert environment["DEBIAN_FRONTEND"] == "noninteractive"
        assert environment["TERM"] == "xterm-256color"


def test_default_execs_leave_the_environment_to_the_container(docker_world, monkeypatch):
    monkeypatch.setattr(config_module, "_config", Config())
    docker_world.place("running")
    orchestrator = DockerOrchestrator(project_name="commons-cli")

    orchestrator.execute_control_command("true")

    for environment in docker_world.record.exec_environments:
        assert "DEBIAN_FRONTEND" not in environment
        assert "TERM" not in environment


def test_the_adoption_check_covers_what_sag_steps_and_advice_use(docker_world, monkeypatch):
    orchestrator = _orchestrator(docker_world, monkeypatch, project_user="sag")

    assert orchestrator.prepare_adopted_container() is True

    script = "\n".join(_exec_scripts(docker_world))
    for needed in ("command -v rg", "command -v tar", "command -v pkill", "test -d /home/sag"):
        assert needed in script
    # Root's git must read a checkout the project user owns.
    assert "rev-parse --is-inside-work-tree" in script
    assert "safe.directory" in script


def test_an_adopted_container_whose_checkout_root_git_refuses_is_refused(
    docker_world, monkeypatch
):
    def responder(argv):
        script = argv[-1] if isinstance(argv, list) else str(argv)
        if "SAG_ADOPT_CHECK" in script:
            return 0, (
                b"MISSING: root's git access to /workspace/commons-cli "
                b"(git config --system safe.directory)\nMISSING: the /home/sag directory\n"
            ), b""
        return 0, b"", b""

    orchestrator = _orchestrator(docker_world, monkeypatch, responder=responder, project_user="sag")

    assert orchestrator.prepare_adopted_container() is False
    assert "safe.directory" in orchestrator.adoption_problem
    assert "/home/sag" in orchestrator.adoption_problem


def test_adopting_a_container_from_another_image_is_an_error(monkeypatch, tmp_path, docker_world):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    expected = "sha256:" + "b" * 64
    monkeypatch.setenv("SAG_DOCKER_BASE_IMAGE", expected)
    docker_world.place("running")

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 1, result.output
    assert expected in result.output
    assert IMAGE_ID in result.output
    assert docker_world.record.names <= {"version", "ping", "container_inspect"}


@pytest.mark.parametrize("base_image", [IMAGE_ID, "benchfw/sag-repo-only:test"])
def test_adopting_a_container_from_the_expected_image_or_a_tag_is_accepted(
    docker_world, monkeypatch, base_image
):
    monkeypatch.setattr(
        config_module,
        "_config",
        Config(adopt_existing_container=True, docker_base_image=base_image),
    )
    docker_world.place("running")
    orchestrator = DockerOrchestrator(project_name="commons-cli")

    assert orchestrator.adopt_existing_container().adopted
    assert "image_inspect" not in docker_world.record.names


def test_a_running_container_whose_image_was_removed_is_adopted_with_its_recorded_id(
    docker_world, monkeypatch
):
    """The daemon still records the id of a removed image; SAG may not inspect images."""

    orchestrator = _orchestrator(docker_world, monkeypatch)

    def removed(name):
        raise NotFound(f"No such image: {name}")

    docker_world.client.images.get = removed
    agent = SimpleNamespace(orchestrator=orchestrator, agent_logger=SimpleNamespace(warning=print))

    assert SetupAgent._resolve_container_image_digest(agent) == IMAGE_ID
    assert "image_inspect" not in docker_world.record.names


def test_adopting_when_the_inspect_fails_is_an_error(monkeypatch, tmp_path, docker_world):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    docker_world.place("running")
    docker_world.client.containers.error = APIError("403 Client Error: Forbidden")

    result = _invoke_project(monkeypatch, NeverStartedAgent)

    assert result.exit_code == 1, result.output
    assert f"Could not inspect container '{CONTAINER}'" in result.output
    assert docker_world.record.names <= {"version", "ping", "container_inspect"}


def test_an_adopted_container_that_disappears_is_not_replaced(docker_world, monkeypatch):
    orchestrator = _orchestrator(docker_world, monkeypatch)
    docker_world.client.containers.container = None

    assert orchestrator.create_and_start_container() is False

    names = docker_world.record.names
    assert names & {"image_inspect", "image_pull", "container_create", "container_start"} == set()


def test_adopted_container_info_reads_the_recorded_image_without_an_image_inspect(
    docker_world, monkeypatch
):
    orchestrator = _orchestrator(docker_world, monkeypatch)

    info = orchestrator.get_container_info()

    assert info["image"] == "benchfw/sag-repo-only:test"
    assert "image_inspect" not in docker_world.record.names


def _check_responder(missing=b""):
    def responder(argv):
        script = argv[-1] if isinstance(argv, list) else str(argv)
        if "SAG_ADOPT_CHECK" in script:
            return 0, missing, b""
        if "test -d /workspace/.setup_agent" in script:
            return 0, b"EXISTS\n", b""
        if "setup-report-*.md" in script:
            return 0, b"/workspace/setup-report-commons-cli.md\n", b""
        return 0, b"", b""

    return responder


def test_an_adopted_container_lacking_what_sag_needs_stops_the_run_and_says_why(
    monkeypatch, tmp_path, docker_world
):
    _reset_config(monkeypatch, tmp_path, adopt=True)
    docker_world.place("running", _check_responder(b"MISSING: python3\nMISSING: rg\n"))
    loops = []
    monkeypatch.setattr(SetupAgent, "_run_unified_setup", lambda self, *a, **k: loops.append(a))

    result = CliRunner().invoke(main_module.cli, ["project", REPO_URL])

    assert result.exit_code != 0, result.output
    assert loops == []
    # Said on the console, not only in the log.
    assert f"❌ Container '{CONTAINER}' lacks what SAG needs inside it: python3, rg" in result.output
    names = docker_world.record.names
    assert names & FORBIDDEN == set(), sorted(names & FORBIDDEN)


def _frame(path, text, named):
    raw = text.encode("utf-8")
    fields = [str(len(raw)), hashlib.sha256(raw).hexdigest(), base64.b64encode(raw).decode()]
    if named:
        name = path.rsplit("/", 1)[-1].encode("utf-8")
        return "\t".join(["SAG_NAMED_JSON_RECORD_V1", base64.b64encode(name).decode(), *fields])
    return "\t".join(["SAG_JSON_RECORD_V1", *fields])


class FilesystemResponder:
    """Answers SAG's execs from an in-memory file map (the shapes of test_container_io)."""

    PREFIX = re.compile(
        r"^(?:umask 022; )?export LANG=\$\{LANG:-C\.UTF-8\}; export LC_ALL=\$\{LC_ALL:-C\.UTF-8\}; "
        r"(?:cd \S+ && )?",
    )

    def __init__(self):
        from test_container_io import FakeContainer as FileContainer

        self.fs = FileContainer()
        self.fs.files["/workspace/setup-report-commons-cli.md"] = "# report\n"
        self.scripts = []

    def _record_stream(self, command):
        """SAG's framed JSON reads (evidence_records), answered from the file map."""

        named = "SAG_NAMED_JSON_RECORD_END_V1" in command
        if not named and "SAG_JSON_RECORD_END_V1" not in command:
            return None
        single = re.match(r"file=(\S+); count=0; ", command)
        if single:
            paths = [p for p in [shlex.split(single.group(1))[0]] if p in self.fs.files]
        else:
            directory = shlex.split(re.search(r"for file in (\S+)/\*\.json;", command).group(1))[0]
            paths = sorted(
                p for p in self.fs.files
                if p.startswith(directory + "/") and p.endswith(".json")
                and "/" not in p[len(directory) + 1 :]
            )
        end = "SAG_NAMED_JSON_RECORD_END_V1" if named else "SAG_JSON_RECORD_END_V1"
        lines = [_frame(p, self.fs.files[p], named) for p in paths]
        return "".join(line + "\n" for line in lines) + f"{end}\t{len(paths)}\n"

    def __call__(self, argv):
        script = argv[-1] if isinstance(argv, list) else str(argv)
        self.scripts.append(script)
        command = self.PREFIX.sub("", script, count=1)
        if "SAG_ADOPT_CHECK" in command:
            return 0, b"", b""
        if command.startswith("if test -f ") and "__SAG_FILE_BASE64__" in command:
            path = shlex.split(command[len("if test -f ") :].split(";", 1)[0])[0]
            if path not in self.fs.files:
                return 44, b"__SAG_FILE_MISSING__", b""
            payload = base64.b64encode(self.fs.files[path].encode("utf-8"))
            return 0, b"__SAG_FILE_BASE64__" + payload, b""
        streamed = self._record_stream(command)
        if streamed is not None:
            return 0, streamed.encode("ascii"), b""
        tokens = command.split()
        if tokens[:3] == ["truncate", "-s", "-1"] and len(tokens) == 4:
            self.fs.files[tokens[3]] = self.fs.files.get(tokens[3], "")[:-1]
            return 0, b"", b""
        if tokens[:1] == ["mv"] and len(tokens) == 3:
            self.fs.files[tokens[2]] = self.fs.files.pop(tokens[1], "")
            return 0, b"", b""
        if "test -d /workspace/.setup_agent" in command:
            return 0, b"EXISTS\n", b""
        # The framework's checkout is already in the adopted container.
        if command == "test -e /workspace/commons-cli/.git":
            return 0, b"", b""
        if command == "git -C /workspace/commons-cli rev-parse HEAD":
            return 0, (COMMIT + "\n").encode("ascii"), b""
        if "setup-report-*.md" in command:
            return 0, b"/workspace/setup-report-commons-cli.md\n", b""
        try:
            answer = self.fs.execute_command(command)
        except Exception:
            answer = {"exit_code": 0, "output": ""}
        return answer["exit_code"], str(answer.get("output") or "").encode("utf-8"), b""


@pytest.mark.parametrize(
    "ref_args, pinned",
    [
        ([], True),
        (["--ref", COMMIT], True),  # the checkout is at the run's ref
        (["--ref", "f" * 40], False),  # it is not: the pin waits for the clone answer
    ],
)
def test_the_real_adopted_setup_path_with_record_stays_inside_the_allowed_calls(
    monkeypatch, tmp_path, docker_world, ref_args, pinned
):
    """`SetupAgent` and `project --record` as they are; only the model loop is stubbed."""

    _reset_config(monkeypatch, tmp_path, adopt=True)
    container = docker_world.place("running", FilesystemResponder())
    loops = []
    jobs = []
    starts = []

    def model_loop(self, *args, **kwargs):
        loops.append(args)
        orchestrator = self.orchestrator
        # Before any model turn the run pin already names the checkout's
        # commit, and the task_start worktree snapshot exists.
        pin = json.loads(self._run_pin_host_path.read_text(encoding="utf-8"))
        starts.append(pin["target_repo_sha"])
        evidence = Path(get_session_logger().session_log_dir) / "worktree-evidence"
        starts.append(
            sorted(
                json.loads(path.read_text(encoding="utf-8"))["boundary"]
                for path in evidence.glob("wt-*.json")
            )
        )
        starts.append(getattr(orchestrator, "checkout_ref", None))
        # What the loop's tools reach: a plain exec, a detached job with its
        # poll and inspect, an archive read, and the container info.
        assert orchestrator.execute_command("echo plain")["exit_code"] == 0
        handle = orchestrator.execute_command_detached("echo job")
        jobs.append(handle)
        # The fake daemon does not run the job supervisor, so the job does not
        # report itself started; its create, start and inspect reached Docker.
        try:
            orchestrator.poll_detached_command(handle)
        except Exception:
            pass
        orchestrator.get_container_info()
        return RunTermination(
            termination=RunTerminationStatus.COMPLETED,
            report_delivery_status=ReportDeliveryStatus.DELIVERED,
        )

    monkeypatch.setattr(SetupAgent, "_run_unified_setup", model_loop)
    cli_calls = []
    real_run = main_module.subprocess.run

    def no_docker_cli(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args")
        words = argv.split() if isinstance(argv, str) else list(argv or [])
        if words[:1] == ["docker"]:
            cli_calls.append(words)
            raise AssertionError(f"the docker CLI was run: {words!r}")
        return real_run(*args, **kwargs)  # SAG reading its own version with git

    monkeypatch.setattr(main_module.subprocess, "run", no_docker_cli)

    result = CliRunner().invoke(main_module.cli, ["project", REPO_URL, "--record", *ref_args])

    assert loops, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert "Setup failed" not in result.output, result.output
    assert jobs and jobs[0].get("docker_exec_id"), jobs
    # The harness read the framework's checkout itself: no clone call needed.
    run_ref = ref_args[1] if ref_args else None
    expected = [COMMIT, ["task_start"], run_ref] if pinned else [None, [], run_ref]
    assert starts == expected, starts
    assert cli_calls == []
    names = docker_world.record.names
    assert names & FORBIDDEN == set(), sorted(names & FORBIDDEN)
    assert not any(name.startswith("unexpected:") for name in names), sorted(names)
    assert names <= ALLOWED_DOCKER_CALLS, sorted(names - ALLOWED_DOCKER_CALLS)
    assert names == PINNED_ADOPTED_CALLS
    inspected = {detail for name, detail in docker_world.record.calls if name == "container_inspect"}
    assert inspected == {CONTAINER}
    assert set(docker_world.record.exec_containers) == {container.id}
    # --record copied the state folder and the report through the archive API.
    archived = {detail for name, detail in docker_world.record.calls if name == "archive_get"}
    assert {"/workspace/.setup_agent", "/workspace/setup-report-commons-cli.md"} <= archived
