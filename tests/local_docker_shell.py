"""A DockerOrchestrator whose container is a directory on this host.

The orchestrator is the real one: its command wrapping, environment, overlay
read, output presentation and result shapes all run. Only ``exec_run`` is
replaced: it runs the exact argv the orchestrator built with a host shell,
with ``/workspace`` mapped to a directory under the test's ``tmp_path``.
GNU ``base64``, ``sha256sum`` and ``realpath -e`` are answered by small
shims, since macOS spells them differently (the realpath shim answers with
container paths); they are put first on every PATH the argv carries,
and the absolute ``/usr/bin/sha256sum`` is mapped to the shim.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

from sag.agent.control_events import ControlEventSink
from sag.agent.evidence_publications import EvidencePublicationAuthority
from sag.docker_orch.orch import DockerOrchestrator

WORKSPACE = "/workspace"


def _shims(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    scripts = {
        "base64": (
            "import base64, sys\n"
            "args = sys.argv[1:]\n"
            "decode = any(a in ('-d', '-D', '--decode') for a in args)\n"
            "files = [a for a in args if not a.startswith('-') and a != '0' and a != '--']\n"
            "data = open(files[0], 'rb').read() if files else sys.stdin.buffer.read()\n"
            "sys.stdout.buffer.write(base64.b64decode(data) if decode else base64.b64encode(data))\n"
        ),
        "sha256sum": (
            "import hashlib, sys\n"
            "files = [a for a in sys.argv[1:] if a != '--']\n"
            "if not files:\n"
            "    print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest() + '  -')\n"
            "for name in files:\n"
            "    print(hashlib.sha256(open(name, 'rb').read()).hexdigest() + '  ' + name)\n"
        ),
        # GNU `realpath -e`: every path must exist; each missing one is said
        # on stderr and makes the status 1. It prints container paths itself,
        # since an answer a batch base64-encodes is never mapped back.
        "realpath": (
            "import os, sys\n"
            "host = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),"
            " 'container', 'workspace')\n"
            "args = [a for a in sys.argv[1:] if a not in ('-e', '--')]\n"
            "status = 0\n"
            "for name in args:\n"
            "    if os.path.exists(name):\n"
            "        real = os.path.realpath(name)\n"
            "        if real == host or real.startswith(host + '/'):\n"
            "            real = '/workspace' + real[len(host):]\n"
            "        print(real)\n"
            "    else:\n"
            "        print(f'realpath: {name}: No such file or directory', file=sys.stderr)\n"
            "        status = 1\n"
            "sys.exit(status)\n"
        ),
    }
    for name, body in scripts.items():
        path = directory / name
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    python3 = directory / "python3"
    if not python3.exists():
        python3.symlink_to(sys.executable)
    return directory


class ExecResult:
    def __init__(self, exit_code, output):
        self.exit_code = exit_code
        self.output = output


class LocalShellContainer:
    id = "l" * 64

    def __init__(self, root: Path, shims: Path):
        self.root = root
        self.shims = shims
        self.commands: list[str] = []
        # A hook a test may set: (command, stdout, stderr, code) -> same shape.
        self.rewrite = None
        # What the absolute /usr/bin/sha256sum is in this container; a test
        # may point it at nothing to stand for a container without it there.
        self.checker = f"{shims}/sha256sum"

    def map(self, text: str) -> str:
        text = text.replace(WORKSPACE, f"{self.root}{WORKSPACE}")
        return text.replace("/usr/bin/sha256sum", self.checker)

    def exec_run(self, exec_command, **kwargs):
        command = exec_command[-1]
        self.commands.append(command)
        argv = [self.map(part) for part in exec_command]
        argv = [
            f"PATH={self.shims}:{part[5:]}" if part.startswith("PATH=") else part
            for part in argv
        ]
        environment = dict(kwargs.get("environment") or {})
        environment["PATH"] = f"{self.shims}:{environment.get('PATH', os.environ['PATH'])}"
        done = subprocess.run(argv, capture_output=True, env=environment, timeout=120)
        # The container never sees the host directory it is mapped to.
        host = f"{self.root}{WORKSPACE}".encode()
        stdout = done.stdout.replace(host, WORKSPACE.encode())
        stderr = done.stderr.replace(host, WORKSPACE.encode())
        code = done.returncode
        if self.rewrite is not None:
            stdout, stderr, code = self.rewrite(command, stdout, stderr, code)
        if kwargs.get("demux"):
            return ExecResult(code, (stdout or None, stderr or None))
        return ExecResult(code, (stdout or b"") + (stderr or b""))


class _Containers:
    def __init__(self, container):
        self.container = container

    def get(self, _name):
        return self.container


class _Client:
    def __init__(self, container):
        self.containers = _Containers(container)


def local_orchestrator(tmp_path: Path, *, run_id: str = "local-shell-run"):
    """(orchestrator, container, workspace directory on the host)."""

    root = tmp_path / "container"
    (root / WORKSPACE.lstrip("/") / ".setup_agent").mkdir(parents=True, exist_ok=True)
    container = LocalShellContainer(root, _shims(tmp_path / "shims"))
    orchestrator = DockerOrchestrator.__new__(DockerOrchestrator)
    orchestrator.client = _Client(container)
    orchestrator.container_name = "sag-local"
    orchestrator.is_container_running = lambda: True
    orchestrator.evidence_store_identity = lambda: f"local:{run_id}"
    orchestrator._sag_evidence_publication_authority = EvidencePublicationAuthority(
        run_id=f"{run_id}-{id(orchestrator)}",
        sink=ControlEventSink(tmp_path / "control-events.jsonl"),
    )
    return orchestrator, container, root / WORKSPACE.lstrip("/")


def overlay_reads(container: LocalShellContainer) -> int:
    return sum(
        1
        for command in container.commands
        if "env_overlay.json; then printf '__SAG_FILE_BASE64__'" in command
    )
