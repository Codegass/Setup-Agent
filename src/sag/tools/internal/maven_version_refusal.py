"""Whether Maven's own version contract is what ended a build.

The JDK hold (`java_hold.py`) is released by a dispatched build on the held
JDK that did not succeed. A build an enforcer `requireMavenVersion` rule
refused stopped because of the Maven that ran it, not the JDK it ran on, so
it does not release the hold. The Maven tool's error code for it,
MAVEN_VERSION_ERROR, is not enough to say so: the handler assigns that code
whenever the enforcer's Maven line is anywhere in the log, and an enforcer
rule that does not stop the build (`<fail>false</fail>`, a WARN-level rule, a
module beside independent ones under --fail-at-end) prints that line too,
after which the build may compile and fail on the held JDK.

One reading of the log decides it, used at every place that records a build
without success (the Maven tool, the build facade, a detached build's exit):
`maven_version_contract_ended_build`. The failures the error handler reads
after the Maven contract, each of which then names the build's failure
instead, are defined here once so the handler and this reading agree.
"""

from __future__ import annotations

import re
from typing import Any, Optional

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Maven Enforcer uses the same "allowed range" wording for RequireMavenVersion
# and RequireJavaVersion, so Maven's identity and its range must be on one line.
_MAVEN_RANGE_RE = re.compile(
    r"(?im)^.*Detected\s+Maven\s+Version\s*:?"
    r"[^\r\n]*?\ballowed\s+range\s+"
    r"([\[\(][^\]\)\r\n]+[\]\)])"
)
_DETECTED_MAVEN_RE = re.compile(r"Detected Maven Version:\s*([0-9]+(?:\.[0-9]+){0,3})\b")
# `[ERROR] Failed to execute goal org.apache.maven.plugins:maven-enforcer-plugin:3.6.3:enforce ...`
_FAILED_GOAL_RE = re.compile(r"Failed to execute goal\s+(\S+)")
_TEST_FAILURE_COUNT_RE = re.compile(
    r"Tests run:\s*\d+,\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)", re.IGNORECASE
)


def strip_ansi(output: Any) -> str:
    return _ANSI_RE.sub("", str(output or ""))


def maven_version_range(output: Any) -> Optional[str]:
    """The Maven version range the enforcer states the build requires, or None."""
    match = _MAVEN_RANGE_RE.search(strip_ansi(output))
    return match.group(1) if match else None


def java_version_failure(output: str) -> bool:
    return bool(
        "Unsupported major.minor version" in output
        or "java.lang.UnsupportedClassVersionError" in output
        or re.search(r"RequireJavaVersion[^\n]*\bfailed\b", output, re.IGNORECASE)
        or "Detected JDK" in output
        and "not in the allowed range" in output
    )


def no_java_compiler(output: str) -> bool:
    return "No compiler is provided" in output or "Unable to locate the Javac Compiler" in output


def out_of_memory(output: str) -> bool:
    return "java.lang.OutOfMemoryError" in output or "GC overhead limit exceeded" in output


def network_failure(output: str) -> bool:
    return (
        "Connection timed out" in output
        or "Could not transfer artifact" in output
        or "Connection refused" in output
    )


# Read after the Maven contract by the error handler, in this order.
FAILURES_NAMED_AFTER_THE_MAVEN_CONTRACT = (
    java_version_failure,
    no_java_compiler,
    out_of_memory,
    network_failure,
)


def _build_went_on(text: str) -> bool:
    """Whether the log shows the build went past the enforcer and failed there:
    a compiler error or a failed test."""
    if "COMPILATION ERROR" in text or "There are test failures" in text:
        return True
    return any(
        int(failures) > 0 or int(errors) > 0
        for failures, errors in _TEST_FAILURE_COUNT_RE.findall(text)
    )


def maven_version_contract_ended_build(output: Any) -> bool:
    """Whether Maven's own version contract is what ended this failed build.

    All of these must hold, or the build is not a Maven version refusal:

    - the enforcer states the Maven range the build requires
      (`Detected Maven Version: X is not in the allowed range R`);
    - the detected Maven really lies outside that range (a Maven inside it
      was not refused, whatever the line says);
    - none of the failures the error handler names instead is in the log (a
      Java version failure, no compiler, out of memory, the network);
    - the build did not go on to fail elsewhere: no compiler error, no failed
      test;
    - at least one goal failed, and every goal that failed is the enforcer's.

    Anything this cannot read counts as not a refusal: the build then ends
    the hold, as every other failed build does.
    """
    text = strip_ansi(output)
    raw_range = maven_version_range(text)
    if raw_range is None:
        return False
    if any(check(text) for check in FAILURES_NAMED_AFTER_THE_MAVEN_CONTRACT):
        return False
    if _build_went_on(text):
        return False
    failed_goals = _FAILED_GOAL_RE.findall(text)
    if not failed_goals or any("maven-enforcer-plugin" not in goal for goal in failed_goals):
        return False
    detected = _DETECTED_MAVEN_RE.search(text)
    if detected is None:
        return False
    from .toolchain_manager import ToolchainManager, ToolVersionRequirement

    requirement = ToolVersionRequirement(raw=raw_range, source="build_error", kind="range")
    return not ToolchainManager(None).matches_requirement(detected.group(1), requirement)
