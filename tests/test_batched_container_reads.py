"""The survey's files, the test reports and the per-module probes in few commands.

Each read below runs twice on the same tree through the real orchestrator and
a real local shell: once the batched way, once the one-by-one way (the batch
switched off), and the answers must be the same, byte for byte. A batch whose
answer is cut, loses a marker or exits non-zero falls back to the one-by-one
path and still gives the same answer.
"""

import os

import pytest

from local_docker_shell import local_orchestrator

from sag.agent import document_map, physical_validator
from sag.agent.document_map import (
    DocumentSourceChangedError,
    discover_document_map,
    prefetch_entry_texts,
    read_entry_text,
)
from sag.agent.physical_validator import PhysicalValidator
from sag.tools.internal.toolchain_manager import ToolchainManager, ToolchainSpec

PROJECT = "/workspace/proj"
BATCH_MARK = "SAG_FILE_PREFIXES_END_V1"


def _tree(workspace):
    root = workspace / "proj"
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# Project\n\nBuild with `mvn verify`.\n" * 40)
    (root / "empty.md").write_bytes(b"")
    (root / "name with 'quote' and space.md").write_text("# quoted\n")
    (root / "line\nbreak.md").write_text("# newline\n")
    (root / "latin1.md").write_bytes(b"caf\xe9 au lait\n")
    (root / "linked.md").symlink_to(root / "README.md")
    (root / "unreadable.md").write_text("secret\n")
    (root / "unreadable.md").chmod(0)
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "build.md").write_text("## Build\n\n    ./mvnw test\n")
    return root


def _fail_batches(how):
    def rewrite(command, stdout, stderr, code):
        if BATCH_MARK not in command and "SAG_PROBES_END_V1" not in command:
            return stdout, stderr, code
        if how == "off" or how == "exit":
            return stdout, stderr, 1
        if how == "cut":
            return stdout[: len(stdout) // 2], stderr, code
        if how == "marker":
            return stdout.replace(b"SAG_FILE_PREFIXES_END_V1", b"").replace(
                b"SAG_PROBES_END_V1", b""
            ), stderr, code
        raise AssertionError(how)

    return rewrite


def _map_payload(result):
    return (
        [entry.payload() for entry in result["entries"]],
        result["document_map_fingerprint"],
        result["partial_map"],
    )


@pytest.fixture
def small_files(monkeypatch, tmp_path):
    """A small per-file bound, and the listing and containment probes answered
    from the host tree (they need GNU find and realpath, which this host lacks;
    the reads under test run in the shell)."""
    monkeypatch.setattr(document_map, "MAX_FILE_BYTES", 1024)
    host = tmp_path / "container" / "workspace" / "proj"

    def enumerate_tree(execute, root):
        names = []
        for directory, _dirs, files in os.walk(host):
            for name in files:
                names.append(os.path.relpath(os.path.join(directory, name), host))
        return sorted(names), False

    def resolve(execute, root, paths):
        return {path: path for path in paths}

    monkeypatch.setattr(document_map, "_enumerate", enumerate_tree)
    monkeypatch.setattr(document_map, "_resolve_paths", resolve)


@pytest.mark.parametrize("fault", [None, "cut", "marker", "exit"])
def test_the_document_map_is_the_same_batched_and_one_by_one(tmp_path, small_files, fault):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _tree(workspace)
    execute = orchestrator.execute_control_command

    container.rewrite = _fail_batches("off")
    one_by_one = discover_document_map(execute, PROJECT, target_sha="a" * 40)
    singles = sum("SAG_FILE_PREFIX_END_V1" in c for c in container.commands)

    container.commands.clear()
    container.rewrite = _fail_batches(fault) if fault else None
    batched = discover_document_map(execute, PROJECT, target_sha="a" * 40)

    assert _map_payload(batched) == _map_payload(one_by_one)
    reasons = {item["path"].rsplit("/", 1)[-1]: item["reason"] for item in one_by_one["partial_map"]}
    assert reasons["unreadable.md"] == "unreadable" and reasons["latin1.md"] == "unreadable"
    assert any(entry.content_truncated for entry in one_by_one["entries"])
    assert any(entry.path.endswith("empty.md") for entry in one_by_one["entries"])
    if fault is None:
        # The batch answered every file it could; only the two it could not
        # open or decode were read on their own.
        reread = sum("SAG_FILE_PREFIX_END_V1" in c for c in container.commands)
        # Under this test's 1024-byte bound a batch holds 1024 bytes of
        # content: the truncated README and its symlink each fill one.
        assert singles >= 8 and reread <= 2
        assert sum(BATCH_MARK in c for c in container.commands) <= 4


def test_the_entry_rereads_are_the_same_batched_and_one_by_one(tmp_path, small_files):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = _tree(workspace)
    execute = orchestrator.execute_control_command
    entries = [entry.payload() for entry in discover_document_map(execute, PROJECT)["entries"]]
    # One document changes after mapping, one disappears.
    (root / "docs" / "build.md").write_text("## Build\n\n    ./gradlew test\n")
    os.unlink(root / "empty.md")

    def answers(prefetched):
        out = []
        for entry, batched in zip(entries, prefetched):
            try:
                out.append(read_entry_text(execute, entry, complete_lines_only=True, prefetched=batched))
            except DocumentSourceChangedError as exc:
                out.append(("changed", str(exc)))
        return out

    container.commands.clear()
    batched = answers(prefetch_entry_texts(execute, entries))
    batch_commands = sum(BATCH_MARK in c for c in container.commands)
    one_by_one = answers([None] * len(entries))

    assert batched == one_by_one
    assert ("changed", f"document bytes changed after mapping: {PROJECT}/docs/build.md") in batched
    assert batch_commands < len(entries)


# --- test reports -------------------------------------------------------------

REPORTS = f"{PROJECT}/target/surefire-reports"


def _report(name, tests, extra=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<testsuite name="{name}" tests="{tests}" failures="0" errors="0" skipped="0">\n'
        f"{extra}"
        + "".join(f'  <testcase name="t{i}" classname="{name}"/>\n' for i in range(tests))
        + "</testsuite>\n"
    )


def _reports(workspace):
    directory = workspace / "proj" / "target" / "surefire-reports"
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        "TEST-a.xml": _report("a", 3).encode(),
        "TEST-empty.xml": b"",
        "TEST-big.xml": _report("big", 400, "  <properties/>\n" * 50).encode(),
        "TEST-sp ace's.xml": _report("quote", 1).encode(),
        "TEST-line\nbreak.xml": _report("newline", 1).encode(),
        "TEST-latin.xml": _report("latin", 1).encode() + b"<!-- caf\xe9 -->\n",
        "TEST-over.xml": _report("over", 30).encode(),
    }
    for name, body in files.items():
        (directory / name).write_bytes(body)
    (directory / "TEST-link.xml").symlink_to(directory / "TEST-a.xml")
    names = [*files, "TEST-link.xml", "TEST-missing.xml"]
    return directory, [f"{REPORTS}/{name}" for name in names]


def _cat_outputs(validator, paths):
    return {
        path: validator._execute_command_with_logging(f"cat '{path}'", "reading")["output"] or ""
        for path in paths
    }


@pytest.mark.parametrize("fault", [None, "cut", "marker", "exit"])
def test_report_files_read_together_give_each_files_own_cat_output(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(physical_validator, "REPORT_READ_MAX_BYTES", 2048)
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _directory, paths = _reports(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator)

    one_by_one = _cat_outputs(validator, paths)
    container.commands.clear()
    container.rewrite = _fail_batches(fault) if fault else None
    batched = validator._report_file_outputs(paths)

    assert batched == one_by_one
    assert "[ORCHESTRATOR TRUNCATED" in one_by_one[f"{REPORTS}/TEST-big.xml"] or len(
        one_by_one[f"{REPORTS}/TEST-big.xml"]
    ) < len(_report("big", 400, "  <properties/>\n" * 50))
    assert "�" in one_by_one[f"{REPORTS}/TEST-latin.xml"]
    if fault is None:
        cats = [c for c in container.commands if "cat '" in c]
        # Read alone: the name with a quote, the ones over the bound and the
        # missing one; the rest came in a few batches under the byte bound.
        assert sum(BATCH_MARK in c for c in container.commands) <= 3
        assert len(cats) <= 4


def test_an_unchanged_report_file_is_not_read_again_and_every_change_is(tmp_path, monkeypatch):
    monkeypatch.setattr(physical_validator, "REPORT_READ_MAX_BYTES", 1 << 20)
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    directory, _paths = _reports(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    plain = ["TEST-a.xml", "TEST-empty.xml", "TEST-latin.xml", "TEST-over.xml", "TEST-big.xml"]
    first = validator._report_file_outputs([f"{REPORTS}/{name}" for name in plain])

    (directory / "TEST-over.xml").write_text(_report("over", 31))  # changed
    same_size = _report("a", 3).replace('name="t1"', 'name="t9"')
    (directory / "TEST-a.xml").write_text(same_size)  # same size, other bytes
    os.unlink(directory / "TEST-empty.xml")  # removed
    (directory / "TEST-new.xml").write_text(_report("new", 2))  # new
    second_paths = [f"{REPORTS}/{name}" for name in [*plain, "TEST-new.xml"]]
    container.commands.clear()
    second = validator._report_file_outputs(second_paths)

    assert second == _cat_outputs(validator, second_paths)
    assert second[f"{REPORTS}/TEST-latin.xml"] == first[f"{REPORTS}/TEST-latin.xml"]
    assert second[f"{REPORTS}/TEST-a.xml"] != first[f"{REPORTS}/TEST-a.xml"]
    identity = [c for c in container.commands if "SAG_FILE_IDENTITY_V1" in c]
    reads = [c for c in container.commands if BATCH_MARK in c and c not in identity]
    assert len(identity) == 1 and len(reads) == 1
    # The unchanged files are not in the read; the changed and the new are.
    assert "TEST-latin.xml" not in reads[0] and "TEST-big.xml" not in reads[0]
    assert "TEST-over.xml" in reads[0] and "TEST-a.xml" in reads[0] and "TEST-new.xml" in reads[0]


def test_modules_parsed_together_are_parsed_as_one_by_one(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _reports(workspace)
    other = workspace / "proj" / "mod" / "target" / "failsafe-reports"
    other.mkdir(parents=True)
    (other / "TEST-it.xml").write_text(
        _report("it", 2).replace(
            '<testcase name="t1" classname="it"/>',
            '<testcase name="t1" classname="it"><failure/></testcase>',
        )
    )
    requests = [
        (PROJECT, [REPORTS]),
        (f"{PROJECT}/mod", [f"{PROJECT}/mod/target/failsafe-reports"]),
        (f"{PROJECT}/none", []),
    ]
    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    together = validator.parse_modules_test_reports(requests)
    alone = PhysicalValidator(docker_orchestrator=orchestrator)
    alone._report_file_outputs = lambda paths: _cat_outputs(alone, paths)
    one_by_one = [alone.parse_module_test_reports(d, r) for d, r in requests]
    assert together == one_by_one
    assert together[1]["failing_names"] == ["it.t1"]


# --- per-module probes --------------------------------------------------------


def _modules(workspace):
    root = workspace / "proj"
    root.mkdir(parents=True, exist_ok=True)
    (root / "pom.xml").write_text("<project><packaging>pom</packaging></project>")
    for name in ("core", "my mod", "dollar$x", "quote'd"):
        module = root / name
        (module / "target" / "classes" / "p").mkdir(parents=True)
        (module / "pom.xml").write_text("<project/>")
        (module / "target" / "classes" / "p" / "A.class").write_bytes(b"\xca\xfe")
        (module / "target" / "m.jar").write_bytes(b"PK")
        (module / "target" / "surefire-reports").mkdir()
        (module / "src" / "test").mkdir(parents=True)
    bare = root / "bare"
    bare.mkdir()
    (bare / "pom.xml").write_text("<project/>")
    (root / "linked").symlink_to(root / "core")
    return root


@pytest.mark.parametrize("fault", [None, "cut", "marker", "exit"])
def test_the_module_scan_is_the_same_with_probes_asked_together(tmp_path, fault):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    _modules(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator)

    validator._probe_many = lambda commands: {}
    one_by_one = validator.scan_modules(PROJECT, "maven")
    singles = len(container.commands)
    del validator._probe_many

    container.commands.clear()
    container.rewrite = _fail_batches(fault) if fault else None
    together = validator.scan_modules(PROJECT, "maven")

    assert together == one_by_one
    paths = {record["path"]: record for record in one_by_one}
    assert paths["core"]["class_count"] == 1 and paths["bare"]["class_count"] == 0
    assert paths["core"]["report_dirs"] and not paths["bare"]["report_dirs"]
    if fault is None:
        assert len(container.commands) < singles / 2


def test_each_probe_answered_together_is_its_own_commands_answer(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = _modules(workspace)
    (root / "core" / "target" / "maven-archiver").mkdir()
    (root / "core" / "target" / "maven-archiver" / "pom.properties").write_bytes(
        b"version=1.0\nname=caf\xe9\n"
    )
    commands = []
    for name in ("core", "my mod", "dollar$x", "quote'd", "bare", "linked", "missing"):
        module = f"{PROJECT}/{name}"
        commands += [
            f"cat {module}/target/maven-archiver/pom.properties 2>/dev/null",
            f"test -d {module}/src/main/java && echo EXISTS",
            f"find {module}/src/test -name '*.java' -type f 2>/dev/null | wc -l",
            f"test -d {module}/src/test && echo EXISTS",
        ]
    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    alone = [validator._execute_command_with_logging(command) for command in commands]
    container.commands.clear()
    with validator._probes_answered_together(commands):
        together = [validator._execute_command_with_logging(command) for command in commands]
    assert together == alone
    assert sum("SAG_PROBES_END_V1" in c for c in container.commands) == 1
    # Asked again outside, every probe runs on its own again.
    assert [validator._execute_command_with_logging(c) for c in commands] == alone


# --- version probes -----------------------------------------------------------


class _Maven:
    """A container with one Maven, found both under /opt and on PATH."""

    def __init__(self):
        self.commands = []

    def execute_command(self, command, **kwargs):
        self.commands.append(command)
        if command.startswith("test -x"):
            return {"exit_code": 0, "output": "EXISTS"}
        if command.startswith("find /workspace /tmp /opt"):
            return {"exit_code": 0, "output": "/opt/apache-maven-3.9.9/bin/mvn"}
        if command.startswith("command -v"):
            return {"exit_code": 0, "output": "/opt/apache-maven-3.9.9/bin/mvn"}
        if command.endswith("-version"):
            return {"exit_code": 0, "output": "Apache Maven 3.9.9 (abc)"}
        return {"exit_code": 1, "output": ""}


def test_one_resolution_asks_each_executable_its_version_once(monkeypatch):
    maven = _Maven()
    manager = ToolchainManager(maven)
    monkeypatch.setattr(manager, "_env_overlay_snapshot", lambda: None)
    spec = ToolchainSpec(name="maven", executable="mvn", prefer_wrapper=False)

    first = manager.resolve(spec)
    versions = [c for c in maven.commands if c.endswith("-version")]
    executables = [c for c in maven.commands if c.startswith("test -x")]
    manager.resolve(spec)

    assert first.candidate.path == "/opt/apache-maven-3.9.9/bin/mvn"
    assert first.candidate.version == "3.9.9"
    assert len(versions) == 1 and len(executables) == 1
    # A second resolution asks again: nothing is kept between two of them.
    assert len([c for c in maven.commands if c.endswith("-version")]) == 2


# --- after review: budgets, frames, sizes, nesting, the other probes -----------


def _project_commands(container):
    """The commands other than the overlay read that precedes each one."""
    return [c for c in container.commands if "env_overlay.json; then printf" not in c]


@pytest.mark.parametrize("total", [32, 40, 56, 80])
def test_the_document_map_is_the_same_when_the_total_budget_runs_out_mid_list(
    tmp_path, small_files, monkeypatch, total
):
    """A file that fits the per-file bound but not the remaining total is read
    under the remaining total, batched or not, and nothing past it is opened."""
    monkeypatch.setattr(document_map, "MAX_FILE_BYTES", 16)
    monkeypatch.setattr(document_map, "MAX_TOTAL_BYTES", total)
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = workspace / "proj"
    root.mkdir(parents=True)
    for name, size in (("a.md", 16), ("b.md", 12), ("c.md", 12), ("d.md", 16), ("e.md", 4)):
        (root / name).write_text("x" * size)
    execute = orchestrator.execute_control_command

    container.rewrite = _fail_batches("off")
    one_by_one = discover_document_map(execute, PROJECT, target_sha="a" * 40)
    container.rewrite = None
    container.commands.clear()
    batched = discover_document_map(execute, PROJECT, target_sha="a" * 40)

    assert _map_payload(batched) == _map_payload(one_by_one)
    if total >= 32:
        assert any(BATCH_MARK in c for c in container.commands)


def _swap_one_frame(index):
    """Change the content of frame ``index`` of a batched reply, markers intact."""

    def rewrite(command, stdout, stderr, code):
        if BATCH_MARK not in command and "SAG_PROBES_END_V1" not in command:
            return stdout, stderr, code
        lines = stdout.split(b"\n")
        fields = lines[index].split(b"\t")
        # Same length, same framing, other bytes: only the digest tells.
        fields[-1] = (b"AAAA" if fields[-1][:4] != b"AAAA" else b"BBBB") + fields[-1][4:]
        lines[index] = b"\t".join(fields)
        return b"\n".join(lines), stderr, code

    return rewrite


def test_one_altered_frame_falls_back_for_that_file_alone(tmp_path):
    from sag.runtime.container_io import read_container_prefix, read_container_prefixes

    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = workspace / "proj"
    root.mkdir(parents=True)
    paths = []
    for index in range(5):
        (root / f"f{index}.txt").write_text(f"file {index}\n" * 20)
        paths.append(f"{PROJECT}/f{index}.txt")
    execute = orchestrator.execute_control_command
    container.rewrite = _swap_one_frame(2)
    answers = read_container_prefixes(execute, [(p, 64) for p in paths], batch_bytes=4096)
    container.rewrite = None

    assert answers[2] is None
    for index in (0, 1, 3, 4):
        assert answers[index] == read_container_prefix(execute, paths[index], max_bytes=64)


def test_more_than_one_batch_of_files_identities_and_probes_is_the_same(tmp_path):
    from sag.runtime.container_io import (
        PREFIX_BATCH_ARGV_BYTES,
        container_file_identities,
        read_container_prefix,
        read_container_prefixes,
    )
    import hashlib

    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = workspace / "proj"
    root.mkdir(parents=True)
    paths = []
    (root / ("d" * 200)).mkdir()
    for index in range(401):
        # Long names, so the names alone pass the command-line bound too.
        name = "d" * 200 + f"/{index:03d}-" + "n" * 200 + ".txt"
        (root / name).write_text(f"{index}\n")
        paths.append(f"{PROJECT}/{name}")
    assert sum(len(p) for p in paths[:200]) > PREFIX_BATCH_ARGV_BYTES
    execute = orchestrator.execute_control_command

    container.commands.clear()
    batched = read_container_prefixes(execute, [(p, 16) for p in paths], batch_bytes=1 << 20)
    batches = list(container.commands)
    assert batched == [read_container_prefix(execute, p, max_bytes=16) for p in paths]
    assert 3 <= len(batches) <= 10
    # No command's names pass the command-line bound (the script aside).
    assert all(len(c) < PREFIX_BATCH_ARGV_BYTES + 4096 for c in batches)

    container.commands.clear()
    identities = container_file_identities(execute, paths)
    assert 3 <= len(container.commands) <= 10
    assert all(len(c) < PREFIX_BATCH_ARGV_BYTES + 4096 for c in container.commands)
    assert identities == [
        (len(f"{i}\n"), hashlib.sha256(f"{i}\n".encode()).hexdigest()) for i in range(401)
    ]

    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    commands = [f"test -f '{p}' && echo EXISTS" for p in paths[:210]] + [
        f"test -f '{PROJECT}/missing-{i}' && echo EXISTS" for i in range(5)
    ]
    alone = [validator._execute_command_with_logging(c) for c in commands]
    container.commands.clear()
    with validator._probes_answered_together(commands):
        together = [validator._execute_command_with_logging(c) for c in commands]
    assert together == alone
    # Three batches, cut by the script bound before the count (a command is
    # one argv string, and Linux refuses one of 128 KiB), and no probe asked
    # on its own.
    assert sum("SAG_PROBES_END_V1" in c for c in container.commands) == 3
    assert len(_project_commands(container)) == 3
    bound = physical_validator.PROBE_BATCH_SCRIPT_BYTES
    assert max(len(c) for c in container.commands) > bound - 1024
    assert all(len(c) < bound + 4096 for c in container.commands)

    # Short probes are cut by the count: two batches, and none on its own.
    commands = [f"test -f '{PROJECT}/missing-{i}' && echo EXISTS" for i in range(5, 210)]
    assert len(commands) > physical_validator.PROBE_BATCH_SIZE
    alone = [validator._execute_command_with_logging(c) for c in commands]
    container.commands.clear()
    with validator._probes_answered_together(commands):
        together = [validator._execute_command_with_logging(c) for c in commands]
    assert together == alone
    assert sum("SAG_PROBES_END_V1" in c for c in container.commands) == 2
    assert len(_project_commands(container)) == 2


@pytest.mark.parametrize("fault", ["exit", "cut", "lost", "swapped"])
def test_an_identity_answer_that_does_not_verify_reads_every_file_again(
    tmp_path, monkeypatch, fault
):
    monkeypatch.setattr(physical_validator, "REPORT_READ_MAX_BYTES", 1 << 20)
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    directory, _paths = _reports(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    plain = [f"{REPORTS}/{n}" for n in ("TEST-a.xml", "TEST-latin.xml", "TEST-over.xml")]
    validator._report_file_outputs(plain)
    (directory / "TEST-over.xml").write_text(_report("over", 31))

    def rewrite(command, stdout, stderr, code):
        if "SAG_FILE_IDENTITY_V1" not in command:
            return stdout, stderr, code
        lines = stdout.split(b"\n")
        if fault == "exit":
            return stdout, stderr, 1
        if fault == "cut":
            return stdout[: len(stdout) // 2], stderr, code
        if fault == "lost":
            return b"\n".join(lines[1:]), stderr, code
        lines[0], lines[1] = lines[1], lines[0]
        return b"\n".join(lines), stderr, code

    container.rewrite = rewrite
    container.commands.clear()
    second = validator._report_file_outputs(plain)
    container.rewrite = None

    assert second == _cat_outputs(validator, plain)
    reads = [c for c in container.commands if BATCH_MARK in c]
    assert reads and all(name in reads[0] for name in ("TEST-a.xml", "TEST-latin.xml"))


def test_a_probe_answer_is_taken_once_and_never_outlives_its_block(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = _modules(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator)
    core = f"test -d {PROJECT}/core/src/main && echo EXISTS"
    bare = f"test -d {PROJECT}/bare/src/main && echo EXISTS"
    other = f"test -d {PROJECT}/my\\ mod/src/main && echo EXISTS"

    with validator._probes_answered_together([core, bare]):
        assert validator._execute_command_with_logging(core)["exit_code"] == 1
        (root / "core" / "src" / "main").mkdir(parents=True)
        # Asked twice: the second runs on its own, and sees the change.
        assert validator._execute_command_with_logging(core)["exit_code"] == 0
        # Nested: an answer taken inside is gone from the outer block too.
        with validator._probes_answered_together([bare, other]):
            assert validator._execute_command_with_logging(bare)["exit_code"] == 1
        (root / "bare" / "src" / "main").mkdir(parents=True)
        assert validator._execute_command_with_logging(bare)["exit_code"] == 0
    (root / "my mod" / "src" / "main").mkdir(parents=True)
    # Asked inside, never taken: not answered after the block.
    assert validator._execute_command_with_logging(other)["exit_code"] == 0


def _leaves(workspace):
    root = _modules(workspace)
    from sag.agent.physical_validator import _MavenReactorRecord, _MavenReactorSnapshot

    pom = (
        "<project><groupId>g</groupId><artifactId>{}</artifactId>"
        "<packaging>jar</packaging></project>"
    )
    records = []
    for name in ("core", "my mod", "dollar$x", "quote'd", "bare"):
        (root / name / "pom.xml").write_text(pom.format(name.replace("$", "").replace("'", "")))
        records.append(_MavenReactorRecord(f"{PROJECT}/{name}", pom.format(name), False))
    (root / "core" / "src" / "main" / "java" / "p").mkdir(parents=True)
    (root / "core" / "src" / "main" / "java" / "p" / "A.java").write_text("class A {}")
    (root / "core" / "target" / "maven-archiver").mkdir()
    (root / "core" / "target" / "maven-archiver" / "pom.properties").write_text("version=1.2\n")
    return _MavenReactorSnapshot(records=tuple(records), complete=True)


def test_the_expected_artifact_walk_is_the_same_with_probes_asked_together(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    snapshot = _leaves(workspace)
    validator = PhysicalValidator(docker_orchestrator=orchestrator, project_path="/workspace")

    validator._probe_many = lambda commands: {}
    one_by_one = validator._parse_maven_expected_artifacts(PROJECT, snapshot=snapshot)
    singles = _project_commands(container)
    container.commands.clear()
    verified_alone = validator._verify_expected_artifacts(PROJECT, list(one_by_one))
    singles_verify = _project_commands(container)
    del validator._probe_many

    container.commands.clear()
    together = validator._parse_maven_expected_artifacts(PROJECT, snapshot=snapshot)
    walk = _project_commands(container)
    container.commands.clear()
    verified = validator._verify_expected_artifacts(PROJECT, list(together))

    assert list(together) == list(one_by_one) and list(together)
    assert verified == verified_alone
    # The three per-leaf kinds are each one batch; no leaf asks them alone
    # (the drift a template change would cause shows up here).
    kinds = ("maven-archiver/pom.properties", "/src/main/java && echo", "-name '*.java'")
    assert sum("SAG_PROBES_END_V1" in c for c in walk) == 3
    alone = [c for c in walk if "SAG_PROBES_END_V1" not in c and any(k in c for k in kinds)]
    # Only the unquoted names the shell itself rejects (a space, an unpaired
    # quote: an error on stderr) are asked on their own, as before.
    assert alone and all("my mod" in c or "quote'd" in c for c in alone)
    assert any(any(k in c for k in kinds) for c in singles) and len(walk) < len(singles)
    assert len(_project_commands(container)) == 1 < len(singles_verify)


def test_modules_without_reports_are_the_same_with_probes_asked_together(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = _modules(workspace)
    (root / "pom.xml").write_text(
        "<project>\n<modules>\n<module>core</module>\n<module>my mod</module>\n"
        "<module>bare</module>\n<module>gone</module>\n</modules>\n</project>\n"
    )
    (root / "core" / "target" / "surefire-reports" / "TEST-x.xml").write_text("<testsuite/>")
    validator = PhysicalValidator(docker_orchestrator=orchestrator)

    validator._probe_many = lambda commands: {}
    one_by_one = validator._check_modules_without_tests(PROJECT, [])
    singles = len(_project_commands(container))
    del validator._probe_many
    container.commands.clear()
    together = validator._check_modules_without_tests(PROJECT, [])

    assert together == one_by_one and "bare" in together and "core" not in together
    assert len(_project_commands(container)) == singles - 3


def test_the_reactor_walk_is_the_same_with_each_level_asked_together(tmp_path):
    orchestrator, container, workspace = local_orchestrator(tmp_path)
    root = workspace / "proj"
    children = ["core", "my mod", "api", "linked", "gone"]
    root.mkdir(parents=True)
    (root / "pom.xml").write_text(
        "<project><packaging>pom</packaging><modules>"
        + "".join(f"<module>{c}</module>" for c in children)
        + "</modules></project>"
    )
    for name in ("core", "my mod", "api"):
        (root / name).mkdir()
        (root / name / "pom.xml").write_text("<project><artifactId>x</artifactId></project>")
    (root / "linked").symlink_to(root / "core")
    validator = PhysicalValidator(docker_orchestrator=orchestrator, project_path="/workspace")

    validator._probe_many = lambda commands: {}
    one_by_one = validator._bounded_maven_reactor(PROJECT)
    singles = sum("realpath -e" in c for c in container.commands)
    del validator._probe_many
    container.commands.clear()
    together = validator._bounded_maven_reactor(PROJECT)
    batched = sum("realpath -e" in c for c in container.commands)

    assert together == one_by_one
    assert len(one_by_one.records) == 4 and "maven_module_unresolved" in one_by_one.conflicts
    assert batched < singles
