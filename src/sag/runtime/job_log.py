"""Read a detached job's log, never the whole of one above a fixed size.

A job's log is read at settlement (the receipt's parsers and output hash) and
when a finished job's result is collected (the build tools' analysis and the
output store). Both used to ``cat`` the whole file under a 120 s limit. iotdb's
533 MB log took that limit four times over, nine minutes of budget, and every
read ended without the log.

What the callers need from a log:

- Maven's reactor summary and its BUILD SUCCESS/FAILURE lines, which are at its
  end, and every ``Building <module> [i/n]`` header, ``Scanning for projects``
  line and CI step marker, which are spread over the whole log: the reactor's
  scope check needs all of them to accept the summary's module list.
- Gradle's task rows (module outcomes and cache hits), which are spread over
  the whole log.
- A failure summary and the error lines around it, at its end.
- The console ``Tests run`` totals, which are sums over the whole log.
- The output store's copy and the benchmark export, which store the text read
  and must say it is not the whole log.

So a log up to ``LIMIT_BYTES`` is read whole, exactly as before. A larger one is
read as its first ``HEAD_BYTES`` and its last ``TAIL_BYTES`` with one line
between them stating the size and what was not read. Beside that text, one
more bounded pass (``scope_command``), run only for the callers that parse a
module list, keeps only the lines the module-list parsers read, from the
whole log; the parsers run on those lines followed by
the tail (``JobLog.scope_text``). When that pass fails or its output is too
large, there is no scope text and the module list is withheld with the reason
``job_log_truncated``. A count summed over the text read is not presented as
the build's, and a log read in part is never exported as complete.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

LIMIT_BYTES = 16 * 1024 * 1024
HEAD_BYTES = 1024 * 1024
TAIL_BYTES = LIMIT_BYTES - HEAD_BYTES
_SEPARATOR = "SAG_JOB_LOG_MIDDLE_NOT_READ"
READ_TIMEOUT_SECONDS = 120
# The lines the module-list parsers read: Gradle's task rows, and Maven's
# project headers, scans, results, summary headers and CI step markers. A
# loose match on purpose (ANSI colours may sit inside `[INFO]`); the parsers
# themselves decide what each line is.
SCOPE_PATTERN = (
    r"^>[[:space:]]*Task[[:space:]]|Scanning for projects|Building |"
    r"BUILD (SUCCESS|FAILURE)|Reactor Summary|##\[(end)?group\]"
)
SCOPE_MAX_BYTES = 8 * 1024 * 1024
# The receipt's stated reason when a module list could not be read whole.
JOB_LOG_TRUNCATED = "job_log_truncated"
_OMISSION = re.compile(
    r"^\[SAG: this log is (\d+) bytes; only its first (\d+) and last (\d+) bytes "
    r"were read, the (\d+) bytes between them were not\]$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class JobLog:
    """The text read from a job log, and whether it is all of the log.

    ``scope_text`` is what the module-list parsers read: the whole text for a
    log read whole; for a truncated one, every scope line of the whole log up
    to where the tail starts, then the tail's whole lines; None when that
    could not be read.
    """

    text: str
    size_bytes: Optional[int] = None
    truncated: bool = False
    scope_text: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.truncated and self.scope_text is None:
            object.__setattr__(self, "scope_text", self.text)

    @property
    def omitted_bytes(self) -> int:
        if not self.truncated or self.size_bytes is None:
            return 0
        return max(self.size_bytes - HEAD_BYTES - TAIL_BYTES, 0)


def omission_line(size_bytes: int) -> str:
    """The line that stands where the log's middle was not read."""

    omitted = max(size_bytes - HEAD_BYTES - TAIL_BYTES, 0)
    return (
        f"[SAG: this log is {size_bytes} bytes; only its first {HEAD_BYTES} and last "
        f"{TAIL_BYTES} bytes were read, the {omitted} bytes between them were not]"
    )


def truncated_log_size(text: Any) -> Optional[int]:
    """The real size of the log a text was read from in part, or None.

    Every text ``read_job_log`` returns for a log above the bound carries the
    omission line; a text without one was read whole.
    """

    if not isinstance(text, str):
        return None
    for match in _OMISSION.finditer(text):
        size, head, tail, omitted = (int(group) for group in match.groups())
        if size == head + tail + omitted:
            return size
    return None


def size_command(path: str) -> str:
    return f"wc -c < {shlex.quote(path)}"


def whole_command(path: str) -> str:
    return f"cat {shlex.quote(path)}"


def bounded_command(path: str) -> str:
    quoted = shlex.quote(path)
    return (
        f"head -c {HEAD_BYTES} {quoted}; printf '\\n{_SEPARATOR}\\n'; "
        f"tail -c {TAIL_BYTES} {quoted}"
    )


def scope_command(path: str) -> str:
    """Every scope line of the log with its byte offset, bounded.

    ``grep`` finding no line exits 1, which is an answer; any other failure,
    or output above the bound (``head`` then ends the pipe), is not.
    """

    quoted = shlex.quote(path)
    return (
        "set -o pipefail; { LC_ALL=C grep -a -b -E -e "
        f"{shlex.quote(SCOPE_PATTERN)} -- {quoted}; rc=$?; "
        '[ "$rc" -le 1 ] || exit "$rc"; } | head -c '
        f"{SCOPE_MAX_BYTES + 1}"
    )


def scope_text(output: str, tail: str, size_bytes: int) -> Optional[str]:
    """The scope lines before the tail, then the tail's whole lines.

    The tail starts at byte ``size_bytes - TAIL_BYTES``, usually inside a
    line; that line's start is before it, so the scope pass already holds it
    if it is a scope line, and the tail's first fragment is dropped. A scope
    line starting exactly at the tail's first byte is in the pass too.
    """

    if len(output.encode("utf-8", "replace")) > SCOPE_MAX_BYTES:
        return None
    tail_start = size_bytes - TAIL_BYTES
    before = []
    # grep ends a line at "\n" only; a carriage return (Maven's download
    # progress without -B) or any other character Python also treats as a
    # line end stays inside the line it was printed in.
    for line in output.split("\n"):
        if not line:
            continue
        offset, separator, text = line.partition(":")
        if not separator or not offset.isdigit():
            return None
        if int(offset) <= tail_start:
            before.append(text)
    _fragment, newline, rest = tail.partition("\n")
    rest = rest if newline else ""
    if rest and not rest.endswith("\n"):
        rest += "\n"
    return "".join(f"{text}\n" for text in before) + rest


def truncated_scope_omission() -> dict:
    """The receipt's statement that the module list was withheld, and why."""

    return {"field": "module_outcomes", "status": "unavailable", "reasons": [JOB_LOG_TRUNCATED]}


def scope_of(result: Mapping[str, Any]) -> Optional[str]:
    """The text a tool's module-list parsers read from a collected result.

    The whole output for a log read whole; for a truncated log, the scope text
    collected beside it, or None when there is none.
    """

    if not result.get("log_truncated"):
        return str(result.get("full_output") or result.get("output") or "")
    scope = result.get("log_scope")
    return scope if isinstance(scope, str) else None


def parse_size(result: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not isinstance(result, Mapping) or result.get("exit_code") != 0:
        return None
    text = str(result.get("output") or "").strip()
    return int(text) if text.isdigit() else None


def bounded_text(output: str, size_bytes: int) -> Optional[str]:
    """Join the head and the tail around the omission line, or None if malformed."""

    parts = _bounded_parts(output)
    if parts is None:
        return None
    head, tail = parts
    return f"{head}\n{omission_line(size_bytes)}\n{tail}"


def _bounded_parts(output: str) -> Optional[tuple]:
    head, separator, tail = output.partition(f"\n{_SEPARATOR}\n")
    return (head, tail) if separator else None


def read_job_log(
    execute: Callable[..., Optional[Mapping[str, Any]]],
    path: str,
    *,
    size_bytes: Optional[int] = None,
    succeeded: Callable[[Mapping[str, Any]], bool],
    with_scope: bool = False,
) -> Optional[JobLog]:
    """Read ``path`` whole when it is small enough, else its head and tail.

    ``size_bytes`` is a size the caller already observed (a terminal poll
    reports one); without it the size is read first. A log whose size cannot
    be read is read whole, as before, since nothing says it is large.
    None means the log could not be read.

    ``with_scope`` runs the scope pass over a truncated log. It reads the
    whole log once more, so only a caller that parses a module list asks for
    it; for any other caller a truncated log's ``scope_text`` is None.
    """

    if size_bytes is None:
        size_bytes = parse_size(_run(execute, size_command(path), timeout=15))
    if size_bytes is None or size_bytes <= LIMIT_BYTES:
        result = _run(execute, whole_command(path), timeout=READ_TIMEOUT_SECONDS)
        if result is None or not succeeded(result):
            return None
        return JobLog(str(result.get("output") or ""), size_bytes, False)
    result = _run(execute, bounded_command(path), timeout=READ_TIMEOUT_SECONDS)
    if result is None or not succeeded(result):
        return None
    output = str(result.get("output") or "")
    text = bounded_text(output, size_bytes)
    parts = _bounded_parts(output)
    if text is None or parts is None:
        return None
    scope = None
    if with_scope:
        scope_result = _run(execute, scope_command(path), timeout=READ_TIMEOUT_SECONDS)
        if scope_result is not None and succeeded(scope_result):
            scope = scope_text(str(scope_result.get("output") or ""), parts[1], size_bytes)
    return JobLog(text, size_bytes, True, scope)


def _run(
    execute: Callable[..., Optional[Mapping[str, Any]]], command: str, *, timeout: int
) -> Optional[Mapping[str, Any]]:
    try:
        try:
            result = execute(command, workdir=None, timeout=timeout, truncate_output=False)
        except TypeError:
            result = execute(command)
    except Exception:
        return None
    return result if isinstance(result, Mapping) else {}


def withhold_truncated_log_counts(
    analysis: dict,
    result: Mapping[str, Any],
    *,
    counts_key: str,
    derived_keys: tuple = (),
) -> None:
    """A console test total summed over a truncated log is not the build's total.

    When the counts came from the log (not from the invocation's report XML)
    and the log was read in part, the partial sum is kept under
    ``log_<counts_key>`` and not presented as the count; so is every count
    taken from the same sum (``derived_keys``, such as Maven's failure and
    error counts), since failures printed in the unread middle are not in it.
    """

    if not result.get("log_truncated"):
        return
    analysis["log_truncated"] = True
    analysis["log_size_bytes"] = result.get("log_size_bytes")
    if analysis.get("test_stats_basis") != "stdout_summary":
        return
    for key in (counts_key, *derived_keys):
        analysis[f"log_{key}"] = analysis.get(key)
        analysis[key] = None
    analysis["test_stats_basis"] = "truncated_log_summary"


def truncated_log_note(analysis: Mapping[str, Any]) -> str:
    """The sentence a tool's result carries when its log was read in part."""

    if not analysis.get("log_truncated"):
        return ""
    size = analysis.get("log_size_bytes")
    size_text = f"{size} bytes" if isinstance(size, int) else "larger than the read bound"
    return (
        f"The job log is {size_text}; only its first and last parts were read, so "
        "counts from the console summary are not shown."
    )


__all__ = [
    "HEAD_BYTES",
    "JOB_LOG_TRUNCATED",
    "JobLog",
    "LIMIT_BYTES",
    "SCOPE_MAX_BYTES",
    "TAIL_BYTES",
    "omission_line",
    "read_job_log",
    "scope_of",
    "truncated_log_note",
    "truncated_log_size",
    "truncated_scope_omission",
    "withhold_truncated_log_counts",
]
