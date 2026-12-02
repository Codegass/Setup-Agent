"""Every Python module under src/ has a name the repository's .gitignore keeps.

A module whose name an ignore rule matches (`test_*.py`, `debug_*.py`, ...)
exists only in the working directory it was written in: a commit, a merge or a
fresh checkout does not carry it, and every import of it fails there while the
suite in the original directory stays green. The rule is read from .gitignore
itself, so a new pattern is covered too.
"""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ignored_python_names():
    patterns = []
    for raw in (ROOT / ".gitignore").read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "!")) or "/" in line:
            continue
        if line.endswith(".py"):
            patterns.append(line)
    return patterns


def test_the_ignore_rules_for_python_names_are_read():
    assert "test_*.py" in _ignored_python_names()


def test_no_module_under_src_has_a_name_an_ignore_rule_matches():
    patterns = _ignored_python_names()
    ignored = sorted(
        str(path.relative_to(ROOT))
        for path in (ROOT / "src").rglob("*.py")
        if "__pycache__" not in path.parts
        and any(fnmatch(path.name, pattern) for pattern in patterns)
    )

    assert ignored == []
