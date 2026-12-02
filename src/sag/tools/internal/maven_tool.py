"""Maven tool with comprehensive error handling and raw output access."""

import json
import re
import shlex
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from loguru import logger

from sag.agent.invocation_contracts import (
    CONTRACT_AUTHORITY_MISSING,
    contract_receipt_fields,
    current_contract,
    dispatch_contract,
    ensure_dispatch_contract,
)
from sag.agent.invocation_receipts import (
    record_invocation,
    runner_executable,
    snapshot_reports,
    toolchain_fingerprint,
)
from sag.agent.job_obligations import record_dispatch_obligation_result
from sag.agent.output_storage import OutputStorageManager
from sag.evidence import EvidenceAssessment, OperationOutcome, TestStats
from sag.metrics.maven_reactor import parse_maven_reactor, reactor_scope_issues
from sag.runtime.container_io import ContainerFileReadError, read_container_text
from sag.runtime.env_overlay import EnvOverlayStore
from sag.runtime.job_log import (
    JOB_LOG_TRUNCATED,
    scope_of,
    truncated_log_note,
    truncated_scope_omission,
    withhold_truncated_log_counts,
)
from sag.runtime.project_user import project_execute, project_user_kwargs
from sag.utils.container_io import write_container_text_atomic

from ..base import BaseTool, ToolError, ToolResult
from .build_preflight import (
    JdkPreflight,
    active_java_major,
    classify_java_constraint,
    read_live_build_requirements,
)
from .build_utils import (
    DETACHED_HANDOFF_STATUSES,
    classify_detached_completion,
    detached_handoff_tool_result,
    detached_poll_ref,
    dispatch_hold_policy,
    harvest_detached_evidence,
    preserved_build_log,
)
from .command_tracker import CommandTracker
from .dispatch_argv import maven_action_tokens
from .java_hold import (
    MAVEN_VERSION_CONTRACT_ERROR,
    MAVEN_VERSION_REFUSED_KEY,
    record_build_without_success,
)
from .maven_version_refusal import (
    java_version_failure,
    maven_version_contract_ended_build,
    maven_version_range,
    network_failure,
    no_java_compiler,
    out_of_memory,
)
from .maven_versions import (
    MAVEN_PROVISION_VERSION,
    floor_from_requirement,
    installable_maven_distributions,
    installable_on_line_not_below,
    maven_distribution_for_floor,
    nearest_installable_floor,
    normalize_maven_floor,
)
from .toolchain_manager import ToolchainManager, ToolchainSpec, ToolVersionRequirement


# Why the runner choice read nothing about ./mvnw: the caller ran `mvn`.
_CALLER_DECLINED_WRAPPER = "the caller passed use_wrapper=False"

# The error code when Maven ignored test failures and the tool could not
# decide from the counts whether any test failed.
TEST_OUTCOME_UNDECIDED = "TEST_OUTCOME_UNDECIDED"
# Counts taken from the console's `Tests run` sum; withheld with it when the
# log was read in part.
_DERIVED_COUNT_KEYS = ("test_failure_count", "test_error_count")


# The failures `_handle_maven_error` reads AFTER the Maven version contract,
# each of which then names the build's failure instead. One definition each
# (maven_version_refusal.py), so the JDK hold reads a build exactly as the
# error handler classifies it.
_java_version_failure = java_version_failure
_no_java_compiler = no_java_compiler
_out_of_memory = out_of_memory
_network_failure = network_failure


def _reactor_module_outcomes(output: Optional[str]) -> List[Dict[str, str]]:
    """Receipt observations, including repeated labels; no identity is guessed."""
    return [
        {"module": row.module, "status": row.status.lower()}
        for block in parse_maven_reactor(str(output or ""))
        for row in block.rows
    ]


def _reactor_receipt_fields(output: Optional[str]) -> Dict[str, Any]:
    """Only a bounded summary can supply receipt scope; keep refusals explicit.

    The full rows and block boundaries remain in the bound output and analysis.
    Reuse the receipt's existing omission contract instead of adding a second
    representation of module identity to its schema.
    """
    blocks = parse_maven_reactor(str(output or ""))
    if reactor_scope_issues(str(output or ""), blocks):
        return {
            "module_outcomes": [],
            "declared_omissions": [
                {
                    "field": "module_outcomes",
                    "status": "unavailable",
                    "reasons": ["maven_reactor_summary_boundaries_unavailable"],
                }
            ],
        }
    return {"module_outcomes": _reactor_module_outcomes(output)}


def _reactor_receipt_fields_for(result: Mapping[str, Any]) -> Dict[str, Any]:
    """`_reactor_receipt_fields` over what a collected result lets it read.

    A log read whole is read whole. For a truncated one the scope lines and
    the tail are read; without them no module list is recorded and the
    receipt says the log was truncated.
    """

    scope = scope_of(result)
    if scope is None:
        return {"module_outcomes": [], "declared_omissions": [truncated_scope_omission()]}
    return _reactor_receipt_fields(scope)


def _reactor_analysis_fields(text: str, blocks: Optional[tuple] = None) -> Dict[str, Any]:
    """The analysis's reactor scope check and summary blocks for one text."""

    blocks = parse_maven_reactor(text) if blocks is None else blocks
    return {
        "reactor_scope_issues": list(reactor_scope_issues(text, blocks)),
        "reactor_summary_blocks": [
            {
                "start_line": block.start_line,
                "end_line": block.end_line,
                "row_count": len(block.rows),
                "result": block.result,
                "duplicate_labels": list(block.duplicate_labels),
                "unparsed_lines": list(block.unparsed_lines),
            }
            for block in blocks
        ],
        "reactor_ambiguous_labels": list(
            dict.fromkeys(name for block in blocks for name in block.duplicate_labels)
        ),
    }


def _apply_reactor_scope(analysis: Dict[str, Any], result: Mapping[str, Any]) -> None:
    """The analysis's reactor fields read from what the receipt reads.

    A log read whole was already analysed whole. For a truncated one the
    head-and-tail text lost the project headers of the unread middle, so its
    scope check would report a reason that does not say why; the scope lines
    and the tail are read instead, the same text the receipt reads. Without
    them the scope check says the log was truncated.
    """

    if not result.get("log_truncated"):
        return
    scope = scope_of(result)
    if scope is None:
        analysis["reactor_scope_issues"] = [JOB_LOG_TRUNCATED]
        return
    blocks = parse_maven_reactor(scope)
    analysis.update(_reactor_analysis_fields(scope, blocks))
    analysis["reactor_summary"] = [
        {"module": row.module, "status": row.status, "raw": row.raw}
        for block in blocks
        for row in block.rows
    ]


def acceptance_task_refusal(orchestrator: Any, code: str) -> ToolResult:
    """The answer to a Maven call the fixed-task check could not let through.

    While the run's record names no commit for the checkout, the answer says
    so and, in its error text (the part the model reads), which call's answer
    records the commit; every other code stays as it was.
    """
    from sag.agent.acceptance_task import TASK_RUN_PIN_TARGET_SHA_MISSING
    from sag.agent.phase_gates import checkout_commit_call

    error, suggestions = code, []
    if code == TASK_RUN_PIN_TARGET_SHA_MISSING:
        root = getattr(orchestrator, "acceptance_task_root", None) or "/workspace"
        call = checkout_commit_call(orchestrator)
        error = (
            f"This run's record names no commit for the checkout at {root} yet, so this "
            f"Maven call cannot be checked against the fixed task ({code}). The record "
            f"takes its commit from the answer to {call} while {root} is at that commit."
        )
        suggestions = [f"{call} records the checkout's commit in this run's record"]
    return ToolResult.completed_failure(
        output="",
        error=error,
        error_code="ACCEPTANCE_TASK_UNAVAILABLE",
        suggestions=suggestions,
        metadata={"runner_dispatched": False},
    )


class MavenTool(BaseTool):
    """Maven build tool with enhanced error handling and raw output access."""

    def __init__(
        self,
        orchestrator,
        command_tracker: CommandTracker = None,
        toolchain_manager: ToolchainManager = None,
    ):
        super().__init__(
            name="maven",
            description="Execute Maven commands for building and testing Java projects. "
            "IMPORTANT: Set working_directory to the folder containing pom.xml. "
            "For multi-module projects with test failures, use fail_at_end=True to test all modules. "
            "Common commands: compile, test, package, install. "
            "Automatically installs Maven if not present.",
        )
        self.orchestrator = orchestrator
        self.command_tracker = command_tracker
        self.toolchain_manager = toolchain_manager or ToolchainManager(orchestrator)
        self.output_storage = None  # Will be initialized when needed
        # Receipt facts for the LAST physical dispatch of the current execute()
        # call (P0-A); merged into whichever ToolResult that call returns.
        self._pending_invocation_receipt: Optional[Dict[str, Any]] = None
        # Which Maven the current execute() call chose, and why (Plan 7 §A1);
        # merged into the returned ToolResult the same way.
        self._pending_runner_choice: Optional[Dict[str, Any]] = None

    def _extract_key_info(self, output: str, tool_name: str) -> str:
        """Override to use Maven-specific extraction."""
        if tool_name == "maven" or tool_name == self.name:
            return self._extract_maven_key_info(output)
        return output

    def execute(
        self,
        command: str,
        goals: str = None,
        profiles: str = None,
        properties: str = None,
        raw_output: bool = False,
        working_directory: str = "/workspace",
        timeout: int = 300,
        pom_file: str = None,
        fail_at_end: bool = False,
        ignore_test_failures: bool = False,
        use_wrapper: Optional[bool] = None,
        extra_args: str = None,
        maven_version_requirement: str = None,
        *,
        _env_preflight: bool = True,
        _requirements: Optional[Mapping[str, Any]] = None,
        _source_argv: Optional[List[str]] = None,
    ) -> ToolResult:
        """
        Execute Maven commands with comprehensive error handling.

        Args:
            command: Main Maven phase/goal to execute. Common values:
                    - 'compile' - Compile source code
                    - 'test' - Run unit tests (stops at first module failure by default)
                    - 'package' - Create JAR/WAR files
                    - 'install' - Install to local repository
                    - 'clean' - Clean build artifacts
                    Can also be compound like 'clean compile' or 'clean test'

            working_directory: REQUIRED - Path to directory containing pom.xml
                             Example: '/workspace/struts' for the Struts project
                             Default: '/workspace' (will auto-search for pom.xml)

            fail_at_end: IMPORTANT for multi-module projects!
                        Set to True when running tests to test ALL modules even if some fail.
                        Without this, Maven stops at the first module with test failures.
                        Example: maven(command='test', fail_at_end=True)

            properties: Maven properties as comma-separated key=value pairs.
                       Example: 'maven.compiler.source=17,maven.compiler.target=17'

            goals: Additional goals to append after the main command (rarely needed)
                  Example: goals='dependency:tree' to add dependency analysis

            profiles: Activate Maven profiles defined in pom.xml
                     Example: 'production' or 'dev,test' for multiple profiles

            raw_output: Set to True to get complete Maven output for debugging
                       Useful when build fails and you need to see all details

            pom_file: Path to specific pom.xml if not in working_directory (rarely needed)
                     Example: '/workspace/project/custom-pom.xml'

            ignore_test_failures: Continue build even if tests fail (alternative to fail_at_end)
                                 Sets maven.test.failure.ignore=true property

            use_wrapper: Leave unset (None) to run the project's own ./mvnw when the
                        checkout ships an executable one — the rule GradleTool
                        already honours for gradlew. True forces the wrapper, False
                        forces the registered Maven.

            timeout: Maximum seconds to wait for command completion (default: 300)
        """

        self._pending_invocation_receipt = None
        self._pending_runner_choice = None
        self._pending_maven_install: Optional[Dict[str, Any]] = None
        self._pending_log_storage_metadata: Dict[str, Any] = {}
        if current_contract() is None:
            return ToolResult.completed_failure(
                output="[contract] Maven was not dispatched: no facade-frozen contract is active.",
                error="invocation contract authority missing",
                error_code=CONTRACT_AUTHORITY_MISSING,
                metadata={"runner_dispatched": False, "tool": "maven"},
            )

        # Whether the agent explicitly scoped this invocation. The
        # orchestration layer (PR #12) owns working-directory injection, so
        # this never re-targets; explicitness only gates the [scope] warning.
        explicitly_scoped = working_directory not in (None, "/workspace")

        # --- JDK pre-flight (spec §1b): check-and-fix, never a hard block ---
        # Single-ownership rule: the consolidated build facade (BuildTool)
        # runs the pre-flight, the bounded retry and the [scope] narration on
        # its path and passes _env_preflight=False; only callers that invoke the
        # internal tool directly keep the guarantee here. Exactly one
        # layer probes the container — and reruns — per build.
        preamble_lines: List[str] = []
        outcome = None
        # The manifest the pre-flight already read, kept for the invocation
        # receipt's survey pins and domain. The facade path supplies the exact
        # host-verified revision it already read so receipt sealing does not
        # re-read the manifest or discard test-module coordinates.
        requirements: Dict[str, Any] = dict(_requirements or {})
        if _env_preflight:
            manifest_read = read_live_build_requirements(self.orchestrator)
            if (
                not manifest_read.complete
                or manifest_read.conflict is not None
                or manifest_read.payload is None
            ):
                return ToolResult.completed_failure(
                    output=(
                        "[evidence] Maven was not dispatched: build requirements are "
                        "not a complete current host-published revision."
                    ),
                    error="live build requirements unavailable",
                    error_code="BUILD_REQUIREMENTS_UNAVAILABLE",
                    facts={
                        "working_directory": working_directory,
                        "build_requirements_status": manifest_read.conflict or "absent",
                    },
                    metadata={
                        "runner_dispatched": False,
                        "tool": "maven",
                        "blocker_owner": "harness",
                    },
                )
            requirements = dict(manifest_read.payload)
            outcome = JdkPreflight(self.orchestrator).run(
                requirements.get("java_version"),
                source=requirements.get("java_version_source") or "unknown",
                requirements=requirements.get("java_requirements"),
                manifest=requirements,
            )
            if "java_constraint_conflict" in outcome.conflicts:
                return ToolResult.completed_failure(
                    output=outcome.narration,
                    error="conflicting Java requirements",
                    error_code="JAVA_CONSTRAINT_CONFLICT",
                    metadata={"runner_dispatched": False},
                )
            if outcome.narration:
                preamble_lines.append(outcome.narration)

            # [scope] warning ONLY for explicit narrowing (spec §3), with the
            # facade's semantics: an explicit working_directory strictly
            # DEEPER than a healthy reactor's recommended build root, or a
            # -pl module selection (token match so '-plugin'-shaped args
            # never trip it). Working-directory defaulting lives in the
            # orchestration layer (PR #12); the tool never re-targets and
            # never mutates fail_at_end on its own.
            recommended_root = (requirements.get("build_root") or "").rstrip("/")
            if (
                explicitly_scoped
                and requirements.get("root_shape") == "healthy_reactor"
                and recommended_root
                and (working_directory or "").rstrip("/").startswith(recommended_root + "/")
            ) or re.search(r"(^|\s)-pl(\s|=)", extra_args or ""):
                preamble_lines.append(
                    "[scope] narrower than the recommended reactor root "
                    f"({recommended_root or 'root'}) — sibling deps may be unresolved; "
                    "tests outside this module will not run"
                )
        # Which Maven runs: the project's own wrapper when the checkout ships a
        # usable one, the registered Maven otherwise — and the reason, on the
        # record either way (spec Plan 7 §A1).
        (
            prefer_wrapper,
            runner_choice,
            runner_narration,
            wrapper_prerequisite_failure,
        ) = self._choose_maven_runner(
            working_directory,
            use_wrapper,
            requirements,
        )
        self._pending_runner_choice = runner_choice

        requested_version = ToolVersionRequirement.from_raw(
            maven_version_requirement, source="tool_parameter"
        )
        from sag.agent.acceptance_task import task_maven_requirement

        try:
            task_version = task_maven_requirement(self.orchestrator, current_contract())
        except ValueError as exc:
            return acceptance_task_refusal(self.orchestrator, str(exc))
        if (
            task_version
            and requested_version
            and not self._version_satisfies_requirement(
                task_version.raw, requested_version.raw, requested_version.kind
            )
        ):
            return ToolResult.completed_failure(
                output="",
                error="This call's Maven requirement conflicts with the fixed task.",
                error_code="MAVEN_VERSION_REQUIREMENT_CONFLICT",
                facts={
                    "task_maven_version": task_version.raw,
                    "call_requirement": requested_version.raw,
                },
                metadata={"runner_dispatched": False},
            )
        observed_versions = []
        observed_requirements = getattr(self.toolchain_manager, "observed_requirements", None)
        if callable(observed_requirements):
            observed_versions = observed_requirements(
                "maven",
                working_directory=working_directory,
            )
        else:
            observed_requirement = getattr(self.toolchain_manager, "observed_requirement", None)
            if callable(observed_requirement):
                inherited = observed_requirement("maven")
                if inherited:
                    observed_versions = [inherited]
        resolution_requirement = (
            task_version
            or requested_version
            or (observed_versions[0] if observed_versions else None)
        )
        contract_requirement = task_version or (
            observed_versions[0] if observed_versions else requested_version
        )
        resolved_maven = self._resolve_maven_executable(
            working_directory=working_directory,
            version_requirement=resolution_requirement,
            prefer_wrapper=prefer_wrapper,
        )

        # A wrapper prerequisite failure is decided before any runner starts.
        # Registered Maven is allowed only when the project itself proves that
        # substitution mechanically compatible: an exact match with the
        # wrapper pin, or an explicit POM-declared version range.  A generic
        # "both are Maven 3" is not proof, and this path never provisions a
        # different Maven behind the project's back.
        if wrapper_prerequisite_failure:
            compatible, fallback_reason = self._wrapper_fallback_proof(
                resolved_maven,
                runner_choice,
                working_directory,
            )
            if not compatible:
                runner_choice = {
                    **runner_choice,
                    "runner": "unavailable",
                    "reason": "the wrapper prerequisite is unavailable",
                    "fallback_reason": fallback_reason,
                }
                self._pending_runner_choice = runner_choice
                preamble = ("\n".join(preamble_lines) + "\n") if preamble_lines else ""
                return self._finalize_main_result(
                    self._maven_wrapper_prerequisite_failure_result(
                        wrapper_prerequisite_failure,
                        working_directory,
                    ),
                    preamble,
                )
            runner_choice = {
                **runner_choice,
                "runner": "registered",
                "reason": fallback_reason,
                "fallback_reason": fallback_reason,
            }
            self._pending_runner_choice = runner_choice

        preamble = ("\n".join(preamble_lines) + "\n") if preamble_lines else ""

        if contract_requirement and not resolved_maven:
            # What WOULD resolve without the stated requirement is the only
            # honest basis for naming the drop-it exit — and, when the container
            # holds a registered Maven, for naming the version it holds.
            # jackrabbit d2r4: Maven 3.8.7 was installed, registered and active,
            # and the refusal for the model's own "[3.9,)" mentioned neither.
            return self._finalize_main_result(
                self._maven_version_not_resolved_result(
                    required_version=contract_requirement,
                    working_directory=working_directory,
                    registered=self._resolve_maven_executable(
                        working_directory=working_directory,
                        version_requirement=None,
                        prefer_wrapper=prefer_wrapper,
                    ),
                ),
                preamble,
            )

        # Default Maven fallback installs once, then requires the manager to resolve a path.
        if not resolved_maven:
            if self.toolchain_manager:
                install_result = self._install_maven(working_directory, requirements, runner_choice)
                if not install_result.succeeded:
                    return self._finalize_main_result(install_result, preamble)
                preamble_lines.append(install_result.output)
                preamble = "\n".join(preamble_lines) + "\n"
                resolved_maven = self._resolve_maven_executable(
                    working_directory=working_directory,
                    version_requirement=resolution_requirement,
                    prefer_wrapper=prefer_wrapper,
                )
                if not resolved_maven:
                    # The container changed even so: the answer says what was installed.
                    return self._finalize_main_result(
                        self._maven_executable_not_resolved_result(working_directory),
                        preamble,
                    )
            elif not self._is_maven_installed():
                install_result = self._install_maven(working_directory, requirements, runner_choice)
                if not install_result.succeeded:
                    return self._finalize_main_result(install_result, preamble)
                preamble_lines.append(install_result.output)

        maven_executable = (
            resolved_maven.candidate.path
            if resolved_maven
            else ("./mvnw" if prefer_wrapper else "mvn")
        )
        maven_runtime = self._maven_runtime_metadata(resolved_maven, maven_executable)
        # The resolver has the last word — a version requirement can exclude the
        # wrapper the checkout ships, and the record states what actually runs.
        wrapper_is_runner = maven_runtime.get("source") == "wrapper"
        if wrapper_is_runner != (runner_choice["runner"] == "wrapper"):
            runner_choice = {
                **runner_choice,
                "runner": "wrapper" if wrapper_is_runner else "registered",
                "reason": (
                    f"{runner_choice['reason']}; the toolchain resolved "
                    f"{maven_runtime.get('executable')} ({maven_runtime.get('source')})"
                ),
            }
            self._pending_runner_choice = runner_choice
        runner_choice = {
            **runner_choice,
            "executable": maven_executable,
            "version": maven_runtime.get("version"),
        }
        self._pending_runner_choice = runner_choice
        if not raw_output and not self._normalize_maven_version_command(command):
            if runner_choice["runner"] == "wrapper":
                pin = runner_choice.get("pinned_version")
                preamble_lines.append(
                    "[toolchain] using the project's own ./mvnw"
                    + (f" (pins Maven {pin})" if pin else "")
                )
            else:
                reason = runner_choice["reason"].replace("no ./mvnw in", "no project wrapper in")
                prefix = (
                    "[toolchain] ./mvnw is present but not executable; "
                    if runner_choice["reason"].endswith(" is not executable")
                    else "[toolchain] "
                )
                preamble_lines.append(
                    f"{prefix}using registered Maven {maven_executable}"
                    + (f" ({maven_runtime['version']})" if maven_runtime.get("version") else "")
                    + f"; {reason}"
                )
        preamble = ("\n".join(preamble_lines) + "\n") if preamble_lines else ""
        requested_requirement_metadata = self._maven_version_requirement_metadata(
            contract_requirement
        )

        version_command = self._normalize_maven_version_command(command)
        if version_command:
            maven_cmd = self._build_maven_command(
                version_command,
                goals,
                profiles,
                properties,
                pom_file,
                fail_at_end,
                use_wrapper=prefer_wrapper,
                extra_args=extra_args,
                maven_executable=maven_executable,
            )
            result = self.orchestrator.execute_command(
                maven_cmd,
                workdir=working_directory,
                **project_user_kwargs(self.orchestrator),
            )
            return self._finalize_main_result(
                ToolResult.completed(
                    operation_outcome=("success" if result.get("exit_code") == 0 else "failed"),
                    output=result.get("output", ""),
                    raw_output=result.get("output", ""),
                    error=(None if result.get("exit_code") == 0 else result.get("output", "")),
                    error_code=(None if result.get("exit_code") == 0 else "MAVEN_VERSION_FAILED"),
                    metadata={
                        "command": maven_cmd,
                        "requested_command": command,
                        "exit_code": result.get("exit_code"),
                        "tool_type": "maven",
                        "diagnostic": "version",
                        "maven_runtime": maven_runtime,
                        **(
                            {"maven_version_requirement": requested_requirement_metadata}
                            if requested_requirement_metadata
                            else {}
                        ),
                    },
                ),
                preamble,
            )

        # Handle ignore_test_failures by adding to properties
        if ignore_test_failures:
            properties = self._append_maven_property(properties, "maven.test.failure.ignore=true")

        # CRITICAL FIX: Make fail_at_end work correctly for test commands
        # Maven's --fail-at-end doesn't continue after test failures, only compilation failures
        # For test commands with fail_at_end, automatically add maven.test.failure.ignore=true
        auto_ignore_test_failures = False
        if (
            fail_at_end
            and command in ["test", "verify", "integration-test"]
            and _source_argv is None
        ):
            logger.info("📝 Enabling test failure ignore for fail_at_end with test command")
            logger.info("   (Maven's --fail-at-end doesn't continue after test failures)")
            caller_supplied_ignore = any(
                self._property_name(token) == "maven.test.failure.ignore"
                for token in maven_action_tokens(None, extra_args=extra_args)
                if str(token).startswith("-D")
            )
            if not caller_supplied_ignore:
                properties = self._append_maven_property(
                    properties, "maven.test.failure.ignore=true"
                )
            auto_ignore_test_failures = not ignore_test_failures

        # Validate that pom.xml exists in the working directory
        pom_validation = self._validate_pom_exists(working_directory, pom_file)
        if not pom_validation["exists"]:
            return self._handle_missing_pom(pom_validation, working_directory)

        # If pom_file is specified, extract directory and use it as working_directory
        if pom_file and pom_file.endswith("pom.xml"):
            import os

            pom_dir = os.path.dirname(pom_file)
            if pom_dir and pom_dir != working_directory:
                working_directory = pom_dir
                logger.info(f"🔧 Using directory from pom_file: {working_directory}")

        # Build Maven command
        maven_cmd = self._build_maven_command(
            command,
            goals,
            profiles,
            properties,
            pom_file,
            fail_at_end,
            use_wrapper=prefer_wrapper,
            extra_args=extra_args,
            maven_executable=maven_executable,
            _source_argv=_source_argv,
        )
        # The lifecycle actually handed to Maven (the caller's command plus any
        # extra goals) versus what this tool was asked for. Both go into the
        # invocation receipt so a later reader never has to re-derive them.
        requested_action = self._action_text(command)
        effective_action = " ".join(
            part for part in (requested_action, self._action_text(goals)) if part
        )

        # Check if this is a multi-module project running tests without fail handling
        is_multi_module = self._is_multi_module_project(working_directory)
        if command == "test" and is_multi_module:
            modules_info = self._get_module_info(working_directory)
            if not fail_at_end and not ignore_test_failures:
                logger.warning(
                    "⚠️ Multi-module project detected! Maven will STOP at first module with test failures."
                )
                logger.warning(
                    f"📦 Found {modules_info.get('module_count', 'multiple')} modules: {', '.join(modules_info.get('modules', [])[:5])}"
                )
                logger.info("This invocation may stop test coverage at the first failed module")
                # Add the physical coverage limitation to the returned evidence.
                self._multi_module_warning = (
                    f"WARNING: Multi-module project with {modules_info.get('module_count', 'multiple')} modules. "
                    "This invocation has no fail-at-end behavior, so test coverage may stop at "
                    "the first failed module and must not be treated as full-reactor evidence."
                )

        # Execute the command
        try:
            # Use extended timeout for Maven commands which often download dependencies
            # Check if this is a potentially long-running command
            is_long_running = _source_argv is not None or any(
                cmd in maven_cmd
                for cmd in [
                    "clean",
                    "compile",
                    "test",
                    "package",
                    "install",
                    "deploy",
                    "verify",
                    "site",
                ]
            )

            # The project's own build runs as the project user when one is
            # configured (one local repository, under that user's home).
            as_user = project_user_kwargs(self.orchestrator)

            def _run_build():
                if is_long_running and hasattr(
                    self.orchestrator, "execute_command_with_soft_timeout"
                ):
                    # Dispatch-and-poll: run detached with a soft window; if still
                    # running when it closes, hand the log tail back to the agent
                    # instead of killing a legitimately long build.
                    logger.info(f"Executing Maven command via dispatch-and-poll: {maven_cmd}")
                    try:
                        return self.orchestrator.execute_command_with_soft_timeout(
                            maven_cmd,
                            workdir=working_directory,
                            hold=dispatch_hold_policy("maven", maven_cmd),
                            **as_user,
                        )
                    except TypeError as exc:
                        # Small test orchestrators predate the hold parameter.
                        if "hold" not in str(exc):
                            raise
                        return self.orchestrator.execute_command_with_soft_timeout(
                            maven_cmd,
                            workdir=working_directory,
                            **as_user,
                        )
                if is_long_running and hasattr(
                    self.orchestrator, "execute_command_with_monitoring"
                ):
                    # Use monitoring version with extended timeouts for build commands
                    logger.info(f"Executing Maven command with extended timeout: {maven_cmd}")
                    return self.orchestrator.execute_command_with_monitoring(
                        maven_cmd,
                        workdir=working_directory,
                        silent_timeout=1200,  # 20 minutes for no output (dependency downloads)
                        absolute_timeout=3600,  # 60 minutes total
                        optimize_for_maven=True,
                        **as_user,
                    )
                # Use regular version for quick commands like help, version, etc.
                return self.orchestrator.execute_command(
                    maven_cmd, workdir=working_directory, **as_user
                )

            # A live v2 contract is not a bearer token: it authorizes one exact
            # executor/action/cwd/vector. Refuse a cross-ecosystem or drifted
            # scope before report probes and, critically, before `_run_build`.
            contract, _created = ensure_dispatch_contract(
                self.orchestrator.execute_command,
                tool="maven",
                effective_action=str(effective_action or requested_action or "build"),
                expected_cwd=working_directory,
                expected_argv=maven_cmd,
                requirements=requirements,
            )
            if contract is None:
                return ToolResult.completed_failure(
                    output=(
                        "[contract] Maven was not dispatched: the active contract does "
                        "not match this executor, action, cwd, and argv."
                    ),
                    error="invocation contract authority mismatch",
                    error_code=CONTRACT_AUTHORITY_MISSING,
                    metadata={"runner_dispatched": False, "tool": "maven"},
                )

            def _run_build_with_receipt(attempt: int):
                # P0-A: bracket the physical dispatch with report-XML content
                # hashes so the reports THIS invocation wrote are attributable,
                # instead of being inferred from a later global scan.
                with dispatch_contract(contract):
                    before = snapshot_reports(
                        self.orchestrator.execute_command, [working_directory]
                    )
                    toolchain = toolchain_fingerprint(
                        # `./mvnw --version` may download the wrapper's Maven:
                        # into the project user's home, where the build uses it.
                        project_execute(self.orchestrator, self.orchestrator.execute_command),
                        executable=runner_executable(maven_cmd, "maven"),
                        version_flag="--version",
                        working_directory=working_directory,
                        tool="maven",
                    ) or {}
                    dispatched = _run_build()
                    self._record_invocation_receipt(
                        requested_action=requested_action,
                        effective_action=effective_action,
                        argv=maven_cmd,
                        working_directory=working_directory,
                        attempt=attempt,
                        result=dispatched,
                        toolchain_observation=toolchain,
                        before=before,
                        requirements=requirements,
                    )
                return dispatched

            _build_t0 = time.monotonic()
            attempt = 1
            result = _run_build_with_receipt(attempt)
            runner_dispatched_any = result.get("runner_dispatched") is True
            self._record_execution_receipt(
                command,
                maven_cmd,
                working_directory,
                result,
                duration=time.monotonic() - _build_t0,
            )
            if outcome is not None:
                self._note_build_result(
                    result, lambda: outcome.active_version or active_java_major(self.orchestrator)
                )

            # Bounded retry: a version-shaped failure means the requirement in
            # the error text is authoritative; re-provision from it and rerun
            # ONCE (spec §1c: exactly one retry, never more). Owned by the
            # facade on the facade path (outcome is None there): a retry on
            # BOTH layers would mean two version-driven reruns per build.
            jdk_retry_meta = None
            if (
                outcome is not None
                and result.get("exit_code") != 0
                and not result.get("dispatch_status")
                and not result.get("termination_reason")
            ):
                constraint = classify_java_constraint(result.get("output") or "")
                needed = (constraint or {}).get("required_major")
                active = outcome.active_version or active_java_major(self.orchestrator)
                if needed and needed != active:
                    retry_outcome = JdkPreflight(self.orchestrator).run(
                        needed,
                        source="runner-observed:build-error",
                        runtime_constraints=[constraint["constraint"]],
                        requirements=requirements.get("java_requirements"),
                    )
                    if retry_outcome.provisioned:
                        preamble += (
                            f"[pre-flight] build error requires Java {needed}, "
                            f"re-provisioned, retry 1/1\n"
                        )
                        jdk_retry_meta = {"from": active, "to": needed}
                        retry_t0 = time.monotonic()
                        attempt += 1
                        result = _run_build_with_receipt(attempt)
                        self._record_execution_receipt(
                            command,
                            maven_cmd,
                            working_directory,
                            result,
                            duration=time.monotonic() - retry_t0,
                        )
                        self._note_build_result(result, lambda: needed)
                        final_runner_dispatched = result.get("runner_dispatched") is True
                        runner_dispatched_any = runner_dispatched_any or final_runner_dispatched
            _build_elapsed = time.monotonic() - _build_t0
            final_runner_dispatched = result.get("runner_dispatched") is True
            result["final_runner_dispatched"] = final_runner_dispatched
            # Public semantics: at least one Maven runner physically launched
            # during this tool attempt. The final retry state remains separate.
            result["runner_dispatched"] = runner_dispatched_any

            if result.get("dispatch_status") in DETACHED_HANDOFF_STATUSES:
                handoff = detached_handoff_tool_result("maven", maven_cmd, result)
                handoff.metadata["final_runner_dispatched"] = final_runner_dispatched
                install = self._pending_maven_install
                if install:
                    handoff.metadata.update(install["metadata"])
                return self._with_install_line(handoff)

            if result.get("termination_reason"):
                return self._with_install_line(
                    self._apply_invocation_receipt(
                        self._timeout_result_from_command(
                            result,
                            maven_cmd,
                            command,
                            maven_runtime=maven_runtime,
                            maven_version_requirement=requested_requirement_metadata,
                        )
                    )
                )

            # The complete log. For detached builds the orchestrator hands back
            # a complete `full_output` (untruncated) alongside the bounded
            # inline `output`; semantic parsing and receipt summaries read THIS
            # text, never the model-facing window. OutputStorage also keeps
            # the complete bytes (live commons-cli 2026-07-27: the aggregate
            # `Tests run:` line sat in the omitted middle, so counts the runner
            # had already computed were discarded and re-derived by hand).
            full_output = result.get("full_output") or result["output"]

            # Analyze the output
            analysis = self._analyze_maven_output(full_output, result["exit_code"])
            _apply_reactor_scope(analysis, result)
            self._prefer_current_report_counts(analysis)
            withhold_truncated_log_counts(
                analysis, result, counts_key="tests_run", derived_keys=_DERIVED_COUNT_KEYS
            )
            self._decide_ignored_test_failures(analysis, auto_ignore_test_failures)
            if requested_requirement_metadata and not analysis.get("maven_version_requirement"):
                analysis["maven_version_requirement"] = requested_requirement_metadata

            # The durable detached job log remains the complete source. Keep a
            # bounded duplicate in output storage so persistence does not ship
            # multi-megabyte logs through encoded container-write commands.
            ref_id = None
            stored_output, log_storage_metadata = preserved_build_log(full_output, result)
            self._pending_log_storage_metadata = log_storage_metadata
            if len(full_output) > 800 or result.get("dispatch_status") == "completed_detached":
                if not self.output_storage:
                    contexts_dir = Path("/workspace/.setup_agent/contexts")
                    self.output_storage = OutputStorageManager(contexts_dir, self.orchestrator)

                ref_id = self.output_storage.store_output(
                    task_id=f"maven_{working_directory.replace('/', '_')}",
                    tool_name="maven",
                    output=stored_output,
                    metadata={
                        "command": maven_cmd,
                        "exit_code": result["exit_code"],
                        **log_storage_metadata,
                    },
                )
                logger.debug(f"Stored Maven output with ref_id: {ref_id}")

            if result.get("dispatch_status") == "completed_detached":
                detached_result = classify_detached_completion(
                    result.get("exit_code"),
                    str(result.get("output") or ""),
                    ref_id,
                    runner="maven",
                    full_output=stored_output,
                    poll_ref=detached_poll_ref(result),
                    output_ref_storage=self.output_storage,
                    invocation_status=(
                        "crashed" if result.get("lifecycle_state") == "vanished" else "completed"
                    ),
                    terminal_observation=True,
                )
                detached_result.raw_output = full_output
                if not detached_result.succeeded:
                    # A normally terminated Maven process with a recorded
                    # non-zero exit is a Maven-domain failure, even though it
                    # travelled through the detached transport. Re-enter the
                    # domain handler so Enforcer/runtime constraints and other
                    # Maven recovery facts are not discarded by the generic
                    # detached classifier. Vanished processes and missing exit
                    # markers remain transport/lifecycle failures below.
                    domain_failure = (
                        result.get("exit_code") is not None
                        and result.get("exit_code") != 0
                        and result.get("lifecycle_state") != "vanished"
                        and detached_result.operation_outcome is OperationOutcome.FAILED
                    )
                    if domain_failure:
                        detached_analysis = self._analyze_maven_output(
                            str(full_output),
                            result["exit_code"],
                        )
                        _apply_reactor_scope(detached_analysis, result)
                        self._prefer_current_report_counts(detached_analysis)
                        withhold_truncated_log_counts(
                            detached_analysis,
                            result,
                            counts_key="tests_run",
                            derived_keys=_DERIVED_COUNT_KEYS,
                        )
                        self._decide_ignored_test_failures(
                            detached_analysis, auto_ignore_test_failures
                        )
                        if requested_requirement_metadata and not detached_analysis.get(
                            "maven_version_requirement"
                        ):
                            detached_analysis["maven_version_requirement"] = (
                                requested_requirement_metadata
                            )

                        error_result = self._handle_maven_error(
                            str(full_output),
                            result["exit_code"],
                            maven_cmd,
                            detached_analysis,
                            maven_runtime,
                            runner_dispatched=result.get("runner_dispatched") is True,
                            final_runner_dispatched=(result.get("final_runner_dispatched") is True),
                            output_ref_id=ref_id,
                            working_directory=working_directory,
                            poll_ref=detached_result.poll_ref,
                        )
                        error_result.metadata.update(
                            {
                                "dispatch_status": "completed_detached",
                                "analysis": detached_analysis,
                                "output_ref_id": ref_id,
                            }
                        )
                        return self._finalize_main_result(
                            error_result,
                            preamble,
                            jdk_retry_meta,
                        )

                    detached_result.metadata.update(
                        {
                            "command": maven_cmd,
                            "runner_dispatched": result.get("runner_dispatched") is True,
                            "final_runner_dispatched": result.get("final_runner_dispatched")
                            is True,
                            "exit_code": result.get("exit_code"),
                            "analysis": analysis,
                            "dispatch_status": "completed_detached",
                            "maven_runtime": maven_runtime,
                            "output_ref_id": ref_id,
                        }
                    )
                    return self._finalize_main_result(
                        # A vanished process wrote reports and surefire counts
                        # before it vanished. They are harvested onto the
                        # lifecycle failure the classifier sealed, which stays
                        # exactly the failure it was.
                        harvest_detached_evidence(
                            detached_result,
                            self._maven_evidence_fields(analysis, ref_id),
                        ),
                        preamble,
                        jdk_retry_meta,
                    )

            # Track command for fact-based validation
            if (
                self.command_tracker
                and result.get("runner_dispatched") is True
                and result.get("dispatch_status") != "dispatch_failed"
            ):
                # Determine if this is a build or test command
                is_test_command = any(
                    test_word in command.lower() for test_word in ["test", "verify"]
                )
                is_build_command = any(
                    build_word in command.lower()
                    for build_word in ["compile", "package", "install"]
                )

                if is_test_command:
                    self.command_tracker.track_test_command(
                        command=maven_cmd,
                        tool="maven",
                        working_dir=working_directory,
                        exit_code=result["exit_code"],
                        output=full_output,
                    )
                elif is_build_command:
                    self.command_tracker.track_build_command(
                        command=maven_cmd,
                        tool="maven",
                        working_dir=working_directory,
                        exit_code=result["exit_code"],
                        output=full_output,
                        duration=_build_elapsed,
                    )
                logger.debug(f"Tracked Maven command: {maven_cmd[:100]}...")

            if raw_output:
                evidence_fields = self._maven_evidence_fields(analysis, ref_id)
                if analysis["build_success"]:
                    return self._finalize_main_result(
                        ToolResult.completed_success(
                            output=full_output,
                            raw_output=full_output,
                            **evidence_fields,
                            metadata={
                                "command": maven_cmd,
                                "runner_dispatched": result.get("runner_dispatched") is True,
                                "final_runner_dispatched": result.get("final_runner_dispatched")
                                is True,
                                "exit_code": result["exit_code"],
                                "analysis": analysis,
                                "maven_runtime": maven_runtime,
                                "output_ref_id": ref_id,
                                **(
                                    {"maven_version_requirement": requested_requirement_metadata}
                                    if requested_requirement_metadata
                                    else {}
                                ),
                            },
                        ),
                        preamble,
                        jdk_retry_meta,
                    )

                error_result = self._handle_maven_error(
                    full_output,
                    result["exit_code"],
                    maven_cmd,
                    analysis,
                    maven_runtime,
                    runner_dispatched=result.get("runner_dispatched") is True,
                    final_runner_dispatched=(result.get("final_runner_dispatched") is True),
                    output_ref_id=ref_id,
                    working_directory=working_directory,
                )
                error_result.output = full_output
                error_result.raw_output = full_output
                if ref_id:
                    error_result.metadata["output_ref_id"] = ref_id
                if result.get("dispatch_status"):
                    error_result.metadata["dispatch_status"] = result["dispatch_status"]
                return self._finalize_main_result(error_result, preamble, jdk_retry_meta)

            # Use analysis result to determine success, not just exit code
            evidence_fields = self._maven_evidence_fields(analysis, ref_id)
            if analysis["build_success"]:
                if any(
                    goal in command.lower()
                    for goal in ["test", "verify", "compile", "package", "install"]
                ):
                    self._record_test_summary(
                        working_directory, analysis, result["exit_code"], maven_cmd
                    )
                # Validate build artifacts for compile/package/install commands using container-based validation
                validation_result = None
                if (
                    any(goal in command for goal in ["compile", "package", "install"])
                    and working_directory
                ):
                    try:
                        # Use container-based artifact validation instead of host Path.exists()
                        validation_result = self._validate_build_artifacts_in_container(
                            working_directory, command
                        )
                        logger.debug(f"Build validation: {validation_result}")

                        # Add validation info to analysis
                        analysis["artifacts_validated"] = validation_result.get(
                            "artifacts_exist", False
                        )
                        analysis["found_artifacts"] = validation_result.get("found_artifacts", [])

                        # If artifacts don't exist despite "success", it's actually a failure
                        if not validation_result.get("artifacts_exist") and "compile" in command:
                            logger.warning("Build claimed success but no artifacts found!")
                            analysis["build_success"] = False
                            analysis["validation_error"] = (
                                "Build artifacts not found despite BUILD SUCCESS marker"
                            )
                            analysis["missing_artifacts"] = validation_result.get(
                                "missing_artifacts", []
                            )
                            return self._finalize_main_result(
                                self._handle_maven_error(
                                    full_output,
                                    result["exit_code"],
                                    maven_cmd,
                                    analysis,
                                    maven_runtime,
                                    runner_dispatched=(result.get("runner_dispatched") is True),
                                    final_runner_dispatched=(
                                        result.get("final_runner_dispatched") is True
                                    ),
                                    output_ref_id=ref_id,
                                    working_directory=working_directory,
                                ),
                                preamble,
                                jdk_retry_meta,
                            )
                    except Exception as e:
                        logger.warning(f"Could not validate build artifacts: {e}")

                return self._finalize_main_result(
                    ToolResult.completed_success(
                        output=self._format_success_output_enhanced(analysis, ref_id),
                        raw_output=full_output,
                        **evidence_fields,
                        metadata={
                            "command": maven_cmd,
                            "runner_dispatched": result.get("runner_dispatched") is True,
                            "final_runner_dispatched": result.get("final_runner_dispatched")
                            is True,
                            "exit_code": result["exit_code"],
                            "analysis": analysis,
                            "validation": validation_result,
                            "output_ref_id": ref_id,
                            "maven_runtime": maven_runtime,
                            **(
                                {"maven_version_requirement": requested_requirement_metadata}
                                if requested_requirement_metadata
                                else {}
                            ),
                        },
                    ),
                    preamble,
                    jdk_retry_meta,
                )
            else:
                if any(
                    goal in command.lower()
                    for goal in ["test", "verify", "compile", "package", "install"]
                ):
                    self._record_test_summary(
                        working_directory, analysis, result["exit_code"], maven_cmd
                    )
                # Build failed - use error handler even if exit code was 0
                error_result = self._handle_maven_error(
                    full_output,
                    result["exit_code"],
                    maven_cmd,
                    analysis,
                    maven_runtime,
                    runner_dispatched=result.get("runner_dispatched") is True,
                    final_runner_dispatched=(result.get("final_runner_dispatched") is True),
                    output_ref_id=ref_id,
                    working_directory=working_directory,
                )
                if result.get("dispatch_status"):
                    error_result.metadata["dispatch_status"] = result["dispatch_status"]
                return self._finalize_main_result(
                    error_result,
                    preamble,
                    jdk_retry_meta,
                )

        except Exception as e:
            raise ToolError(
                message=f"Failed to execute Maven command: {str(e)}",
                suggestions=[
                    "Check if Maven is installed in the container",
                    "Verify the working directory contains a pom.xml file",
                    "Check Docker container connectivity",
                ],
                documentation_links=[
                    "https://maven.apache.org/guides/getting-started/maven-in-five-minutes.html"
                ],
                error_code="MAVEN_EXECUTION_ERROR",
            )

    def _finalize_main_result(
        self,
        tool_result: ToolResult,
        preamble: str,
        jdk_retry: Optional[Dict[str, str]] = None,
    ) -> ToolResult:
        """Prepend pre-flight/scope narration and record retry metadata.

        The narration is the feature (transparency-by-construction, spec
        §§1b-1c, 3): whatever the pre-flight did — or could not do — must be
        visible in the agent's observation, not just in host logs.
        """
        if preamble:
            tool_result.output = preamble + (tool_result.output or "")
        failed_tests = (tool_result.metadata.get("analysis") or {}).get("failed_tests") or []
        if failed_tests:
            names = [name[:500] + ("…" if len(name) > 500 else "") for name in failed_tests[:5]]
            detail = "[tests] Maven console failure summaries:\n" + "\n".join(names) + "\n"
            if len(failed_tests) > 5:
                detail += f"Showing 5 of {len(failed_tests)} summaries; see the full output for the rest.\n"
            tool_result.output = detail + (tool_result.output or "")
        if jdk_retry:
            tool_result.metadata["jdk_retry"] = jdk_retry
        tool_result.metadata.update(getattr(self, "_pending_log_storage_metadata", {}) or {})
        return self._apply_invocation_receipt(tool_result)

    @staticmethod
    def _action_text(value: Any) -> str:
        """Normalized goal text — accepts the list form _build_maven_command does."""
        if isinstance(value, (list, tuple)):
            return " ".join(str(part) for part in value)
        return " ".join(shlex.split(str(value or "")))

    def _record_invocation_receipt(
        self,
        *,
        requested_action: str,
        effective_action: str,
        argv: str,
        working_directory: str,
        attempt: int,
        result: Dict[str, Any],
        before: Dict[str, str],
        requirements: Optional[Dict[str, Any]] = None,
        toolchain_observation: Optional[Mapping[str, str]] = None,
    ) -> None:
        """Persist the P0-A invocation receipt for one physical dispatch.

        A build still in flight (detached hand-off) has no terminal outcome
        and no meaningful report delta yet, so it mints no receipt here. It no
        longer mints NOTHING: live camel `session_20260729_111740_22389` ran
        11,492 tests behind this early return and could claim none of them.
        The `before` snapshot, the frozen contract and the detach handle
        become one obligation (Plan 8 §3.1), and settlement writes the
        ordinary receipt when the job's exit code lands.
        """
        self._pending_invocation_receipt = None
        if result.get("dispatch_status") in DETACHED_HANDOFF_STATUSES:
            obligation = record_dispatch_obligation_result(
                self.orchestrator.execute_command,
                result=result,
                tool="maven",
                toolchain_observation=toolchain_observation,
                attempt=attempt,
                requested_action=requested_action,
                effective_action=effective_action,
                argv=argv,
                working_directory=working_directory,
                before=before,
                requirements=requirements,
            )
            result.update(obligation.metadata())
            return
        after = snapshot_reports(self.orchestrator.execute_command, [working_directory])
        self._pending_invocation_receipt = record_invocation(
            self.orchestrator.execute_command,
            tool="maven",
            toolchain_observation=toolchain_observation,
            attempt=attempt,
            requested_action=requested_action,
            effective_action=effective_action,
            argv=argv,
            working_directory=working_directory,
            exit_code=result.get("exit_code"),
            before=before,
            after=after,
            # HOW this dispatch ended. A detached job whose process vanished
            # carries a synthesized exit code and a log truncated at the kill;
            # the exit code alone cannot say so, and a reader of the receipt
            # must be able to tell.
            lifecycle_state=result.get("lifecycle_state"),
            termination_reason=result.get("termination_reason"),
            output=result.get("full_output") or result.get("output"),
            requirements=requirements,
            # What the reactor itself said it attempted, module by module. The
            # coverage denominator is built from this instead of from every
            # source tree on disk, so a scoped build (`-pl`) or a reactor that
            # stopped early is measured against what it tried.
            **_reactor_receipt_fields_for(result),
            # Plan 6 Stage B: bind this dispatch back to the contract the build
            # facade froze for it. Absent when the runner was called outside
            # the facade, and `compliance` is the argv comparison's verdict.
            **contract_receipt_fields(argv),
            # A dispatch that ran detached and finished inside its window kept
            # its log in the container; the test goals are read from there.
            job_log_path=(
                str((result.get("dispatch") or {}).get("log_path") or "") or None
                if isinstance(result.get("dispatch"), Mapping)
                else None
            ),
        )

    @staticmethod
    def _decide_ignored_test_failures(
        analysis: Dict[str, Any], auto_ignore_test_failures: bool
    ) -> None:
        """With failures ignored by Maven, the tool decides from the counts.

        When the counts were withheld (the log was read in part and no report
        XML counted the tests), the decision cannot be made, so the build is
        not called a success, and the error says that this decision is what
        could not be made (`TEST_OUTCOME_UNDECIDED`).
        """

        if not auto_ignore_test_failures:
            return
        failures = analysis.get("test_failure_count")
        if failures is None and analysis.get("test_stats_basis") == "truncated_log_summary":
            analysis["build_success"] = False
            analysis["error_type"] = analysis.get("error_type") or TEST_OUTCOME_UNDECIDED
            analysis["ignored_test_failures_undecided"] = True
            return
        if (failures or 0) > 0:
            analysis["build_success"] = False
            analysis["error_type"] = analysis.get("error_type") or "TEST_FAILURE"
            analysis["ignored_test_failures_detected"] = True

    def _prefer_current_report_counts(self, analysis: Dict[str, Any]) -> None:
        """Present the same invocation's verified XML totals to the model.

        Console summaries may name only the last module, or count repeated
        plugin executions. Keep them as diagnostics instead of asking the model
        to reconcile another set of numbers with the final report pool.
        """
        metadata = getattr(self, "_pending_invocation_receipt", None) or {}
        counts = metadata.get("report_test_counts")
        analysis["test_stats_basis"] = "stdout_summary"
        if not metadata.get("receipt_id") or not isinstance(counts, dict):
            return
        analysis["log_tests_run"] = analysis.get("tests_run")
        analysis["tests_run"] = {
            "total": counts["reported"],
            "failures": counts["failed"],
            "errors": counts["errors"],
            "skipped": counts["skipped"],
        }
        analysis["test_failure_count"] = counts["failed"]
        analysis["test_error_count"] = counts["errors"]
        analysis["test_stats_basis"] = "invocation_report_xml"

    def _apply_invocation_receipt(self, tool_result: ToolResult) -> ToolResult:
        """Attach the receipt and its current report-count provenance.

        The runner choice (spec Plan 7 §A1) rides the same merge: whichever
        Maven ran, and why, is a fact of every result a dispatch produced.
        """
        receipt_metadata = getattr(self, "_pending_invocation_receipt", None)
        if receipt_metadata:
            tool_result.metadata.update(receipt_metadata)
            from_reports = bool(receipt_metadata.get("receipt_id")) and isinstance(
                receipt_metadata.get("report_test_counts"), dict
            )
            if from_reports:
                # Early timeout/crash paths also carry observed report counts;
                # their invocation/operation status must remain unchanged.
                report_analysis: Dict[str, Any] = {}
                self._prefer_current_report_counts(report_analysis)
                tool_result.test_stats = self._maven_test_stats(report_analysis)
            if tool_result.test_stats is not None:
                tool_result.metadata["test_stats_basis"] = (
                    "invocation_report_xml" if from_reports else "stdout_summary"
                )
                basis = (
                    "Test counts come from hash-verified XML written by this invocation."
                    if from_reports
                    else "Test counts below are console summaries; complete current XML counts are unavailable."
                )
                tool_result.output = f"[tests] {basis}\n" + (tool_result.output or "")
        runner_choice = getattr(self, "_pending_runner_choice", None)
        if runner_choice:
            tool_result.metadata["maven_runner_choice"] = runner_choice
        install = getattr(self, "_pending_maven_install", None)
        if install:
            tool_result.metadata.update(install["metadata"])
        return tool_result

    def _with_install_line(self, tool_result: ToolResult) -> ToolResult:
        """Put the line saying which Maven this call installed into an answer
        that carries no preamble (a handed-off or timed-out build)."""
        install = getattr(self, "_pending_maven_install", None)
        if install and install["line"] not in (tool_result.output or ""):
            tool_result.output = install["line"] + "\n" + (tool_result.output or "")
        return tool_result

    def _note_build_result(self, result: Mapping[str, Any], major) -> None:
        """Record a finished build that did not succeed, on the Java major
        ``major()`` names (asked only then).

        Only a runner the orchestrator says it started counts, and only once
        it has finished: a build that completed inside the soft window
        (``completed_detached``) has, a detached handoff has not, and a
        refusal before dispatch never ran. A build Maven's own version
        contract refused (the tool's MAVEN_VERSION_ERROR) stopped for the
        Maven that ran it, not for its JDK, and is not recorded.
        """
        if (
            result.get("exit_code") != 0
            and result.get("dispatch_status") not in DETACHED_HANDOFF_STATUSES
            and result.get("runner_dispatched") is True
            and not self._refused_by_maven_version(result)
        ):
            ran_on = major()
            if ran_on:
                record_build_without_success(self.orchestrator, ran_on)

    @staticmethod
    def _refused_by_maven_version(result: Mapping[str, Any]) -> bool:
        """Whether Maven's own version contract is what ended this finished
        build (`maven_version_contract_ended_build`, the one reading every
        record site uses), read from the complete log."""
        return maven_version_contract_ended_build(
            result.get("full_output") or result.get("output") or ""
        )

    def _record_execution_receipt(
        self,
        requested_command: str,
        maven_command: str,
        working_directory: str,
        result: Dict[str, Any],
        *,
        duration: float,
    ) -> None:
        """Record graph provenance immediately after a physical Maven dispatch."""
        tracker = self.command_tracker
        record = getattr(tracker, "track_execution_receipt", None)
        if not callable(record) or result.get("runner_dispatched") is not True:
            return

        normalized = str(requested_command or "").lower()
        if any(goal in normalized for goal in ("test", "verify")):
            command_kind = "test"
        elif any(goal in normalized for goal in ("compile", "package", "install", "deploy")):
            command_kind = "build"
        else:
            return

        dispatch_status = result.get("dispatch_status")
        poll_ref = None
        if dispatch_status in {
            *DETACHED_HANDOFF_STATUSES,
            "completed_detached",
        }:
            poll_ref = detached_poll_ref(result)
        elif result.get("dispatch"):
            try:
                poll_ref = detached_poll_ref(result)
            except ValueError:
                poll_ref = None

        invocation_status = (
            "pending"
            if dispatch_status in DETACHED_HANDOFF_STATUSES
            else (
                "crashed"
                if result.get("lifecycle_state") == "vanished"
                else ("timeout" if result.get("termination_reason") else "completed")
            )
        )
        record(
            command=maven_command,
            tool="maven",
            working_dir=working_directory,
            command_kind=command_kind,
            dispatch_status=dispatch_status,
            poll_ref=poll_ref,
            invocation_status=invocation_status,
            exit_code=result.get("exit_code"),
            termination_reason=result.get("termination_reason"),
            lifecycle_state=result.get("lifecycle_state"),
            duration=duration,
        )

    def _build_maven_command(
        self,
        command: str,
        goals: str,
        profiles: str,
        properties: str,
        pom_file: str = None,
        fail_at_end: bool = False,
        use_wrapper: bool = False,
        extra_args: str = None,
        maven_executable: str = "mvn",
        _source_argv: Optional[List[str]] = None,
    ) -> str:
        """Build the complete Maven command."""
        cmd_parts = []

        if maven_executable and maven_executable != "mvn":
            cmd_parts.append(maven_executable)
        elif use_wrapper:
            wrapper_path = "./mvnw"
            if self.orchestrator:
                check = self.orchestrator.execute_command(
                    f"test -f {wrapper_path} && echo EXISTS || echo MISSING"
                )
                if check.get("exit_code") == 0 and "EXISTS" in (check.get("output") or ""):
                    cmd_parts.append(wrapper_path)
                else:
                    logger.warning("mvnw wrapper not found, falling back to system mvn")
                    cmd_parts.append("mvn")
            else:
                cmd_parts.append(wrapper_path)
        else:
            cmd_parts.append("mvn")

        # Add fail-at-end flag for multi-module projects
        if fail_at_end:
            cmd_parts.append("--fail-at-end")

        # Add profiles
        if profiles:
            cmd_parts.append(f"-P{profiles}")

        # Add properties
        if properties:
            # Handle both string and list types for properties
            if isinstance(properties, list):
                for prop in properties:
                    # If it starts with -, add it directly (like -B)
                    if prop.startswith("-"):
                        cmd_parts.append(prop)
                    else:
                        cmd_parts.append(f"-D{prop.strip()}")
            else:
                for prop in properties.split(","):
                    cmd_parts.append(f"-D{prop.strip()}")

        # Add pom file if specified
        if pom_file:
            cmd_parts.extend(["-f", pom_file])

        # The contracted action set, in the contracted order (dispatch_argv is
        # the single producer, shared with MavenBackend.expected_argv): the
        # lifecycle first, then goals, then the extra args — nothing appended,
        # nothing reordered.
        cmd_parts.extend(
            _source_argv
            if _source_argv is not None
            else maven_action_tokens(command, goals, extra_args)
        )

        # Quote every token at the single shell boundary: the detached runner
        # embeds this string in bash -c. Raw joins let internally generated
        # arguments containing (), #, ! or commas reach bash unquoted — the
        # 2026-07-24 bigtop launcher died on exactly that.
        return " ".join(shlex.quote(part) for part in cmd_parts)

    # ------------------------------------------------------------------
    # which Maven runs (Plan 7 §A1)
    # ------------------------------------------------------------------

    WRAPPER_PROPERTIES = ".mvn/wrapper/maven-wrapper.properties"
    WRAPPER_ARCHIVE_PREREQUISITES = {
        "zip": {"executable": "unzip", "package": "unzip"},
        "tar.gz": {"executable": "tar", "package": "tar"},
    }
    WRAPPER_PREREQUISITE_STATE = {
        executable: f"/workspace/.setup_agent/maven_wrapper_prerequisites/{executable}.json"
        for executable in ("unzip", "tar")
    }

    @staticmethod
    def _maven_wrapper_property(properties_text: str, wanted: str) -> Optional[str]:
        """Return one active Java-properties value without interpreting it.

        Maven Wrapper commonly escapes the URL's colon as ``\\:``.  Unescaping
        that spelling is normalization, not a URL rewrite; the checkout file
        is never modified.
        """
        for line in (properties_text or "").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "!")):
                continue
            key, separator, value = stripped.partition("=")
            if separator and key.strip() == wanted:
                return value.strip().replace("\\:", ":")
        return None

    @classmethod
    def _maven_wrapper_distribution_facts(cls, properties_text: str) -> Dict[str, str]:
        """Describe the exact distribution/checksum domain named by the repo."""
        url = cls._maven_wrapper_property(properties_text, "distributionUrl")
        if not url:
            return {}
        archive_path = url.lower().split("?", 1)[0].split("#", 1)[0]
        if archive_path.endswith(".tar.gz") or archive_path.endswith(".tgz"):
            archive_type = "tar.gz"
        elif archive_path.endswith(".zip"):
            archive_type = "zip"
        else:
            archive_type = "unknown"
        facts = {
            "archive_type": archive_type,
            "checksum_domain": f"distribution_url:{archive_type}",
            "distribution_url": url,
        }
        checksum = cls._maven_wrapper_property(
            properties_text,
            "distributionSha256Sum",
        )
        if checksum:
            facts["distribution_sha256"] = checksum
        return facts

    @staticmethod
    def _maven_wrapper_pinned_version(properties_text: str) -> Optional[str]:
        """The Maven version a wrapper's distributionUrl states, when it states one.

        Live camel: `distributionUrl=https://.../apache-maven/3.9.11/
        apache-maven-3.9.11-bin.zip` pins 3.9.11. A URL naming no version
        (a `latest` alias, a private mirror) pins nothing, and an absent fact
        stays an absent key.
        """
        url = MavenTool._maven_wrapper_property(properties_text, "distributionUrl")
        if url:
            match = re.search(r"apache-maven-(\d[\w.\-]*?)-(?:bin|src)\.", url)
            if match:
                return match.group(1)
            match = re.search(r"/(\d+(?:\.\d+)+(?:-[\w.]+)?)/", url)
            if match:
                return match.group(1)
        return None

    def _maven_wrapper_facts(self, directory: str) -> Dict[str, Any]:
        """What the checkout at `directory` says about its own ./mvnw.

        Returns `{}` when the directory states nothing — no wrapper, or no
        orchestrator to ask. Absent facts are absent keys.
        """
        if not self.orchestrator or not directory:
            return {}
        root = directory.rstrip("/") or "/"
        wrapper = f"{root}/mvnw"
        quoted = shlex.quote(wrapper)
        probe = self.orchestrator.execute_command(
            f"if [ -x {quoted} ]; then echo EXECUTABLE; "
            f"elif [ -f {quoted} ]; then echo PRESENT; else echo MISSING; fi"
        )
        marker = (probe.get("output") or "").strip()
        if "EXECUTABLE" not in marker and "PRESENT" not in marker:
            return {}

        facts: Dict[str, Any] = {
            "wrapper_path": wrapper,
            "executable": "EXECUTABLE" in marker,
            "root": root,
        }
        properties = self.orchestrator.execute_command(
            f"cat {shlex.quote(f'{root}/{self.WRAPPER_PROPERTIES}')} 2>/dev/null"
        )
        if properties.get("exit_code") != 0 or properties.get("success") is False:
            facts["properties_status"] = "unreadable"
            return facts
        facts["properties_status"] = "available"
        properties_text = properties.get("output") or ""
        pinned = self._maven_wrapper_pinned_version(properties_text)
        if pinned:
            facts["pinned_version"] = pinned
        facts.update(self._maven_wrapper_distribution_facts(properties_text))
        return facts

    def _probe_wrapper_prerequisite(self, executable: str) -> bool:
        result = self.orchestrator.execute_command(f"command -v {shlex.quote(executable)}")
        return bool(result.get("exit_code") == 0 and (result.get("output") or "").strip())

    def _read_wrapper_prerequisite_state(
        self,
        executable: str,
    ) -> tuple[str, Optional[Dict[str, Any]]]:
        path = self.WRAPPER_PREREQUISITE_STATE[executable]
        try:
            content = read_container_text(
                self.orchestrator,
                path,
                exact_bytes=True,
            )
        except ContainerFileReadError:
            return "unreadable", None
        if content is None:
            return "absent", None
        try:
            state = json.loads(content)
        except (TypeError, ValueError):
            return "corrupt", None
        if not isinstance(state, dict) or state.get("executable") != executable:
            return "corrupt", None
        return "present", state

    def _write_wrapper_prerequisite_state(
        self,
        executable: str,
        package: str,
        status: str,
    ) -> bool:
        state = {
            "executable": executable,
            "install_attempted": True,
            "package": package,
            "schema_version": 1,
            "status": status,
        }
        result = write_container_text_atomic(
            self.orchestrator,
            self.WRAPPER_PREREQUISITE_STATE[executable],
            json.dumps(state, sort_keys=True, separators=(",", ":")),
            validate_json=True,
        )
        return result.persisted

    def _ensure_wrapper_prerequisite(self, archive_type: str) -> Dict[str, Any]:
        """Mechanically close one allowlisted extractor before dispatch.

        The idempotence file is a provisioning fact only.  It is deliberately
        not loop/progress authority.  We persist ``attempting`` before apt so a
        crash cannot turn one approved mechanical attempt into an unbounded
        retry series.
        """
        prerequisite = self.WRAPPER_ARCHIVE_PREREQUISITES[archive_type]
        executable = prerequisite["executable"]
        package = prerequisite["package"]
        base = {
            "executable": executable,
            "package": package,
        }
        if self._probe_wrapper_prerequisite(executable):
            return {
                **base,
                "provision_attempted": False,
                "status": "available",
            }

        state_status, state = self._read_wrapper_prerequisite_state(executable)
        if state_status in {"unreadable", "corrupt"}:
            return {
                **base,
                "provision_attempted": False,
                "status": f"state_{state_status}",
            }
        if state and state.get("install_attempted") is True:
            return {
                **base,
                "provision_attempted": True,
                "status": "install_failed",
            }

        if not self._write_wrapper_prerequisite_state(
            executable,
            package,
            "attempting",
        ):
            return {
                **base,
                "provision_attempted": False,
                "status": "state_unpersisted",
            }

        # This is harness-owned run-start policy.  Package and executable come
        # only from WRAPPER_ARCHIVE_PREREQUISITES; no model text enters either
        # command and no human approval is requested mid-run.
        self.orchestrator.execute_command("DEBIAN_FRONTEND=noninteractive apt-get update -qq")
        self.orchestrator.execute_command(
            f"DEBIAN_FRONTEND=noninteractive apt-get install -y {package}"
        )
        available = self._probe_wrapper_prerequisite(executable)
        final_status = "provisioned" if available else "failed"
        self._write_wrapper_prerequisite_state(
            executable,
            package,
            final_status,
        )
        return {
            **base,
            "provision_attempted": True,
            "status": "provisioned" if available else "install_failed",
        }

    def _choose_maven_runner(
        self,
        working_directory: str,
        use_wrapper: Optional[bool],
        requirements: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, Dict[str, Any], Optional[str], Optional[Dict[str, str]]]:
        """Whether to prefer the wrapper, which Maven that makes the runner, why.

        The project's own wrapper wins when the checkout ships an executable
        one: it is what the project asks to be built with, down to the resolver
        its `.mvn/extensions.xml` was compiled against (live camel: a registered
        Maven died in `org.eclipse.aether.SessionData.computeIfAbsent` before
        compiling a line). An explicit `use_wrapper=False` from a caller still
        wins over the checkout.

        The preference and the recorded runner are separate answers: a caller
        may force the preference on a checkout that ships no usable wrapper,
        and the record then states what is actually there, not what was asked.
        """
        if use_wrapper is False:
            return (
                False,
                {
                    "archive_type": None,
                    "fallback_reason": None,
                    "prerequisite": {
                        "provision_attempted": False,
                        "status": "not_applicable",
                    },
                    "runner": "registered",
                    "reason": _CALLER_DECLINED_WRAPPER,
                },
                None,
                None,
            )
        forced = use_wrapper is True

        # The invocation's own working directory, then the surveyed project
        # root it targets when the pre-flight already read one (the facade
        # reads the manifest a layer up and passes none — the choice then rests
        # on the directory the command actually runs in).
        searched = [working_directory]
        build_root = ((requirements or {}).get("build_root") or "").rstrip("/")
        if build_root and build_root != (working_directory or "").rstrip("/"):
            searched.append(build_root)

        facts: Dict[str, Any] = {}
        for directory in searched:
            facts = self._maven_wrapper_facts(directory)
            if facts:
                break

        if not facts:
            return (
                forced,
                {
                    "archive_type": None,
                    "fallback_reason": None,
                    "prerequisite": {
                        "provision_attempted": False,
                        "status": "not_applicable",
                    },
                    "runner": "registered",
                    "reason": f"no ./mvnw in {' or '.join(searched)}",
                },
                None,
                None,
            )

        wrapper_path = facts["wrapper_path"]
        pinned = facts.get("pinned_version")
        pin_fact: Dict[str, Any] = {"pinned_version": pinned} if pinned else {}
        distribution_facts: Dict[str, Any] = {
            key: facts[key]
            for key in (
                "archive_type",
                "checksum_domain",
                "distribution_sha256",
                "distribution_url",
                "properties_status",
            )
            if key in facts
        }
        if not facts["executable"]:
            return (
                forced,
                {
                    **distribution_facts,
                    "archive_type": facts.get("archive_type"),
                    "fallback_reason": f"{wrapper_path} is not executable",
                    "prerequisite": {
                        "provision_attempted": False,
                        "status": "not_checked",
                    },
                    "runner": "registered",
                    "reason": f"{wrapper_path} is not executable",
                    "wrapper_path": wrapper_path,
                    "wrapper_root": facts["root"],
                    **pin_fact,
                },
                "[toolchain] ./mvnw is present but not executable — using the registered Maven",
                None,
            )

        archive_type = facts.get("archive_type")
        prerequisite_result: Dict[str, Any]
        failure: Optional[Dict[str, str]]
        if facts.get("properties_status") == "unreadable":
            prerequisite_result = {
                "provision_attempted": False,
                "status": "properties_unreadable",
            }
            failure = {
                "code": "wrapper_properties_unreadable",
                "executable": "archive_extractor",
            }
        elif archive_type == "unknown":
            prerequisite_result = {
                "provision_attempted": False,
                "status": "unsupported_archive",
            }
            failure = {
                "code": "wrapper_archive_type_unsupported",
                "executable": "archive_extractor",
            }
        elif archive_type in self.WRAPPER_ARCHIVE_PREREQUISITES:
            prerequisite_result = self._ensure_wrapper_prerequisite(archive_type)
            failure = (
                None
                if prerequisite_result["status"] in {"available", "provisioned"}
                else {
                    "code": (
                        f"prerequisite_executable_missing:{prerequisite_result['executable']}"
                    ),
                    "executable": prerequisite_result["executable"],
                }
            )
        else:
            # Legacy/script-only test wrappers may omit distributionUrl.  There
            # is then no stated archive whose extractor the harness can check.
            prerequisite_result = {
                "provision_attempted": False,
                "status": "not_declared",
            }
            failure = None

        choice = {
            **distribution_facts,
            "archive_type": archive_type,
            "fallback_reason": None,
            "prerequisite": prerequisite_result,
            "runner": "wrapper" if failure is None else "unavailable",
            "reason": (
                f"the checkout ships an executable {wrapper_path}"
                if failure is None
                else f"{wrapper_path} prerequisite is unavailable"
            ),
            "wrapper_path": wrapper_path,
            "wrapper_root": facts["root"],
            **pin_fact,
        }
        if failure is not None:
            return (
                False,
                choice,
                (f"[toolchain] {wrapper_path} was not dispatched: " f"{failure['code']}"),
                failure,
            )

        return (
            True,
            choice,
            "[toolchain] using the project's own ./mvnw"
            + (f" (pins Maven {pinned})" if pinned else ""),
            None,
        )

    def _project_maven_version_range(
        self,
        working_directory: str,
        *,
        bare_as_minimum: bool = False,
    ) -> Optional[ToolVersionRequirement]:
        """Return an explicit POM requireMavenVersion range, and only a range.

        ``bare_as_minimum``: a bare version (`<version>3.9.10</version>`) is
        read as the enforcer reads it, a minimum (`[3.9.10,)`). Only the
        choice of the Maven to install asks for that.
        """
        root = (working_directory or "/workspace").rstrip("/") or "/"
        result = self.orchestrator.execute_command(f"cat {shlex.quote(f'{root}/pom.xml')}")
        if result.get("exit_code") != 0:
            return None
        active_pom = re.sub(
            r"<!--.*?-->",
            "",
            result.get("output") or "",
            flags=re.DOTALL,
        )
        match = re.search(
            r"<requireMavenVersion\b[^>]*>.*?<version\b[^>]*>\s*([^<]+?)\s*"
            r"</version>.*?</requireMavenVersion>",
            active_pom,
            re.DOTALL | re.IGNORECASE,
        )
        if not match:
            return None
        requirement = ToolVersionRequirement.from_raw(
            match.group(1),
            source="project_metadata",
        )
        if requirement and requirement.kind in {"range", "minimum", "maximum"}:
            return requirement
        if (
            bare_as_minimum
            and requirement is not None
            and requirement.kind == "exact"
            and normalize_maven_floor(requirement.raw)
        ):
            return ToolVersionRequirement(
                raw=f"[{requirement.raw},)", source="project_metadata", kind="range"
            )
        return None

    def _candidate_matches_requirement(
        self,
        version: Optional[str],
        requirement: ToolVersionRequirement,
    ) -> bool:
        comparator = getattr(self.toolchain_manager, "matches_requirement", None)
        if callable(comparator):
            try:
                return bool(comparator(version, requirement))
            except Exception:
                return False
        # Without the resolver's comparator, only byte-identical exact versions
        # are proof.  Reimplementing Maven range semantics here would let the
        # selection and fallback policies disagree.
        return bool(
            version
            and requirement.kind == "exact"
            and str(version).strip() == requirement.raw.strip()
        )

    def _wrapper_fallback_proof(
        self,
        resolved_maven,
        runner_choice: Dict[str, Any],
        working_directory: str,
    ) -> tuple[bool, str]:
        if (
            not resolved_maven
            or resolved_maven.candidate.source == "wrapper"
            or resolved_maven.candidate.path == runner_choice.get("wrapper_path")
        ):
            return False, "no registered Maven candidate is available"
        candidate = resolved_maven.candidate
        version = candidate.version
        if not version:
            return False, "the registered Maven version is unknown"

        pinned = runner_choice.get("pinned_version")
        if pinned:
            exact = ToolVersionRequirement.from_raw(
                str(pinned),
                source="project_metadata",
            )
            if exact and self._candidate_matches_requirement(version, exact):
                return (
                    True,
                    (
                        f"{runner_choice['prerequisite']['executable']} provisioning failed; "
                        f"registered Maven {version} exactly matches wrapper Maven {pinned}"
                    ),
                )

        project_range = self._project_maven_version_range(
            str(runner_choice.get("wrapper_root") or working_directory)
        )
        if project_range and self._candidate_matches_requirement(version, project_range):
            return (
                True,
                (
                    f"{runner_choice['prerequisite']['executable']} provisioning failed; "
                    f"registered Maven {version} satisfies project-declared range "
                    f"{project_range.raw}"
                ),
            )
        return (
            False,
            (
                f"registered Maven {version} neither exactly matches wrapper Maven "
                f"{pinned or 'unknown'} nor satisfies an explicit project Maven range"
            ),
        )

    def _maven_wrapper_prerequisite_failure_result(
        self,
        failure: Dict[str, str],
        working_directory: str,
    ) -> ToolResult:
        executable = failure["executable"]
        return ToolResult.completed_failure(
            output=(
                f"Harness runner prerequisite {executable!r} is unavailable; "
                "the Maven wrapper was not dispatched."
            ),
            error=failure["code"],
            error_code=failure["code"],
            suggestions=[],
            metadata={
                "runner_dispatched": False,
                "working_directory": working_directory,
            },
        )

    def _resolve_maven_executable(
        self,
        working_directory: str,
        version_requirement: Optional[ToolVersionRequirement] = None,
        prefer_wrapper: bool = False,
    ):
        if not self.toolchain_manager:
            return None
        return self.toolchain_manager.resolve(
            ToolchainSpec(
                name="maven",
                executable="mvn",
                version_requirement=version_requirement,
                prefer_wrapper=prefer_wrapper,
            ),
            working_directory=working_directory,
        )

    def _maven_runtime_metadata(self, resolved_maven, maven_executable: str) -> Dict[str, Any]:
        if resolved_maven:
            candidate = resolved_maven.candidate
            return {
                "executable": candidate.path,
                "version": candidate.version,
                "source": candidate.source,
            }
        return {
            "executable": maven_executable,
            "version": None,
            "source": "wrapper" if maven_executable == "./mvnw" else "path",
        }

    def _maven_version_requirement_metadata(
        self, requirement: ToolVersionRequirement | None
    ) -> Optional[Dict[str, str]]:
        if not requirement:
            return None
        return {
            "raw": requirement.raw,
            "source": requirement.source,
            "kind": requirement.kind,
        }

    def _normalize_maven_version_command(self, command: Any) -> Optional[str]:
        if isinstance(command, list):
            command = " ".join(command)
        try:
            tokens = shlex.split(str(command or ""))
        except ValueError:
            return None

        version_flags = {"-version", "--version", "-v"}
        if len(tokens) == 1 and tokens[0] in version_flags:
            return tokens[0]
        if len(tokens) == 2 and tokens[0].rsplit("/", 1)[-1] in {"mvn", "mvnw"}:
            if tokens[1] in version_flags:
                return tokens[1]
        return None

    def _maven_runtime_repair_facts(
        self, requirement: ToolVersionRequirement, runtime: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Current API affordance, verified against the entire version requirement.

        This supplies context for a model-owned call; it neither schedules a
        repair nor grants an execution envelope. Legacy suggestion strings do
        not enter the observation formatter through this path.
        """
        facts: Dict[str, Any] = {
            "maven_requirement": {"raw": requirement.raw, "source": requirement.source},
            "observed_maven": runtime or {},
        }
        floor = nearest_installable_floor(floor_from_requirement(requirement.raw))
        version = maven_distribution_for_floor(floor) if floor else None
        if version and self._version_satisfies_requirement(
            version, requirement.raw, requirement.kind
        ):
            facts["available_setup_call"] = {
                "tool": "project",
                "params": {
                    "action": "provision",
                    "maven_version": floor,
                    **(
                        {"requirement": requirement.raw}
                        if requirement.source == "acceptance_task"
                        else {}
                    ),
                },
                "installs_version": version,
                "effect": "Install an Apache Maven distribution, activate it, and verify the active mvn. Then retry the required build/test command.",
            }
        return facts

    def _maven_version_not_resolved_result(
        self,
        required_version: ToolVersionRequirement,
        working_directory: str,
        registered=None,
    ) -> ToolResult:
        """Refuse the requirement, and name the exits the refusal actually has.

        jackrabbit d2r4 (logs/d2r4-20260815/slices/jackrabbit.md slice 9): Maven
        3.8.7 was installed by `project(action='provision', packages=['maven'])`,
        registered and activated by `project(action='env', ...)` with a measured
        version, and the build then asserted
        `maven_version_requirement="[3.9,)"` — the model's own parameter,
        recorded `source: "tool_parameter"`. The refusal named no registered
        runtime and closed with "the same Maven requirement remains binding on
        any retry", which for a requirement this call itself supplied is not
        true: the next call may simply omit it. The model searched for a wrapper
        that did not exist and blocked the phase.

        Every named exit was verified against the engine before being written.
        Omitting the parameter leaves `contract_requirement` empty when nothing
        is persisted, and resolution then accepts the registered candidate —
        which is what the requirement-free resolution above just proved.
        `project(action='provision', maven_version=<floor>)` (task #61) is the
        one call that installs an Apache distribution for that floor under
        /opt, activates it in the runtime overlay, and verifies `mvn -version`
        in the domain later dispatches resolve; the floor it is given is the
        lowest line the harness can install that SATISFIES this requirement,
        because a floor no archive answers (`[3.7,)`) would name a call whose
        only reply is MAVEN_DISTRIBUTION_UNKNOWN. When no installable line
        satisfies it, the move is omitted rather than invented. And
        `project(action='env', tool='maven', executable=..., requirement=...)`
        registers a distribution that is already on disk, canonicalizing its
        bin/mvn, probing `-version`, and enforcing the very requirement being
        held. No move is offered that
        would install the wrong version: `project(action='provision',
        packages=['maven'])` is deliberately NOT named here, because apt is
        what already produced the 3.8.7 that fails this constraint.
        """
        candidate = getattr(registered, "candidate", None)
        metadata: Dict[str, Any] = {
            "working_directory": working_directory,
            "maven_version_requirement": {
                "raw": required_version.raw,
                "source": required_version.source,
                "kind": required_version.kind,
            },
        }
        suggestions = [f"No observed executable/version pair satisfies {required_version.raw}"]
        model_asserted = required_version.source == "tool_parameter"
        if candidate is None:
            suggestions.append(
                "A subsequent model-owned action must establish a matching executable "
                "and version fact"
            )
        else:
            version = str(getattr(candidate, "version", "") or "").strip()
            stated = f"Maven {version}" if version else "a Maven of unstated version"
            metadata["registered_maven"] = {
                "executable": candidate.path,
                "version": version or None,
                "source": candidate.source,
            }
            suggestions.append(
                f"Registered and resolvable without this requirement: {stated} at "
                f"{candidate.path}"
            )
            if model_asserted:
                suggestions.append(
                    f"{required_version.raw} is this call's own maven_version_requirement, "
                    f"not a project-observed constraint — re-dispatch the same build with "
                    f"maven_version_requirement omitted to run on {stated}"
                )
        floor = nearest_installable_floor(floor_from_requirement(required_version.raw))
        if floor:
            suggestions.append(
                f"To hold {required_version.raw}, install a Maven that satisfies it: "
                f"project(action='provision', maven_version='{floor}') installs the Apache "
                f"distribution under /opt, activates it, and verifies mvn -version in the "
                f"domain this build resolves"
            )
        suggestions.append(
            f"For a distribution already on disk, register it instead: "
            f"project(action='env', tool='maven', executable='<distribution>/bin/mvn', "
            f"requirement='{required_version.raw}', activate=True)"
        )
        if not model_asserted:
            # True only of a constraint this call did not create: a persisted or
            # runner-observed requirement survives any retry that omits the
            # parameter, because the parameter is not where it came from.
            suggestions.append("The same Maven requirement remains binding on any retry")
        return ToolResult.completed_failure(
            output="",
            error=f"No Maven executable satisfies requested version {required_version.raw}",
            error_code="MAVEN_VERSION_NOT_RESOLVED",
            suggestions=suggestions,
            metadata=metadata,
            facts=self._maven_runtime_repair_facts(
                required_version, metadata.get("registered_maven")
            ),
        )

    def _maven_executable_not_resolved_result(self, working_directory: str) -> ToolResult:
        return ToolResult.completed_failure(
            output="",
            error="No Maven executable could be resolved by the toolchain manager",
            error_code="MAVEN_EXECUTABLE_NOT_RESOLVED",
            suggestions=[
                "No project wrapper or registered Maven executable was resolved",
                "The active environment overlay and project wrapper evidence constrain runtime selection",
                "A Maven retry requires a model-owned action that first establishes an executable/version fact",
            ],
            metadata={"working_directory": working_directory},
        )

    @staticmethod
    def extract_version_requirement_from_output(output: str) -> ToolVersionRequirement | None:
        # Maven Enforcer uses the same "allowed range" wording for
        # RequireMavenVersion and RequireJavaVersion.  A free-floating range
        # match turns "Detected JDK Version ... [17,)" into a Maven 17
        # requirement, persists it to the runtime overlay, and blocks the
        # otherwise-correct JDK retry.  Require the Maven identity and its
        # range to occur in the same diagnostic line; a wrapped/ambiguous
        # message is safer to leave unclassified than to poison runtime state.
        raw_range = maven_version_range(output)
        if raw_range is None:
            return None
        return ToolVersionRequirement(raw=raw_range, source="build_error", kind="range")

    def _append_maven_property(self, properties: Any, prop: str) -> Any:
        prop_name = prop.split("=", 1)[0]
        if not properties:
            return prop

        if isinstance(properties, list):
            updated = list(properties)
            if not self._has_maven_property(updated, prop_name):
                updated.append(prop)
            return updated

        if self._has_maven_property(properties, prop_name):
            return properties
        return f"{properties},{prop}"

    def _has_maven_property(self, properties: Any, prop_name: str) -> bool:
        if isinstance(properties, list):
            return any(self._property_name(entry) == prop_name for entry in properties)
        return any(
            self._property_name(entry.strip()) == prop_name
            for entry in str(properties).split(",")
            if entry.strip()
        )

    def _property_name(self, prop: Any) -> str:
        cleaned = str(prop).strip()
        if cleaned.startswith("-D"):
            cleaned = cleaned[2:]
        return cleaned.split("=", 1)[0]

    def _timeout_result_from_command(
        self,
        result: Dict[str, Any],
        maven_cmd: str,
        command: str,
        maven_runtime: Optional[Dict[str, Any]] = None,
        maven_version_requirement: Optional[Dict[str, str]] = None,
    ) -> ToolResult:
        reason = str(result.get("termination_reason") or "unknown")
        sanitized_reason = re.sub(r"[^A-Za-z0-9]+", "_", reason).strip("_").upper()
        error_code = f"TIMEOUT_{sanitized_reason or 'UNKNOWN'}"
        execution_time = result.get("execution_time", 0)
        try:
            execution_time_display = float(execution_time)
        except (TypeError, ValueError):
            execution_time_display = 0.0
        suggestions = [
            "Break the Maven build into smaller phases",
            "Run dependency resolution before the full build",
            "Retry with a narrower module or test selection",
        ]
        metadata = {
            "termination_reason": reason,
            "execution_time": execution_time,
            "command": maven_cmd,
            "runner_dispatched": result.get("runner_dispatched") is True,
            "final_runner_dispatched": result.get("final_runner_dispatched") is True,
            "requested_command": command,
            "exit_code": result.get("exit_code"),
            "tool_type": "maven",
        }
        if maven_runtime:
            metadata["maven_runtime"] = maven_runtime
        if maven_version_requirement:
            metadata["maven_version_requirement"] = maven_version_requirement

        return ToolResult.terminal_failure(
            invocation_status="timeout",
            output=(
                f"Maven command timed out due to {reason} after " f"{execution_time_display:.1f}s."
            ),
            error=f"Maven command timed out ({reason})",
            error_code=error_code,
            suggestions=suggestions,
            raw_output=result.get("output"),
            metadata=metadata,
        )

    def _setup_java_environment(self):
        """Setup JAVA_HOME environment variable for newly installed JDK."""
        try:
            # Find JAVA_HOME for the latest JDK
            find_java_result = self.orchestrator.execute_command(
                "find /usr/lib/jvm -name 'java-*-openjdk*' -type d | sort -V | tail -1"
            )

            if find_java_result["exit_code"] == 0 and find_java_result["output"].strip():
                java_home = find_java_result["output"].strip()
                logger.info(f"Found Java installation at: {java_home}")

                # Set JAVA_HOME system-wide
                java_env_commands = [
                    f"echo 'export JAVA_HOME={java_home}' >> /etc/profile",
                    f"echo 'export JAVA_HOME={java_home}' >> /root/.bashrc",
                    f"echo 'export PATH=$JAVA_HOME/bin:$PATH' >> /etc/profile",
                    f"echo 'export PATH=$JAVA_HOME/bin:$PATH' >> /root/.bashrc",
                ]

                for cmd in java_env_commands:
                    result = self.orchestrator.execute_command(cmd)
                    if not result["success"]:
                        logger.warning(f"Failed to execute: {cmd}")

                # Also update current session environment
                self.orchestrator.execute_command(f"export JAVA_HOME={java_home}")
                self.orchestrator.execute_command(f"export PATH=$JAVA_HOME/bin:$PATH")

                logger.info(f"Set JAVA_HOME to {java_home}")
                return java_home
            else:
                logger.warning("Could not find Java installation directory")
                return None

        except Exception as e:
            logger.warning(f"Failed to setup Java environment: {e}")
            return None

    def _is_multi_module_project(self, working_directory: str) -> bool:
        """Check if this is a multi-module Maven project."""
        if not self.orchestrator:
            return False

        try:
            # Check for <modules> tag in the root pom.xml
            check_cmd = f"grep -q '<modules>' {working_directory}/pom.xml 2>/dev/null && echo 'HAS_MODULES' || echo 'NO_MODULES'"
            result = self.orchestrator.execute_command(check_cmd)
            return result.get("success", False) and "HAS_MODULES" in result.get("output", "")
        except Exception:
            return False

    def _get_module_info(self, working_directory: str) -> dict:
        """Get information about modules in a multi-module project."""
        if not self.orchestrator:
            return {"modules": [], "module_count": 0}

        try:
            # Extract module names from pom.xml
            extract_cmd = f"grep -A 100 '<modules>' {working_directory}/pom.xml 2>/dev/null | grep '<module>' | sed 's/.*<module>\\(.*\\)<\\/module>.*/\\1/' | head -20"
            result = self.orchestrator.execute_command(extract_cmd)

            if result.get("success", False) and result.get("output"):
                modules = [m.strip() for m in result["output"].split("\n") if m.strip()]
                return {"modules": modules, "module_count": len(modules)}

            return {"modules": [], "module_count": 0}
        except Exception as e:
            logger.debug(f"Failed to get module info: {e}")
            return {"modules": [], "module_count": 0}

    def _validate_pom_exists(self, working_directory: str, pom_file: str = None) -> dict:
        """Validate that pom.xml exists and is accessible."""
        if not self.orchestrator:
            return {"exists": False, "error": "No orchestrator available"}

        # Check for pom.xml in working directory
        pom_path = pom_file if pom_file else f"{working_directory}/pom.xml"
        check_cmd = f"test -f {pom_path} && echo 'EXISTS' || echo 'NOT_FOUND'"

        try:
            result = self.orchestrator.execute_command(check_cmd)
            exists = "EXISTS" in result.get("output", "")

            if not exists:
                # Try to find pom.xml in subdirectories and parent directories
                find_cmd = f"find {working_directory} -name pom.xml -type f 2>/dev/null | head -10"
                find_result = self.orchestrator.execute_command(find_cmd)
                found_poms = [
                    p.strip() for p in find_result.get("output", "").split("\n") if p.strip()
                ]

                # For multi-module projects like Struts, prioritize root pom.xml
                root_pom = None
                for pom in found_poms:
                    # Check if this is likely a root pom.xml (contains <modules> or is shortest path)
                    if pom.count("/") < 4:  # Likely root level
                        check_modules_cmd = f"grep -q '<modules>' {pom} 2>/dev/null && echo 'HAS_MODULES' || echo 'NO_MODULES'"
                        modules_result = self.orchestrator.execute_command(check_modules_cmd)
                        if "HAS_MODULES" in modules_result.get("output", ""):
                            root_pom = pom
                            break

                # If we found a root pom, suggest it first
                if root_pom:
                    found_poms = [root_pom] + [p for p in found_poms if p != root_pom]

                return {
                    "exists": False,
                    "searched_path": pom_path,
                    "found_alternatives": found_poms,
                    "working_directory": working_directory,
                    "suggested_root": root_pom,
                }

            return {"exists": True, "path": pom_path}

        except Exception as e:
            return {"exists": False, "error": str(e)}

    def _handle_missing_pom(self, validation_result: dict, working_directory: str) -> ToolResult:
        """Return observed repository-layout facts when the selected POM is absent."""
        suggestions = [
            f"Selected working directory: {working_directory}",
            "No pom.xml was observed in that directory",
        ]

        # Report candidates found by the bounded probe without choosing the
        # model's next working directory or authoring its next tool call.
        if validation_result.get("found_alternatives"):
            suggestions.append("POM files observed by the repository-layout probe:")

            suggested_root = validation_result.get("suggested_root")
            if suggested_root:
                suggestions.append(f"POM with a <modules> declaration: {suggested_root}")

            for pom_path in validation_result["found_alternatives"][:3]:
                if pom_path != suggested_root:
                    suggestions.append(f"Other observed POM: {pom_path}")
            suggestions.append(
                "The model must choose the intended reactor from project/document evidence before retrying"
            )
        else:
            suggestions.append(
                "The bounded repository-layout probe observed no alternative pom.xml"
            )

        return ToolResult.completed_failure(
            output="",
            error=f"No pom.xml found at {validation_result.get('searched_path', working_directory)}",
            error_code="NO_POM_XML",
            suggestions=suggestions,
            metadata={
                "validation_result": validation_result,
                "working_directory": working_directory,
            },
        )

    def _is_maven_installed(self) -> bool:
        """Check if Maven is installed."""
        try:
            result = self.orchestrator.execute_command("which mvn")
            return result["exit_code"] == 0
        except Exception:
            return False

    def _install_maven(
        self,
        working_directory: Optional[str] = None,
        requirements: Optional[Mapping[str, Any]] = None,
        runner_choice: Optional[Mapping[str, Any]] = None,
    ) -> ToolResult:
        """Install Maven when none is installed: the provision route's Maven.

        The same code as `project(action='provision', maven_version=...)`
        (`SystemTool`'s install_maven route): the Apache distribution
        downloaded under /opt, probed by path, activated in the env overlay
        every later dispatch and the bash tool resolve through, and verified
        as a dispatch resolves it. The version is the route's default
        (MAVEN_PROVISION_VERSION), or the one the project states: the
        version its Maven wrapper's distributionUrl names, and a
        requireMavenVersion range in its pom.xml, which the route checks the
        distribution against. When that install fails the call fails with
        the route's own output; the distribution's package is never installed
        instead (apt's Maven 3.8.7 is refused at once by about half the
        development projects).
        """
        floor, requirement, reason, unread_requirement = self._maven_to_install(
            working_directory, requirements, runner_choice
        )
        if floor is None:
            tried = ", ".join(installable_maven_distributions())
            return ToolResult.completed_failure(
                output="",
                error=(
                    "No Maven is installed, and no Apache Maven this harness installs "
                    f"({tried}) satisfies the Maven version the project's pom.xml requires "
                    f"({requirement.raw if requirement else 'unknown'})"
                ),
                error_code="MAVEN_INSTALL_FAILED",
                suggestions=[
                    "No Maven was found, so the tool tried to install one the way "
                    "project(action='provision', maven_version=...) does; none of the "
                    "distributions it installs lies inside that range, and the "
                    "distribution's own Maven package was not installed instead",
                ],
                metadata={
                    "runner_dispatched": False,
                    "tool": "maven",
                    "maven_install": {
                        "maven_version_floor": None,
                        "requirement": requirement.raw if requirement else None,
                        "distributions_tried": list(installable_maven_distributions()),
                        "error_code": "MAVEN_DISTRIBUTION_REQUIREMENT_MISMATCH",
                    },
                },
            )
        logger.info(f"Maven not found, installing Apache Maven for floor {floor}")
        try:
            from .system_tool import SystemTool

            installed = SystemTool(self.orchestrator).execute(
                action="install_maven",
                maven_version=floor,
                requirement=requirement.raw if requirement else None,
            )
        except Exception as exc:
            return ToolResult.completed_failure(
                output="",
                error=f"No Maven is installed, and installing Apache Maven {floor} raised: {exc}",
                error_code="MAVEN_INSTALL_ERROR",
                suggestions=[
                    "No Maven was found, so the tool tried to install one the way "
                    "project(action='provision', maven_version=...) does; the distribution's "
                    "own Maven package was not installed instead",
                ],
                metadata={"runner_dispatched": False, "tool": "maven"},
            )
        route_facts = {
            key: value for key, value in dict(installed.facts or {}).items() if value is not None
        }
        install_facts = {
            "maven_version_floor": floor,
            "requirement": requirement.raw if requirement else None,
            "reason": reason or None,
            **(
                {"unread_requirement": unread_requirement.raw}
                if unread_requirement is not None
                else {}
            ),
            **dict(installed.metadata or {}),
            **({"route_facts": route_facts} if route_facts else {}),
            "error_code": installed.error_code,
        }
        if not installed.succeeded:
            stated = "; ".join(f"{key} {value}" for key, value in route_facts.items())
            return ToolResult.completed_failure(
                output=installed.output or "",
                error=(
                    "No Maven is installed, and installing it the way "
                    f"project(action='provision', maven_version='{floor}') does failed: "
                    f"{installed.error or installed.error_code}"
                    + (f" ({stated})" if stated else "")
                ),
                error_code="MAVEN_INSTALL_FAILED",
                suggestions=[
                    *(installed.suggestions or ()),
                    "No Maven was found, so the tool installed one the way "
                    "project(action='provision', maven_version=...) does, and that install "
                    "failed; the distribution's own Maven package was not installed instead",
                ],
                metadata={"runner_dispatched": False, "tool": "maven", "maven_install": install_facts},
            )
        version = installed.metadata.get("maven_version") or maven_distribution_for_floor(floor)
        if installed.metadata.get("already_active"):
            note = f"[toolchain] Apache Maven {version} is active."
        else:
            note = (
                f"[toolchain] No Maven was installed, so Apache Maven {version} was installed "
                "and made active, as project(action='provision', maven_version=...) installs it"
                + (f" ({reason})" if reason else "")
                + "."
            )
        logger.info(note)
        auto_installed = not installed.metadata.get("already_active")
        # Every answer of this call carries what was installed and why
        # (`_apply_invocation_receipt`), a handed-off or timed-out build too.
        self._pending_maven_install = {
            "line": note,
            "metadata": {"auto_installed": auto_installed, "maven_install": install_facts},
        }
        return ToolResult.completed_success(
            output=note,
            metadata={"auto_installed": auto_installed, "maven_install": install_facts},
        )

    def _maven_to_install(
        self,
        working_directory: Optional[str],
        requirements: Optional[Mapping[str, Any]],
        runner_choice: Optional[Mapping[str, Any]],
    ) -> tuple[
        Optional[str], Optional[ToolVersionRequirement], str, Optional[ToolVersionRequirement]
    ]:
        """(the floor to ask the provision route for, the POM's Maven range or
        None, why the floor is not the default in plain words or "", the POM's
        Maven range when this harness cannot read it, else None).

        The order: the version the project's Maven wrapper names, when the
        route can install it; else the route's default. When the POM states
        a requireMavenVersion range that one does not satisfy, the newest
        distribution the route can install that lies inside the range (a
        range's lower bound would pick the oldest, Maven 3.3.9 for
        `[3.2.5,3.9)`, which current plugins refuse by their own
        prerequisite). When no installable distribution lies inside the
        range, the floor is None and the call fails saying so. That is said
        only of a range the matcher can read: one it cannot (a `${...}`
        property for a bound) is not checked, the floor stands, and the
        reason says the range was not read.
        """
        choice = dict(runner_choice or {})
        pinned = choice.get("pinned_version")
        if not pinned and choice.get("reason") == _CALLER_DECLINED_WRAPPER and working_directory:
            # The call ran `mvn`, so the runner choice did not read ./mvnw;
            # what it pins is still the version the project states.
            searched = [working_directory]
            build_root = str((requirements or {}).get("build_root") or "").rstrip("/")
            if build_root and build_root != working_directory.rstrip("/"):
                searched.append(build_root)
            for directory in searched:
                facts = self._maven_wrapper_facts(directory)
                if facts:
                    pinned = facts.get("pinned_version")
                    break
        floor, reason = MAVEN_PROVISION_VERSION, ""
        requirement = (
            self._project_maven_version_range(working_directory, bare_as_minimum=True)
            if working_directory
            else None
        )
        readable = requirement is not None and ToolchainManager(None).reads_requirement(
            requirement
        )
        exact = normalize_maven_floor(pinned) if pinned else None
        if exact and maven_distribution_for_floor(exact) == exact:
            floor = exact
            reason = f"{floor} is the version the project's Maven wrapper names"
        elif pinned:
            # No distribution of the pinned version: the lowest release of its
            # line that is not below the pin and that the POM's range admits.
            # A release below the pin is never the answer to it.
            line = ".".join(exact.split(".")[:2]) if exact else None
            matcher = ToolchainManager(None)
            on_line = installable_on_line_not_below(exact) if exact else ()
            nearest = next(
                (
                    candidate
                    for candidate in on_line
                    if not readable or matcher.matches_requirement(candidate, requirement)
                ),
                None,
            )
            if nearest is not None:
                floor = nearest
                reason = (
                    f"the project's Maven wrapper names {pinned}, which this harness does "
                    f"not install, so the nearest {line} release not below it was installed"
                )
            elif on_line:
                # The harness has releases of the line not below the pin; the
                # POM's range is what excludes them.
                reason = (
                    f"the project's Maven wrapper names {pinned}, which this harness does "
                    f"not install, and the {line} releases not below it "
                    f"({', '.join(on_line)}) are outside the Maven range "
                    f"{requirement.raw} the project's pom.xml states, so the default "
                    "was installed"
                )
            elif line:
                reason = (
                    f"the project's Maven wrapper names {pinned}, and this harness installs "
                    f"no {line} release that is not below it, so the default was installed"
                )
            else:
                reason = (
                    f"the project's Maven wrapper names {pinned}, which is not a Maven this "
                    "harness installs, so the default was installed"
                )
        if requirement is not None and not readable:
            # A range this harness cannot read (a `${...}` property for a
            # bound) refuses every version, so it says nothing about which
            # distribution fits: the floor above stands, the route is not
            # asked to check the range, and the answer says it was not read.
            installed = (
                "the default was installed"
                if floor == MAVEN_PROVISION_VERSION
                else f"{maven_distribution_for_floor(floor) or floor} was installed"
            )
            unread = (
                f"the project's pom.xml states the Maven range {requirement.raw}, which this "
                f"harness cannot read, so {installed} without checking it"
            )
            return floor, None, (f"{reason}; {unread}" if reason else unread), requirement
        if requirement is not None:
            matcher = ToolchainManager(None)
            if not matcher.matches_requirement(maven_distribution_for_floor(floor), requirement):
                candidates = [MAVEN_PROVISION_VERSION, *installable_maven_distributions()]
                inside = next(
                    (
                        version
                        for version in candidates
                        if matcher.matches_requirement(version, requirement)
                    ),
                    None,
                )
                if inside is None:
                    return None, requirement, "", None
                floor = inside
                reason = f"the project's pom.xml requires Maven {requirement.raw}"
        return floor, requirement, reason, None

    def _analyze_maven_output(self, output: str, exit_code: int) -> Dict[str, Any]:
        """Analyze Maven output for key information."""
        # Strip ANSI colour codes FIRST. Maven emits coloured output — "[INFO]"
        # is actually "[\x1b[1;34mINFO\x1b[m]" — which breaks line-oriented regexes
        # that expect a literal "[INFO] <module> ... SUCCESS". This silently made
        # the Reactor Summary parser record ZERO modules on a coloured reactor
        # build (Brooklyn: reactor printed but reactor_summary came back empty),
        # so the module report fell back to the depth-limited filesystem scan.
        output = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", output or "")

        # CRITICAL: Check for BUILD SUCCESS/FAILURE in output, not just exit code
        # Maven can return 0 even when build fails in some scenarios
        has_build_success = "BUILD SUCCESS" in output or "[INFO] BUILD SUCCESS" in output
        has_build_failure = "BUILD FAILURE" in output or "[ERROR] BUILD FAILURE" in output

        # Determine actual build success
        if has_build_failure:
            build_success = False
        elif has_build_success:
            build_success = True
        else:
            # Fallback to exit code if no explicit markers found
            build_success = exit_code == 0

        analysis = {
            "build_success": build_success,
            "has_build_success_marker": has_build_success,
            "has_build_failure_marker": has_build_failure,
            "exit_code": exit_code,
            "phases_executed": [],
            "tests_run": None,
            "compilation_errors": [],
            "test_runtime_error": None,
            "dependency_issues": [],
            "warnings": [],
            "build_time": None,
            "artifacts_created": [],
            "java_version_error": None,  # Added for Maven Enforcer detection
            "enforcer_error": None,  # Store the full enforcer error message
            "pom_parse_error": None,  # Added for POM parsing error detection
            "error_type": None,  # Track specific error type
            "failed_modules": [],
            "failed_tests": [],
            "test_failure_count": 0,
            "test_error_count": 0,
            "surefire_reports": [],
            "skipped_modules": [],
            "reactor_summary": [],
        }

        reactor_blocks = parse_maven_reactor(output)
        analysis.update(_reactor_analysis_fields(output, reactor_blocks))
        reactor_rows = {row.line_number: row for block in reactor_blocks for row in block.rows}

        maven_version_requirement = self.extract_version_requirement_from_output(output)
        if maven_version_requirement:
            analysis["maven_version_requirement"] = {
                "raw": maven_version_requirement.raw,
                "source": maven_version_requirement.source,
                "kind": maven_version_requirement.kind,
            }

        lines = output.split("\n")

        if "Missing argument for option" in output:
            analysis["error_type"] = "CLI_USAGE_ERROR"
            analysis["build_success"] = False

        if "MissingProjectException" in output:
            analysis["error_type"] = analysis.get("error_type") or "MISSING_PROJECT"
            analysis["build_success"] = False

        # Check for POM parsing errors
        if "Non-parseable POM" in output and "Unrecognised tag" in output:
            pom_error_match = re.search(
                r"Non-parseable POM ([^:]+): Unrecognised tag: \'([^\']+)\'.+@(\d+):(\d+)", output
            )
            if pom_error_match:
                analysis["pom_parse_error"] = {
                    "file": pom_error_match.group(1),
                    "tag": pom_error_match.group(2),
                    "line": int(pom_error_match.group(3)),
                    "column": int(pom_error_match.group(4)),
                }
                analysis["error_type"] = "POM_PARSE_ERROR"
                analysis["build_success"] = False  # Override build success for POM errors

        # Check for Maven Enforcer Java version errors
        enforcer_pattern = (
            r"Detected JDK Version: ([\d\.]+).*is not in the allowed range \[([\d\.]+),\)"
        )
        for i, line in enumerate(lines):
            match = re.search(enforcer_pattern, line)
            if match:
                current_version = match.group(1)
                required_version = match.group(2)

                # Normalize versions (1.8 -> 8)
                if current_version.startswith("1."):
                    current_version = current_version[2:]
                if required_version.startswith("1."):
                    required_version = required_version[2:]

                analysis["java_version_error"] = {
                    "current": current_version,
                    "required": required_version,
                    "error_type": "maven_enforcer",
                }
                analysis["enforcer_error"] = line
                logger.info(
                    f"Detected Maven Enforcer Java version error: Current {current_version}, Required {required_version}"
                )
                break

        # Also check for simpler Java version error messages
        if not analysis["java_version_error"]:
            for line_number, line in enumerate(lines, 1):
                if "Java" in line and "required" in line.lower():
                    # Try to extract version numbers
                    version_match = re.search(r"Java (\d+).*required", line, re.IGNORECASE)
                    if version_match:
                        analysis["java_version_error"] = {
                            "current": "unknown",
                            "required": version_match.group(1),
                            "error_type": "generic",
                        }
                        logger.info(
                            f"Detected generic Java version requirement: {version_match.group(1)}"
                        )
                        break

        failed_modules: List[Dict[str, Any]] = []
        failed_tests: List[str] = []
        collecting_failed_tests = False
        last_summary_module: Optional[str] = None
        test_summary_re = re.compile(
            r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)"
        )
        test_execution_boundary_re = re.compile(
            r"--- (?:maven-)?(?:surefire|failsafe)(?:-plugin)?:.* @ .+ ---"
        )
        current_test_execution: Optional[Dict[str, int]] = None
        current_execution_has_final_summary = False
        expecting_final_test_summary = False

        def flush_test_execution() -> None:
            nonlocal current_test_execution
            nonlocal current_execution_has_final_summary
            nonlocal expecting_final_test_summary

            if current_test_execution:
                totals = analysis["tests_run"] or {
                    "total": 0,
                    "failures": 0,
                    "errors": 0,
                    "skipped": 0,
                }
                for key in ("total", "failures", "errors", "skipped"):
                    totals[key] += current_test_execution.get(key, 0)
                analysis["tests_run"] = totals

            current_test_execution = None
            current_execution_has_final_summary = False
            expecting_final_test_summary = False

        for line_number, line in enumerate(lines, 1):
            line = line.strip()

            # Extract executed phases
            if "--- maven-" in line and "plugin:" in line:
                phase_match = re.search(r"--- maven-(\w+)-plugin:", line)
                if phase_match:
                    analysis["phases_executed"].append(phase_match.group(1))
            # New Maven releases shorten maven-surefire-plugin to surefire.
            # This is an execution boundary in either spelling.
            if test_execution_boundary_re.search(line):
                flush_test_execution()

            if re.search(r"\bResults:\s*$", line):
                expecting_final_test_summary = True

            # Extract test results
            if "Tests run:" in line:
                test_match = test_summary_re.search(line)
                if test_match:
                    summary = {
                        "total": int(test_match.group(1)),
                        "failures": int(test_match.group(2)),
                        "errors": int(test_match.group(3)),
                        "skipped": int(test_match.group(4)),
                    }

                    if current_test_execution is None:
                        current_test_execution = {
                            "total": 0,
                            "failures": 0,
                            "errors": 0,
                            "skipped": 0,
                        }

                    if expecting_final_test_summary:
                        current_test_execution = summary
                        current_execution_has_final_summary = True
                        expecting_final_test_summary = False
                    elif current_execution_has_final_summary:
                        current_test_execution = summary
                    else:
                        for key, value in summary.items():
                            current_test_execution[key] += value

            # Java stack frames also contain .java:line; they are runtime
            # context, not javac diagnostics (Curator's Surefire fork crash).
            is_java_frame = re.match(r"\[ERROR\]\s+at\s+\S+\s*\([^()]*\.java:\d+\)", line)
            if (
                "[ERROR]" in line
                and not is_java_frame
                and (".java:" in line or "compilation error" in line.lower())
            ):
                analysis["compilation_errors"].append(line)

            if (
                exit_code != 0
                and line.startswith("[ERROR]")
                and any(
                    diagnostic in line
                    for diagnostic in (
                        "The forked VM terminated without properly saying goodbye",
                        "Error occurred in starting fork, check output in log",
                    )
                )
            ):
                analysis["test_runtime_error"] = analysis["test_runtime_error"] or line

            # Extract dependency issues
            if "Could not resolve dependencies" in line or "Dependency resolution failed" in line:
                analysis["dependency_issues"].append(line)

            # Extract warnings
            if "[WARNING]" in line:
                analysis["warnings"].append(line)

            # Extract build time
            if "Total time:" in line:
                time_match = re.search(r"Total time: (.+)", line)
                if time_match:
                    analysis["build_time"] = time_match.group(1).strip()

            # Extract created artifacts
            if "Building jar:" in line:
                artifact_match = re.search(r"Building jar: (.+)", line)
                if artifact_match:
                    analysis["artifacts_created"].append(artifact_match.group(1).strip())

            module_match = re.search(
                r"The project ([^:]+):([^:]+):([^ ]+) \(([^)]+)\) has (\d+) error", line
            )
            if module_match:
                failed_modules.append(
                    {
                        "group_id": module_match.group(1),
                        "artifact_id": module_match.group(2),
                        "version": module_match.group(3),
                        "pom_path": module_match.group(4),
                        "error_count": int(module_match.group(5)),
                    }
                )

            summary_row = reactor_rows.get(line_number)
            if summary_row:
                module_label = summary_row.module
                status = summary_row.status
                analysis["reactor_summary"].append(
                    {"module": module_label, "status": status, "raw": summary_row.raw}
                )
                last_summary_module = module_label
                if status == "SKIPPED":
                    analysis["skipped_modules"].append(module_label)
                elif status == "FAILURE" and not analysis.get("error_type"):
                    analysis["error_type"] = "MODULE_FAILURE"

            summary_text = re.sub(r"^\[(?:ERROR|INFO|WARNING)\]\s*", "", line).strip()
            if summary_text in {"Tests in error:", "Tests in failure:", "Failed tests:"} or (
                expecting_final_test_summary and summary_text in {"Failures:", "Errors:"}
            ):
                collecting_failed_tests = True
                continue

            if collecting_failed_tests:
                # Surefire 3 reports retry details below the case name. Those
                # lines can include PASS and must not become failing names.
                if re.match(r"Run \d+:", summary_text):
                    continue
                if (
                    not summary_text
                    or test_summary_re.match(summary_text)
                    or summary_text.startswith(("---", "BUILD ", "Results:"))
                    or line.startswith(("[INFO]", "[WARNING]"))
                ):
                    collecting_failed_tests = False
                else:
                    failed_tests.append(summary_text)

            report_match = re.search(r"refer to (.+?surefire-reports)", line)
            if report_match:
                analysis["surefire_reports"].append(report_match.group(1))

            if "banned from the build" in line.lower():
                if last_summary_module:
                    analysis["skipped_modules"].append(last_summary_module)
                if not analysis.get("error_type"):
                    analysis["error_type"] = "MODULE_BANNED"

        flush_test_execution()
        if analysis["tests_run"]:
            analysis["test_failure_count"] = int(analysis["tests_run"].get("failures") or 0)
            analysis["test_error_count"] = int(analysis["tests_run"].get("errors") or 0)

        if failed_modules:
            analysis["failed_modules"] = failed_modules
            if not analysis["error_type"]:
                analysis["error_type"] = "MODULE_FAILURE"

        if failed_tests:
            # remove duplicates while preserving order
            seen = set()
            unique_tests = []
            for test in failed_tests:
                if test not in seen:
                    seen.add(test)
                    unique_tests.append(test)
            analysis["failed_tests"] = unique_tests
            if not analysis["error_type"]:
                analysis["error_type"] = "TEST_FAILURE"

        if analysis["test_failure_count"] or analysis["test_error_count"]:
            if not analysis["error_type"]:
                analysis["error_type"] = "TEST_FAILURE"

        if analysis["skipped_modules"]:
            # ensure uniqueness while preserving order
            seen_skip = set()
            deduped = []
            for module in analysis["skipped_modules"]:
                if module and module not in seen_skip:
                    seen_skip.add(module)
                    deduped.append(module)
            analysis["skipped_modules"] = deduped

        return analysis

    def _format_success_output(self, analysis: Dict[str, Any]) -> str:
        """Format successful build output."""
        output = "✅ Maven build completed successfully!\n\n"

        if analysis["phases_executed"]:
            output += f"Phases executed: {', '.join(set(analysis['phases_executed']))}\n"

        if analysis["tests_run"]:
            tests = analysis["tests_run"]
            output += f"Tests: {tests['total']} run, {tests['failures']} failures, {tests['errors']} errors, {tests['skipped']} skipped\n"

        if analysis["artifacts_created"]:
            output += f"Artifacts created:\n"
            for artifact in analysis["artifacts_created"]:
                output += f"  • {artifact}\n"

        if analysis["build_time"]:
            output += f"Build time: {analysis['build_time']}\n"

        if analysis["warnings"]:
            output += (
                f"\n⚠️ Warnings ({len(analysis['warnings'])}): Use raw_output=true to see details\n"
            )

        return output

    def _format_success_output_enhanced(
        self, analysis: Dict[str, Any], ref_id: Optional[str] = None
    ) -> str:
        """Format with essential validation data always visible."""
        output = "✅ Maven command completed\n\n"

        # Add multi-module warning if applicable
        if hasattr(self, "_multi_module_warning"):
            output = f"⚠️ {self._multi_module_warning}\n\n" + output
            # Clear the warning after use
            delattr(self, "_multi_module_warning")

        # Console plugin labels are incomplete and are not lifecycle evidence.
        # In particular, current XML may exist without a recognized log banner.
        if analysis.get("tests_run"):
            tests = analysis["tests_run"]
            label = (
                "Invocation XML test records"
                if analysis.get("test_stats_basis") == "invocation_report_xml"
                else "Console test summary"
            )
            output += (
                f"📊 {label}: {tests['total']} reported, "
                f"{tests['failures']} failures, {tests['errors']} errors, "
                f"{tests['skipped']} skipped"
            )
        else:
            output += "Test counts: unavailable in this result."
        if truncated_log_note(analysis):
            output += f"\n{truncated_log_note(analysis)}"

        # Show artifacts if created
        if analysis["artifacts_created"]:
            output += f"\n📦 Artifacts: {len(analysis['artifacts_created'])} created"

        # Reference to full output
        if ref_id:
            output += f"\n\n📄 Full output reference: {ref_id}"
            output += (
                f"\n💡 Use: search(target='{ref_id}') for the complete log, or "
                f"search(target='{ref_id}', pattern='ERROR') to grep it"
            )

        # Warnings summary
        if analysis["warnings"]:
            output += f"\n⚠️ {len(analysis['warnings'])} warnings (see full output for details)"

        return output

    def _maven_test_stats(self, analysis: Dict[str, Any]) -> Optional[TestStats]:
        tests = analysis.get("tests_run") or {}
        executed = int(tests.get("total") or 0)
        if executed <= 0:
            return None

        failed = int(tests.get("failures") or 0)
        errors = int(tests.get("errors") or 0)
        skipped = int(tests.get("skipped") or 0)
        passed = max(executed - failed - errors - skipped, 0)
        return TestStats(
            executed=executed,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
        )

    def _maven_evidence_fields(
        self, analysis: Dict[str, Any], output_ref_id: Optional[str] = None
    ) -> Dict[str, Any]:
        fields: Dict[str, Any] = {}
        test_stats = self._maven_test_stats(analysis)
        if test_stats:
            fields["test_stats"] = test_stats

        has_test_failures = bool(test_stats and test_stats.failed + test_stats.errors > 0)
        build_claimed_success = bool(
            analysis.get("has_build_success_marker") or analysis.get("exit_code") == 0
        )
        if has_test_failures and build_claimed_success:
            fields["evidence_assessment"] = EvidenceAssessment.PARTIAL
            fields["conflicts"] = ["maven_success_vs_test_failures"]

        if output_ref_id:
            fields["evidence_refs"] = [output_ref_id]
            fields["output_ref_storage"] = self.output_storage

        return fields

    def _handle_maven_error(
        self,
        output: str,
        exit_code: int,
        command: str,
        analysis: Dict[str, Any],
        maven_runtime: Dict[str, Any] | None = None,
        runner_dispatched: bool = False,
        final_runner_dispatched: bool = False,
        output_ref_id: Optional[str] = None,
        working_directory: Optional[str] = None,
        poll_ref: Optional[str] = None,
    ) -> ToolResult:
        """Return observed Maven failure facts and retry admissibility constraints.

        A later model turn owns the ordinary ``ActionIntent``. Facts may show
        a current, verified tool affordance; they do not execute that call.
        """

        error_suggestions = []
        documentation_links = []
        error_code = "MAVEN_BUILD_ERROR"
        error_facts: Dict[str, Any] = {}

        # Summarize observed error types.  These strings deliberately avoid
        # executable call syntax: they are evidence for the next model turn,
        # not a harness-authored repair proposal.
        if analysis.get("java_version_error"):
            java_error = analysis["java_version_error"]
            error_code = "JAVA_VERSION_MISMATCH"
            current = java_error.get("current")
            required = java_error.get("required")
            if current:
                error_suggestions.append(f"Observed active Java version: {current}")
            if required:
                error_suggestions.extend(
                    [
                        f"Project-declared Java requirement: {required}",
                        f"Retry constraint: active Java must satisfy major {required} before Maven runs again",
                    ]
                )
            else:
                error_suggestions.append(
                    "The required Java major is not proven by this output; do not guess one"
                )

            if java_error.get("error_type") == "maven_enforcer":
                error_suggestions.append("The Maven Enforcer plugin reported this constraint")
                documentation_links.append(
                    "https://maven.apache.org/enforcer/maven-enforcer-plugin/"
                )

        if analysis.get("validation_error"):
            error_code = "BUILD_VALIDATION_ERROR"
            error_suggestions.extend(
                [
                    "Maven output claimed success, but the expected artifacts are absent",
                    "The stored full output is the evidence source for any hidden failure",
                    f"Expected artifacts: {', '.join(analysis.get('missing_artifacts', []))}",
                    "A retry is admissible only after the model identifies a materially different action or runtime condition",
                ]
            )
            documentation_links.append(
                "https://maven.apache.org/guides/getting-started/compile.html"
            )

        if analysis.get("compilation_errors"):
            error_code = "COMPILATION_ERROR"
            error_suggestions.extend(
                [
                    f"Maven reported {len(analysis['compilation_errors'])} compilation error line(s)",
                    "The compilation diagnostics in the stored full output are the source of truth",
                    "Any next action must address the reported source, dependency, or runtime cause before retrying Maven",
                ]
            )
            documentation_links.append(
                "https://maven.apache.org/guides/getting-started/compile.html"
            )

        if analysis.get("dependency_issues"):
            error_code = "DEPENDENCY_ERROR"
            error_suggestions.extend(
                [
                    f"Maven reported {len(analysis['dependency_issues'])} dependency-resolution issue(s)",
                    "The POM declarations, repository configuration, and stored transfer errors constrain the next action",
                    "A retry without changed dependency or repository evidence is not materially different",
                ]
            )
            documentation_links.append(
                "https://maven.apache.org/guides/introduction/introduction-to-dependency-mechanism.html"
            )

        if analysis.get("failed_modules"):
            for module_info in analysis["failed_modules"][:3]:
                module_hint = module_info.get("pom_path") or module_info.get("artifact_id")
                if module_hint:
                    error_suggestions.append(
                        f"Module failed: {module_hint} — read its build output above for the root cause"
                    )

        if analysis.get("failed_tests"):
            for failed_test in analysis["failed_tests"][:5]:
                error_suggestions.append(f"Failing test: {failed_test}")

        if analysis.get("surefire_reports"):
            for report_path in analysis["surefire_reports"][:3]:
                error_suggestions.append(
                    f"Review Surefire report output at {report_path} for full failure context."
                )

        if (analysis.get("test_failure_count") or 0) > 0 or (
            analysis.get("test_error_count") or 0
        ) > 0:
            error_code = "TEST_FAILURE"
            error_suggestions.extend(
                [
                    (
                        f"Maven reported {analysis.get('test_failure_count', 0)} test failure(s) "
                        f"and {analysis.get('test_error_count', 0)} test error(s)"
                    ),
                    "The Surefire/Failsafe reports and stored full output carry the failure evidence",
                    "Skipping or excluding the failing tests would not satisfy the test obligation",
                ]
            )
            documentation_links.append("https://maven.apache.org/guides/getting-started/test.html")

        if analysis.get("test_runtime_error"):
            error_code = "MAVEN_EXECUTION_ERROR"
            error_suggestions.extend(
                [
                    "Test JVM did not complete normally; the stored fork diagnostic describes the observed failure",
                    "Existing test summary counts cover reported tests and do not prove completion of the required test scope",
                    "A fork exit alone does not establish an out-of-memory cause",
                ]
            )

        if "mvn: command not found" in output:
            error_code = "MAVEN_NOT_FOUND"
            error_suggestions.extend(
                [
                    "No Maven executable was available to this invocation",
                    "A later Maven action requires a runtime selection that proves an executable and version",
                    "The model owns the ordinary action used to establish that runtime fact",
                ]
            )
            documentation_links.append("https://maven.apache.org/install.html")

        if (
            "No pom.xml found" in output
            or "The goal you specified requires a project to execute" in output
        ):
            error_code = "NO_POM_XML"
            error_suggestions.extend(
                [
                    f"No pom.xml was observed at the selected working directory: {working_directory or 'unknown'}",
                    "The next Maven action must target the intended reactor directory containing its pom.xml",
                    "Repository layout evidence, not a harness-selected path, determines that directory",
                ]
            )
            documentation_links.append(
                "https://maven.apache.org/guides/getting-started/maven-in-five-minutes.html"
            )

        # Check for POM parsing errors
        if "Non-parseable POM" in output:
            error_code = "POM_PARSE_ERROR"
            pom_error = analysis.get("pom_parse_error") or {}
            pom_location = pom_error.get("file") or "the reported POM"
            if pom_error.get("line"):
                pom_location = f"{pom_location}:{pom_error['line']}"
            error_suggestions.extend(
                [
                    f"Maven reported malformed XML at {pom_location}",
                    "The stored parser diagnostic supplies the offending tag, line, and column when available",
                    "Any model-owned edit must preserve the intended project POM and be validated before Maven retries",
                ]
            )
            documentation_links.append("https://maven.apache.org/pom.html#Quick_Overview")

        # Check for Java version issues (including Maven Enforcer plugin)
        runtime_contract_persisted = None
        # A caller's requirement may already be satisfied. Only a failed
        # runtime observation can invalidate the selected Maven executable.
        if (analysis.get("maven_version_requirement") or {}).get("source") == "build_error":
            requirement = analysis["maven_version_requirement"]
            raw_requirement = requirement.get("raw", "the required range")
            runtime_executable = (maven_runtime or {}).get("executable", "the current mvn")
            runtime_version = (maven_runtime or {}).get("version", "unknown")
            runtime_contract_persisted = self._persist_maven_requirement_failure(
                requirement=requirement,
                maven_runtime=maven_runtime,
                output=output,
                working_directory=working_directory,
            )
            error_code = MAVEN_VERSION_CONTRACT_ERROR
            error_facts.update(
                self._maven_runtime_repair_facts(
                    ToolVersionRequirement.from_raw(raw_requirement, source="build_error"),
                    maven_runtime,
                )
            )
            error_facts["runner_dispatched"] = runner_dispatched
            error_suggestions.extend(
                [
                    (
                        f"Project-declared Maven requirement: {raw_requirement}; "
                        f"observed executable {runtime_executable} reports {runtime_version}"
                    ),
                    (
                        f"Retry constraint: the selected Maven executable must satisfy {raw_requirement}"
                    ),
                    (
                        "A subsequent model-owned action must establish the executable/version fact; "
                        "Maven may retry only after that runtime selection changes"
                    ),
                ]
            )
            documentation_links.append("https://maven.apache.org/download.cgi")

        if _java_version_failure(output):
            error_code = "JAVA_VERSION_ERROR"

            # Only report a version the project/runtime output actually proves.
            # The previous fallback guessed Java 17/21 from the current runtime,
            # which turned a failed observation into a harness-authored policy.
            java_version = None

            enforcer_match = re.search(r"allowed range \[(\d+),", output)
            if enforcer_match:
                java_version = enforcer_match.group(1)

            version_match = re.search(r"version (\d+\.\d+)", output)
            if not java_version and version_match:
                class_version = float(version_match.group(1))
                version_map = {
                    52.0: "8",
                    53.0: "9",
                    54.0: "10",
                    55.0: "11",
                    56.0: "12",
                    57.0: "13",
                    58.0: "14",
                    59.0: "15",
                    60.0: "16",
                    61.0: "17",
                    62.0: "18",
                    63.0: "19",
                    64.0: "20",
                    65.0: "21",
                }
                java_version = version_map.get(class_version, str(int(class_version - 44)))

            if java_version:
                error_suggestions.append(
                    f"The Maven/class-file diagnostic proves a Java {java_version}+ runtime constraint"
                )
                error_suggestions.append(
                    f"Retry constraint: active Java and javac must report a runtime satisfying major {java_version}"
                )
            else:
                error_suggestions.append(
                    "The output proves a Java mismatch but does not prove the required major; do not guess one"
                )
                error_suggestions.append(
                    "A subsequent model-owned action must establish the required and active Java runtime facts before Maven retries"
                )

        # Check for missing compiler
        if _no_java_compiler(output):
            error_code = "NO_JAVA_COMPILER"
            error_suggestions.extend(
                [
                    "Maven reported that no Java compiler is available to the active runtime",
                    "A later compile action requires a JDK whose javac executable is proven active",
                    "The model owns the ordinary runtime action; Maven may retry only after the compiler fact changes",
                ]
            )

        # Check for memory issues
        if _out_of_memory(output):
            error_code = "OUT_OF_MEMORY"
            error_suggestions.extend(
                [
                    "The Maven JVM exhausted its memory envelope",
                    "A retry is materially different only if the model changes the runtime memory envelope or justified build scope",
                    "The next result must still account for every required module and test obligation",
                ]
            )

        # Check for network/proxy issues
        if _network_failure(output):
            error_code = "NETWORK_ERROR"
            error_suggestions.extend(
                [
                    "Maven reported repository transport failure",
                    "Connectivity, proxy configuration, or a proven local cache must change before the same resolution attempt is admissible",
                    "The stored transfer error identifies the repository endpoint and artifact involved",
                ]
            )

        undecided = bool(analysis.get("ignored_test_failures_undecided"))
        if undecided:
            # Maven was told to ignore test failures and ended 0; whether any
            # test failed is the one thing the tool could not read.
            error_code = TEST_OUTCOME_UNDECIDED
            error_suggestions.extend(
                [
                    "Maven ended this build itself; nothing says the build failed",
                    "A test failure may be printed in the unread middle of the job log; "
                    "the test report XML of this call would decide it",
                    "Counting every test needs the reports or a whole log; the partial "
                    "console totals are not the build's",
                ]
            )

        # Default suggestions if no specific error type identified
        if not error_suggestions:
            error_suggestions = [
                "The stored full Maven output is the source of truth for the failure",
                "The project POM, dependency declarations, and runtime facts constrain the next action",
                "A retry requires a model-owned ActionIntent justified by new evidence or a material state change",
            ]

        error_message = f"Maven build failed with exit code {exit_code}"
        if undecided:
            error_message = (
                f"Maven exited with code {exit_code} with test failures ignored "
                "(maven.test.failure.ignore, set for fail_at_end), so its exit code "
                "does not say whether tests passed; the tool could not decide whether "
                "any test failed, because no test report XML of this call was counted "
                "and the job log was read only in part. This call is not a success."
            )

        if analysis.get("compilation_errors"):
            error_message += f"\nCompilation errors found: {len(analysis['compilation_errors'])}"

        if analysis.get("test_runtime_error"):
            error_message += "\nTest JVM did not complete normally"

        if (analysis.get("test_failure_count") or 0) > 0 or (
            analysis.get("test_error_count") or 0
        ) > 0:
            error_message += (
                f"\nTest failures: {analysis.get('test_failure_count', 0)}, "
                f"Test errors: {analysis.get('test_error_count', 0)}"
            )
        if truncated_log_note(analysis):
            error_message += f"\n{truncated_log_note(analysis)}"

        # Extract key error lines for immediate visibility
        error_output = self._extract_key_error_lines(output)

        metadata = {
            "command": command,
            "runner_dispatched": runner_dispatched,
            "final_runner_dispatched": final_runner_dispatched,
            "exit_code": exit_code,
            "analysis": analysis,
            "key_errors_extracted": True,
            "error_type": error_code,
        }
        if maven_runtime:
            metadata["maven_runtime"] = maven_runtime
        if output_ref_id:
            metadata["output_ref_id"] = output_ref_id
        if analysis.get("maven_version_requirement"):
            metadata["maven_version_requirement"] = analysis["maven_version_requirement"]
            metadata["compatible_maven_candidate"] = None
            metadata["runtime_contract_persisted"] = bool(runtime_contract_persisted)
        if error_code == MAVEN_VERSION_CONTRACT_ERROR:
            # Whether the version contract is what ENDED the build, which is
            # what the JDK hold asks; the code alone also covers a non-fatal
            # Maven line followed by a failure on the JDK.
            metadata[MAVEN_VERSION_REFUSED_KEY] = maven_version_contract_ended_build(output)

        evidence_fields = self._maven_evidence_fields(analysis, output_ref_id)
        return ToolResult.completed_failure(
            output=error_output,  # Show key error lines immediately
            error=error_message,
            error_code=error_code,
            suggestions=error_suggestions,
            documentation_links=documentation_links,
            raw_output=output,
            metadata=metadata,
            facts=error_facts,
            poll_ref=poll_ref,
            refs=[poll_ref] if poll_ref else [],
            **evidence_fields,
        )

    def _persist_maven_requirement_failure(
        self,
        *,
        requirement: Dict[str, Any],
        maven_runtime: Optional[Dict[str, Any]],
        output: str,
        working_directory: Optional[str],
    ) -> bool:
        """Persist the Enforcer fact so later env/build calls need no model relay.

        Two guards decide whether a runtime may be blocked at all. Live
        p7-camel-quarkus: Maven 3.9.15 was blocked for failing `[3.9.0,)` — a
        range it plainly satisfies — because the only thing checked was that
        SOME requirement value existed. The real failure was Java 11 against a
        project needing 17+, so every retry installed a newer Maven and blocked
        that one too until the overlay held no usable candidate at all
        (`active: None`, 64 refusals, the test phase unreachable).

        1. ATTRIBUTION. Only the build's own statement may condemn a runtime.
           `extract_version_requirement_from_output` stamps `build_error` and
           already demands Maven's identity and its range on one diagnostic
           line; a requirement that arrived as a tool PARAMETER
           (`tool_parameter`) is the caller's constraint and says nothing about
           what the build rejected.
        2. SATISFACTION. A version that satisfies the requirement is never
           blocked. An undecidable comparison (no detected version, unparseable
           range) is not evidence either, so it does not block.
        """
        raw_requirement = str(requirement.get("raw") or "").strip()
        if not raw_requirement:
            return False

        source = str(requirement.get("source") or "").strip()
        if source != "build_error":
            logger.info(
                f"[toolchain] refusing to block the Maven runtime for {raw_requirement!r}: "
                f"the requirement came from {source or 'an unstated source'}, not from a "
                "Maven-version failure the build stated"
            )
            return False

        executable = (maven_runtime or {}).get("executable")
        if executable and not str(executable).startswith("/"):
            probe = self.orchestrator.execute_command(f"command -v {shlex.quote(str(executable))}")
            resolved_path = (probe.get("output") or "").strip()
            executable = resolved_path if probe.get("exit_code") == 0 and resolved_path else None

        version_match = re.search(
            r"Detected Maven Version:\s*([0-9]+(?:\.[0-9]+){0,3})\b",
            output or "",
        )
        version = version_match.group(1) if version_match else (maven_runtime or {}).get("version")

        if self._version_satisfies_requirement(version, raw_requirement, requirement.get("kind")):
            logger.info(
                f"[toolchain] refusing to block Maven {version} for {raw_requirement!r}: "
                "this runtime satisfies the requirement, so the failure lies elsewhere"
            )
            return False

        try:
            EnvOverlayStore(self.orchestrator).record_requirement_failure(
                "maven",
                requirement=raw_requirement,
                executable=str(executable) if executable else None,
                version=str(version) if version else None,
                reason="Maven Enforcer rejected this runtime",
                source="build_error",
                working_directory=working_directory,
            )
            return True
        except Exception as exc:
            logger.warning(f"Failed to persist Maven runtime requirement: {exc}")
            return False

    def _version_satisfies_requirement(
        self,
        version: Optional[str],
        raw_requirement: str,
        kind: Optional[str] = None,
    ) -> bool:
        """Whether `version` meets `raw_requirement` — False when undecidable.

        The comparison is the toolchain manager's own, never a second
        implementation: two comparators eventually disagree, and the one that
        decides whether a runtime is usable must be the one that decides
        whether it may be condemned.
        """
        if not version or not raw_requirement:
            return False
        try:
            requirement = ToolVersionRequirement(
                raw=raw_requirement,
                source="build_error",
                kind=str(kind or "range"),
            )
            return bool(self.toolchain_manager.matches_requirement(str(version), requirement))
        except Exception as exc:  # an undecidable comparison is not evidence
            logger.debug(f"could not compare Maven {version} against {raw_requirement!r}: {exc}")
            return False

    def _record_test_summary(
        self, working_directory: str, analysis: Dict[str, Any], exit_code: int, command: str
    ) -> None:
        """Write a concise build/test summary for downstream reporting.

        Records the Maven Reactor Summary (per-module SUCCESS/FAILURE/SKIPPED) for
        BOTH build and test commands so the report's module metrics can be
        reactor-authoritative (which modules Maven actually built). The ``event``
        field classifies the entry: a non-test build entry is tagged
        ``build_summary`` so _load_test_history collects its reactor_summary but
        does NOT mistake its (empty) test counts for the test aggregate.
        """
        if not self.orchestrator:
            return

        is_test = any(g in (command or "").lower() for g in ("test", "verify"))
        tests = analysis.get("tests_run") or {}
        failed_modules = []
        for module_info in analysis.get("failed_modules", []):
            artifact_id = module_info.get("artifact_id")
            if artifact_id:
                failed_modules.append(artifact_id)
            else:
                pom_path = module_info.get("pom_path")
                if pom_path:
                    failed_modules.append(Path(pom_path).parent.name)

        entry = {
            "event": "test_session_end" if is_test else "build_summary",
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "working_directory": working_directory,
            "command": command,
            "exit_code": exit_code,
            "tests_total": tests.get("total"),
            "tests_failures": tests.get("failures"),
            "tests_errors": tests.get("errors"),
            "tests_skipped": tests.get("skipped"),
            "failed_tests": analysis.get("failed_tests", []),
            "failed_modules": failed_modules,
            "skipped_modules": analysis.get("skipped_modules", []),
            "reactor_summary": analysis.get("reactor_summary", []),
            "reactor_summary_blocks": analysis.get("reactor_summary_blocks", []),
            "reactor_ambiguous_labels": analysis.get("reactor_ambiguous_labels", []),
            "reactor_scope_issues": analysis.get("reactor_scope_issues", []),
        }

        metrics_dir = "/workspace/.setup_agent/metrics"
        summary_path = f"{metrics_dir}/test_summary.jsonl"

        try:
            self.orchestrator.execute_command(f"mkdir -p {metrics_dir}")
            payload = json.dumps(entry, sort_keys=True)
            append_cmd = f"cat >> {summary_path} <<'EOF'\n{payload}\nEOF"
            self.orchestrator.execute_command(append_cmd)
            logger.debug(f"Recorded test summary entry to {summary_path}")
        except Exception as exc:  # pragma: no cover - best effort logging
            logger.warning(f"Failed to record test summary: {exc}")

    def _extract_key_error_lines(self, output: str) -> str:
        """Extract key error lines from Maven output for immediate visibility."""
        if not output:
            return "No output available"

        lines = output.split("\n")
        key_lines = []

        # Look for critical error patterns (expanded list)
        error_patterns = [
            r"\[ERROR\].*compilation.*failed",
            r"\[ERROR\].*Failed to execute goal",
            r"\[ERROR\].*Cannot resolve dependencies",
            r"\[ERROR\].*No compiler is provided",
            r"\[ERROR\].*Java compiler.*error",
            r"\[ERROR\].*Tests in error",
            r"\[ERROR\].*BUILD FAILURE",
            r"\[ERROR\].*could not find or load main class",
            r"\[ERROR\].*package .* does not exist",
            r"\[ERROR\].*cannot find symbol",
            r"\[ERROR\].*class .* is public, should be declared in a file named",
            r"\[ERROR\].*dependency resolution failed",
            r"\[ERROR\].*artifact .* not found",
            r"mvn: command not found",
            r"No pom\.xml found",
            r"COMPILATION ERROR",
            r"Test.*FAILED",
            r".*\.java:\d+: error:",  # Java compilation errors with line numbers
            r"Exception in thread",
            r"Caused by:",
            r"BUILD FAILURE",
            r"BUILD ERROR",
        ]

        # Extract lines matching error patterns with some context
        for i, line in enumerate(lines):
            for pattern in error_patterns:
                if re.search(pattern, line, re.IGNORECASE):
                    key_lines.append(line.strip())
                    # Add next 2 lines for context if they contain useful information
                    for j in range(1, 3):
                        if i + j < len(lines) and lines[i + j].strip():
                            next_line = lines[i + j].strip()
                            # Only add if it looks like error context (starts with space, contains specific keywords, etc.)
                            if (
                                next_line.startswith(" ")
                                or any(
                                    word in next_line.lower()
                                    for word in [
                                        "at ",
                                        "symbol:",
                                        "location:",
                                        "required:",
                                        "found:",
                                    ]
                                )
                                or re.search(r"^\s*\^", next_line)
                            ):  # Compilation error pointer
                                key_lines.append(next_line)
                    break

        # If no specific patterns found, get lines containing ERROR, FAIL, EXCEPTION with context
        if not key_lines:
            for i, line in enumerate(lines):
                if any(word in line.upper() for word in ["ERROR", "FAIL", "EXCEPTION"]):
                    # Add previous line for context if available
                    if i > 0 and lines[i - 1].strip():
                        key_lines.append(lines[i - 1].strip())
                    key_lines.append(line.strip())
                    # Add next line for context if available
                    if i + 1 < len(lines) and lines[i + 1].strip():
                        key_lines.append(lines[i + 1].strip())
                    if len(key_lines) >= 15:  # Limit to avoid too much output
                        break

        # Enhanced fallback: get last meaningful lines if still nothing
        if not key_lines:
            # Look for the last non-empty, non-trivial lines
            meaningful_lines = []
            for line in reversed(lines):
                stripped = line.strip()
                if (
                    stripped
                    and not stripped.startswith("[INFO]")
                    and not stripped.startswith("--------")
                    and len(stripped) > 5
                ):  # Skip very short lines
                    meaningful_lines.insert(0, stripped)
                    if len(meaningful_lines) >= 15:
                        break
            key_lines = meaningful_lines

        result = "🚨 Maven Build Error Details:\n\n"
        if key_lines:
            # Remove duplicates while preserving order
            seen = set()
            unique_lines = []
            for line in key_lines:
                if line not in seen:
                    seen.add(line)
                    unique_lines.append(line)

            result += "\n".join(unique_lines[:20])  # Increased limit for better context
            if len(unique_lines) > 20:
                result += f"\n... and {len(unique_lines) - 20} more lines (use raw_output=true for full details)"
        else:
            result += "No error information could be extracted. Use raw_output=true for full Maven output."

        return result

    def _validate_build_artifacts_in_container(
        self, working_directory: str, command: str
    ) -> Dict[str, Any]:
        """
        Validate build artifacts exist in container using find commands.
        This replaces BuildAnalyzer.validate_build_artifacts to avoid host Path.exists() issues.

        Args:
            working_directory: Maven working directory
            command: Maven command executed

        Returns:
            Dictionary with validation results
        """
        validation = {
            "artifacts_exist": False,
            "missing_artifacts": [],
            "found_artifacts": [],
            "validation_performed": True,
        }

        if not self.orchestrator:
            validation["validation_performed"] = False
            return validation

        try:
            # Check for .class files in target/classes (primary indicator for compile)
            class_check_cmd = (
                f"find {working_directory} -path '*/target/classes/*.class' -type f -print -quit"
            )
            class_result = self.orchestrator.execute_command(class_check_cmd)

            if class_result.get("exit_code") == 0 and class_result.get("output", "").strip():
                validation["found_artifacts"].append("target/classes/*.class")
                validation["artifacts_exist"] = True
                logger.debug(f"✅ Found .class files in {working_directory}/target/classes")
            else:
                validation["missing_artifacts"].append("target/classes/*.class")
                logger.debug(f"❌ No .class files found in {working_directory}/target/classes")

            # Check for JAR files in target/ (for package/install commands)
            if any(goal in command for goal in ["package", "install"]):
                jar_check_cmd = (
                    f"find {working_directory} -path '*/target/*.jar' -type f -print -quit"
                )
                jar_result = self.orchestrator.execute_command(jar_check_cmd)

                if jar_result.get("exit_code") == 0 and jar_result.get("output", "").strip():
                    validation["found_artifacts"].append("target/*.jar")
                    validation["artifacts_exist"] = True
                    logger.debug(f"✅ Found .jar files in {working_directory}/target")
                else:
                    validation["missing_artifacts"].append("target/*.jar")
                    logger.debug(f"❌ No .jar files found in {working_directory}/target")

            # For multi-module projects, check if any module has artifacts
            if not validation["artifacts_exist"]:
                # Check for any target/classes directories in subdirectories
                multi_check_cmd = (
                    f"find {working_directory} -path '*/target/classes' -type d -print -quit"
                )
                multi_result = self.orchestrator.execute_command(multi_check_cmd)

                if multi_result.get("exit_code") == 0 and multi_result.get("output", "").strip():
                    # Found target/classes dirs, now check for actual .class files
                    multi_class_cmd = f"find {working_directory} -path '*/target/classes/*.class' -type f -print -quit"
                    multi_class_result = self.orchestrator.execute_command(multi_class_cmd)

                    if (
                        multi_class_result.get("exit_code") == 0
                        and multi_class_result.get("output", "").strip()
                    ):
                        validation["found_artifacts"].append("multi-module target/classes/*.class")
                        validation["artifacts_exist"] = True
                        logger.debug(f"✅ Found .class files in multi-module project")

            logger.debug(
                f"Container artifact validation: {validation['artifacts_exist']} "
                f"(found: {len(validation['found_artifacts'])}, missing: {len(validation['missing_artifacts'])})"
            )

        except Exception as e:
            logger.error(f"Container artifact validation failed: {e}")
            validation["validation_performed"] = False
            validation["error"] = str(e)

        return validation

    def get_usage_example(self) -> str:
        """Get usage examples for Maven tool."""
        return """
Maven Tool Usage Examples:

🎯 MOST COMMON USAGE:
• maven(command="compile", working_directory="/workspace/myproject")
• maven(command="test", working_directory="/workspace/myproject")
• maven(command="clean install", working_directory="/workspace/myproject")

⚠️ MULTI-MODULE PROJECTS (like Struts, Tika):
• maven(command="test", working_directory="/workspace/struts", fail_at_end=True)
  # Without fail_at_end=True, Maven stops at first module with test failures!
  # With it, all 2,711 tests run instead of just 326

🔧 COMMON SCENARIOS:
• Debug failures: maven(command="test", raw_output=True)
• Clean build: maven(command="clean compile")
• With profiles: maven(command="package", profiles="production")

💡 PARAMETER TIPS:
• working_directory: ALWAYS set to folder containing pom.xml
• fail_at_end: ALWAYS use True for multi-module project tests
• command vs goals: Use 'command' for main phases, 'goals' only for extras
• raw_output: Use True when debugging build failures
"""

    def _get_parameters_schema(self) -> Dict[str, Any]:
        """Get the parameters schema for this tool."""
        return {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Maven phase to execute: 'compile', 'test', 'package', 'install', 'clean', or compound like 'clean test'",
                },
                "working_directory": {
                    "type": "string",
                    "description": "Path to directory containing pom.xml (e.g., '/workspace/struts'). Will auto-search if not specified.",
                    "default": "/workspace",
                },
                "fail_at_end": {
                    "type": "boolean",
                    "description": "IMPORTANT for multi-module projects: Set to True to test ALL modules even if some fail. Without this, Maven stops at first failure.",
                    "default": False,
                },
                "properties": {
                    "type": "string",
                    "description": "Maven properties as 'key=value,key2=value2'.",
                    "default": None,
                },
                "raw_output": {
                    "type": "boolean",
                    "description": "Return complete Maven output for debugging failed builds",
                    "default": False,
                },
                "goals": {
                    "type": "string",
                    "description": "Additional goals to append (rarely needed, use 'command' for main goals)",
                    "default": None,
                },
                "profiles": {
                    "type": "string",
                    "description": "Activate Maven profiles from pom.xml (e.g., 'production' or 'dev,test')",
                    "default": None,
                },
                "timeout": {
                    "type": "integer",
                    "description": "Maximum seconds to wait (increase for slow builds)",
                    "default": 300,
                },
                "pom_file": {
                    "type": "string",
                    "description": "Path to specific pom.xml if not in working_directory (rarely needed)",
                    "default": None,
                },
                "ignore_test_failures": {
                    "type": "boolean",
                    "description": "Continue build despite test failures (alternative to fail_at_end)",
                    "default": False,
                },
                "use_wrapper": {
                    "type": "boolean",
                    "description": (
                        "Leave unset to run the project's own ./mvnw when the checkout "
                        "ships an executable one; false forces the registered Maven"
                    ),
                    "default": None,
                },
                "extra_args": {
                    "type": ["string", "array"],
                    "description": "Additional CLI arguments appended verbatim after the command",
                    "items": {"type": "string"},
                    "default": None,
                },
                "maven_version_requirement": {
                    "type": "string",
                    "description": (
                        "Optional Maven version constraint, such as '3.9.6', '[3.9,4.0)', "
                        "'>=3.9', '>=3.9,<4.0', or '<=3.8.8'. Use only when project "
                        "files, build errors, or user instructions specify a Maven version."
                    ),
                    "default": None,
                },
            },
            "required": ["command"],
        }
