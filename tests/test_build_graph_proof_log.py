"""The run log says how each module-graph question was answered.

`BuildGraphProofs.prove` counted walks, reuse checks and reuses and wrote
nothing, so a live run could not show whether the proof was reused. Each
question now writes one line at the session log's level, and a verified walk
that keeps no record, or keeps one whose reuse check is too long to send,
writes one more saying why.
"""

from __future__ import annotations

import re

import pytest
from loguru import logger
from test_build_graph_proof_reuse import (
    ROOT,
    ChangingDuringWalkOrchestrator,
    _ask,
    _reactor,
)

from sag.agent import forced_build_graph


@pytest.fixture
def lines():
    said = []
    handle = logger.add(
        lambda message: said.append(message.record["message"]),
        level="INFO",
        filter=lambda record: record["name"] == "sag.agent.forced_build_graph",
    )
    try:
        yield said
    finally:
        logger.remove(handle)


def _question_lines(said):
    return [line for line in said if line.startswith("Module-graph question")]


def _seconds(line):
    return re.search(r"; (\d+\.\d\d) s;", line)


def test_a_first_walk_says_it_had_no_record(lines):
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()

    _ask(proofs, orch)

    (line,) = _question_lines(lines)
    assert f"maven at {ROOT}" in line
    assert "answered by a full walk (no record to reuse)" in line
    probes = re.search(r"; (\d+) recorded probes;", line)
    assert probes and int(probes.group(1)) > 0
    assert _seconds(line)
    assert line.endswith("totals: 1 walks, 0 reuse checks, 0 reuses.")


def test_a_reuse_says_it_was_reused(lines):
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    _ask(proofs, orch)

    line = _question_lines(lines)[-1]
    assert "answered by reusing the recorded proof (the reuse check found it unchanged)" in line
    assert _seconds(line)
    assert line.endswith("totals: 1 walks, 1 reuse checks, 1 reuses.")


def test_a_walk_after_a_changed_check_says_so(lines):
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)
    orch.files[f"{ROOT}/core/pom.xml"] += "<!-- changed -->"

    _ask(proofs, orch)

    line = _question_lines(lines)[-1]
    assert "answered by a full walk (the reuse check found it changed)" in line
    assert line.endswith("totals: 2 walks, 1 reuse checks, 0 reuses.")


def test_a_walk_after_a_check_that_could_not_run_says_so(lines):
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)
    orch.fail_reuse_check = True

    _ask(proofs, orch)

    line = _question_lines(lines)[-1]
    assert "answered by a full walk (the reuse check did not run to an answer)" in line


def test_a_fresh_walk_says_it_was_asked_fresh(lines):
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()
    _ask(proofs, orch)

    _ask(proofs, orch, fresh=True)

    line = _question_lines(lines)[-1]
    assert "answered by a full walk (asked fresh)" in line
    assert line.endswith("totals: 2 walks, 0 reuse checks, 0 reuses.")


def test_a_walk_with_two_answers_for_one_probe_says_it_keeps_no_record(lines):
    orch = ChangingDuringWalkOrchestrator(dict(_reactor().files))
    proofs = forced_build_graph.BuildGraphProofs()

    assert _ask(proofs, orch).verified

    assert any(
        "keeps no record" in line and "one probe got two answers during the walk" in line
        for line in lines
    ), lines


def test_a_walk_whose_check_would_be_too_long_says_its_record_cannot_be_reused(
    lines, monkeypatch
):
    monkeypatch.setattr(forced_build_graph, "_MAX_REUSE_CHECK_COMMAND_CHARS", 100)
    orch = _reactor()
    proofs = forced_build_graph.BuildGraphProofs()

    assert _ask(proofs, orch).verified
    _ask(proofs, orch)

    said = [line for line in lines if "keeps a record that cannot be reused" in line]
    assert said and re.search(
        r"the reuse check command would be \d+ characters, above the bound of 100", said[0]
    )
    # What is recorded is unchanged: the record is kept, its reuse check is
    # counted and cannot run, and the second question walks again.
    assert (proofs.walks, proofs.reuse_checks, proofs.reuses) == (2, 1, 0)
    assert (
        "answered by a full walk (the reuse check did not run to an answer)"
        in _question_lines(lines)[-1]
    )


def test_an_unavailable_walk_says_what_it_found(lines):
    orch = _reactor()
    orch.files[f"{ROOT}/pom.xml"] = orch.files[f"{ROOT}/pom.xml"].replace("core", "../outside")
    proofs = forced_build_graph.BuildGraphProofs()

    _ask(proofs, orch)

    (line,) = _question_lines(lines)
    assert "not verified (" in line
