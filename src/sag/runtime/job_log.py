"""Read a detached job's log, never the whole of one above a fixed size.

A job's log is read at settlement (the receipt's parsers and output hash) and
when a finished job's result is collected (the build tools' analysis and the
output store). Both used to ``cat`` the whole file under a 120 s limit. iotdb's
533 MB log took that limit four times over, nine minutes of budget, and every
read ended without the log.

What the callers need from a log:

- Maven's reactor summary and its BUILD SUCCESS/FAILURE lines, which are at its
  end.
- A failure summary and the error lines around it, at its end.
- Gradle's task rows (module outcomes and cache hits), which are spread over
  the whole log, and the console ``Tests run`` totals, which are sums over it.
- The output store's preserved copy, which is itself bounded.

So a log up to ``LIMIT_BYTES`` is read whole, exactly as before; a larger one is
read as its first ``HEAD_BYTES`` and its last ``TAIL_BYTES`` with one line
between them stating the size and what was not read. Whatever is parsed from
such a text is partial, and callers say so: a count taken from it is not
presented as complete.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

LIMIT_BYTES = 16 * 1024 * 1024
HEAD_BYTES = 1024 * 1024
TAIL_BYTES = LIMIT_BYTES - HEAD_BYTES
_SEPARATOR = "SAG_JOB_LOG_MIDDLE_NOT_READ"
READ_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class JobLog:
    """The text read from a job log, and whether it is all of the log."""

    text: str
    size_bytes: Optional[int] = None
    truncated: bool = False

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


def parse_size(result: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not isinstance(result, Mapping) or result.get("exit_code") != 0:
        return None
    text = str(result.get("output") or "").strip()
    return int(text) if text.isdigit() else None


def bounded_text(output: str, size_bytes: int) -> Optional[str]:
    """Join the head and the tail around the omission line, or None if malformed."""

    head, separator, tail = output.partition(f"\n{_SEPARATOR}\n")
    if not separator:
        return None
    return f"{head}\n{omission_line(size_bytes)}\n{tail}"


def read_job_log(
    execute: Callable[..., Optional[Mapping[str, Any]]],
    path: str,
    *,
    size_bytes: Optional[int] = None,
    succeeded: Callable[[Mapping[str, Any]], bool],
) -> Optional[JobLog]:
    """Read ``path`` whole when it is small enough, else its head and tail.

    ``size_bytes`` is a size the caller already observed (a terminal poll
    reports one); without it the size is read first. A log whose size cannot
    be read is read whole, as before, since nothing says it is large.
    None means the log could not be read.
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
    text = bounded_text(str(result.get("output") or ""), size_bytes)
    if text is None:
        return None
    return JobLog(text, size_bytes, True)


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
    analysis: dict, result: Mapping[str, Any], *, counts_key: str
) -> None:
    """A console test total summed over a truncated log is not the build's total.

    When the counts came from the log (not from the invocation's report XML)
    and the log was read in part, the partial sum is kept under
    ``log_<counts_key>`` and not presented as the count.
    """

    if not result.get("log_truncated"):
        return
    analysis["log_truncated"] = True
    if analysis.get("test_stats_basis") != "stdout_summary":
        return
    analysis[f"log_{counts_key}"] = analysis.get(counts_key)
    analysis[counts_key] = None
    analysis["test_stats_basis"] = "truncated_log_summary"


__all__ = [
    "HEAD_BYTES",
    "JobLog",
    "LIMIT_BYTES",
    "TAIL_BYTES",
    "omission_line",
    "read_job_log",
    "withhold_truncated_log_counts",
]
