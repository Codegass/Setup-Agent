"""Project setup tool for handling repository cloning and dependency installation."""

import os
import re
import shlex
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from loguru import logger

from sag.runtime import EnvOverlayStore
from sag.runtime.project_user import (
    configured_project_user,
    harness_git_prefix,
    project_user_kwargs,
)

from ..base import BaseTool, ToolError, ToolResult
from .build_preflight import JdkPreflight, PythonPreflight, read_live_build_requirements
from .maven_versions import MAVEN_PROVISION_VERSION
from .project_analyzer import _normalize_java_version
from .python_env import detect_installer, ensure_venv_pip, venv_repair_note

# MAVEN_PROVISION_VERSION, imported above, is the standalone Maven this file
# installs when a project enforces a minimum greater than the base image's
# Maven (typically 3.8.7). It lives in `maven_versions` with the other
# distributions `project(action='provision', maven_version=...)` can install,
# so the two provisioning paths cannot drift to different tarballs.

# Build-file basenames that mark a JVM (Java) binding when they appear in a
# SUBDIRECTORY of a python-primary repo (e.g. TVM's jvm/pom.xml). Detecting one
# of these under the root drives ADDITIVE Java provisioning on top of the python
# toolchain — never a substitution of one for the other.
_JVM_BINDING_MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts")


def ref_names_commit(
    execute: Any, clone_path: str, requested_ref: str, commit: Optional[str], **kwargs: Any
) -> bool:
    """Whether ``requested_ref`` names ``commit`` in the checkout at ``clone_path``.

    A full commit id equal to ``commit`` names it with no git call. Any other
    ref, a 40-hex id that is not ``commit`` included (it can be an annotated
    tag object), is peeled to its commit locally with ``rev-parse --verify``;
    nothing is fetched. With no way to run git, only the direct match counts.
    """

    ref = str(requested_ref or "").strip()
    head = str(commit or "").strip().lower()
    if not ref or not head:
        return False
    if ref.lower() == head:
        return True
    if not callable(execute):
        return False
    ref_spec = shlex.quote(f"{ref}^{{commit}}")
    result = execute(
        f"git -C {shlex.quote(clone_path)} rev-parse --verify --quiet {ref_spec}", **kwargs
    ) or {}
    if result.get("exit_code") != 0:
        return False
    return str(result.get("output") or "").strip().lower() == head


def detect_jvm_binding_dir(project_type: Dict[str, Any], directory: str) -> Optional[str]:
    """Return the nested JVM-binding directory for a python-primary repo, else None.

    A python-primary repo (root pyproject.toml/requirements.txt) can ship a Java
    binding in a subdirectory (TVM: jvm/pom.xml). The maxdepth-2 ``build_files``
    scan captures both the root python marker AND that nested pom.xml. When the
    repo classifies as python but a build file for the JVM (pom.xml / build.gradle)
    lives strictly below the root, that subdirectory is a Java binding and its
    toolchain must be provisioned ADDITIVELY.

    Returns the absolute path of the binding subdirectory (the directory holding
    the nested build file), or None when there is no JVM binding to add. Only
    fires for python-primary repos, so Java-primary provisioning is untouched.
    """
    if (project_type or {}).get("type") != "python":
        return None

    root = directory.rstrip("/")
    root_prefix = root + "/"
    for path in (project_type or {}).get("build_files") or []:
        path = str(path).strip()
        if not path:
            continue
        base = path.rsplit("/", 1)[-1]
        if base not in _JVM_BINDING_MARKERS:
            continue
        # Root-level build files are the python repo's own; only a build file
        # strictly below the root is a binding subdirectory.
        if path.startswith(root_prefix):
            remainder = path[len(root_prefix) :]
            if "/" in remainder:  # e.g. "jvm/pom.xml" -> nested
                return f"{root}/{remainder.rsplit('/', 1)[0]}"
    return None


def repository_identity(url: Optional[str]) -> Optional[str]:
    """Host and path of a git URL, lower-cased, without `.git`; None if it is not one.

    `https://github.com/Apache/commons-cli.git/`, `https://github.com/apache/commons-cli`
    and `git@github.com:apache/commons-cli.git` are one repository, and so are
    `host:org/repo.git` and `git@host:org/repo` (the scp form, with or without a
    user). A local path or `file://` URL has no host and gives None.
    """

    text = str(url or "").strip()
    match = re.fullmatch(r"(?:[\w.-]+@)?([\w.-]+):(?!/)(.+)", text)
    if match:
        host, path = match.group(1), match.group(2)
    else:
        parsed = urlparse(text)
        if parsed.scheme.lower() not in {"http", "https", "ssh", "git"} or not parsed.hostname:
            return None
        host, path = parsed.hostname, parsed.path
    path = path.strip("/").removesuffix(".git").strip("/")
    if not path:
        return None
    return f"{host}/{path}".lower()


class ProjectSetupTool(BaseTool):
    """Tool for project setup tasks like cloning repositories and installing dependencies."""

    def __init__(
        self,
        orchestrator,
        *,
        web_access: bool = True,
        run_repository_url: Optional[str] = None,
    ):
        super().__init__(
            name="project_setup",
            description="Handle project setup tasks including repository cloning, dependency detection, "
            "and build environment preparation. Automatically detects project type, Java version requirements "
            "from Maven/Gradle configurations, and installs the correct Java version. Supports Maven Enforcer "
            "plugin detection and parent POM analysis for accurate Java version setup.",
        )
        self.orchestrator = orchestrator
        # With web access off for the run, clone fetches this run's
        # repository and nothing else: a model-named URL would make SAG's
        # clone a way to read the web.
        self.web_access = web_access
        self.run_repository_url = run_repository_url

    def _extract_key_info(self, output: str, tool_name: str) -> str:
        """Override to use project-setup-specific extraction."""
        if tool_name == "project_setup" or tool_name == self.name:
            return self._extract_project_setup_key_info(output)
        return output

    def _extract_project_setup_key_info(self, output: str) -> str:
        """Extract key information from project setup output."""
        if not output or len(output) <= self.max_output_length:
            return output

        lines = output.split("\n")

        # Check if this is git clone output
        if self._is_git_clone_output(lines):
            return self._extract_git_clone_info(lines, output)

        # Check if this is project analysis output
        elif self._is_project_analysis_output(lines):
            return self._extract_project_analysis_info(lines, output)

        # For other cases, use general truncation
        return output

    def _is_git_clone_output(self, lines: list) -> bool:
        """Check if output looks like git clone output."""
        git_patterns = [
            "cloning into",
            "remote: counting objects",
            "remote: compressing objects",
            "receiving objects",
            "resolving deltas",
            "checking out files",
        ]

        content_lower = "\n".join(lines).lower()
        return any(pattern in content_lower for pattern in git_patterns)

    def _is_project_analysis_output(self, lines: list) -> bool:
        """Check if output looks like project analysis output."""
        analysis_patterns = [
            "pom.xml",
            "build.gradle",
            "package.json",
            "requirements.txt",
            "detected project type",
            "dependencies found",
        ]

        content_lower = "\n".join(lines).lower()
        return any(pattern in content_lower for pattern in analysis_patterns)

    def _extract_git_clone_info(self, lines: list, original_output: str) -> str:
        """Extract key info from git clone output."""
        summary = []

        # Look for key git clone indicators
        clone_target = ""
        progress_info = []
        completion_info = []

        for line in lines:
            line_lower = line.lower()

            if "cloning into" in line_lower:
                clone_target = line.strip()

            elif any(
                progress in line_lower
                for progress in ["receiving objects", "resolving deltas", "counting objects"]
            ):
                if len(progress_info) < 5:  # Limit progress lines
                    progress_info.append(line.strip())

            elif any(
                completion in line_lower for completion in ["done", "completed", "checking out"]
            ):
                completion_info.append(line.strip())

        summary.append("🔄 Git Clone Summary:")

        if clone_target:
            summary.append(f"📂 {clone_target}")

        if progress_info:
            summary.append(f"\n📊 Progress indicators:")
            summary.extend(progress_info)

        if completion_info:
            summary.append(f"\n✅ Completion status:")
            summary.extend(completion_info[:3])  # Show first 3 completion messages

        # Show first and last lines for full context
        if len(lines) > 20:
            summary.append(f"\nFirst 10 lines:")
            summary.extend(lines[:10])
            summary.append(f"\n... [middle output truncated] ...")
            summary.append(f"\nLast 10 lines:")
            summary.extend(lines[-10:])
        else:
            summary.append(f"\nFull output:")
            summary.extend(lines)

        summary.append(
            f"\n💡 Use 'file_io' to list directory contents or 'bash' to verify clone status."
        )

        return "\n".join(summary)

    def _extract_project_analysis_info(self, lines: list, original_output: str) -> str:
        """Extract key info from project analysis output."""
        summary = []

        # Look for project type indicators
        project_types = []
        config_files = []
        dependencies = []
        structure_info = []

        for line in lines:
            line_lower = line.lower().strip()

            # Project type detection
            if "maven" in line_lower or "pom.xml" in line_lower:
                project_types.append("Maven")
                if "pom.xml" in line_lower:
                    config_files.append(line.strip())

            elif "gradle" in line_lower or "build.gradle" in line_lower:
                project_types.append("Gradle")
                if "build.gradle" in line_lower:
                    config_files.append(line.strip())

            elif "npm" in line_lower or "package.json" in line_lower:
                project_types.append("Node.js")
                if "package.json" in line_lower:
                    config_files.append(line.strip())

            elif "python" in line_lower or "requirements.txt" in line_lower:
                project_types.append("Python")
                if "requirements.txt" in line_lower:
                    config_files.append(line.strip())

            # Dependencies
            elif any(
                dep_indicator in line_lower
                for dep_indicator in ["dependency", "dependencies", "import", "require"]
            ):
                if len(dependencies) < 5:
                    dependencies.append(line.strip())

            # Structure info
            elif any(
                structure_word in line_lower
                for structure_word in ["src/", "lib/", "target/", "build/", "node_modules/"]
            ):
                if len(structure_info) < 10:
                    structure_info.append(line.strip())

        summary.append("🔍 Project Analysis Summary:")

        if project_types:
            unique_types = list(set(project_types))
            summary.append(f"📋 Project Types: {', '.join(unique_types)}")

        if config_files:
            summary.append(f"⚙️ Configuration Files:")
            summary.extend(config_files[:5])  # Show first 5 config files

        if dependencies:
            summary.append(f"\n📦 Dependencies Found:")
            summary.extend(dependencies[:5])  # Show first 5 dependencies

        if structure_info:
            summary.append(f"\n📁 Project Structure:")
            summary.extend(structure_info[:8])  # Show first 8 structure items

        # Show sample of full output
        if len(lines) > 30:
            summary.append(f"\nAnalysis Output (first 15 lines):")
            summary.extend(lines[:15])
            summary.append(f"\n... [analysis truncated, {len(lines)} total lines] ...")
            summary.append(f"\nAnalysis Output (last 10 lines):")
            summary.extend(lines[-10:])
        else:
            summary.append(f"\nFull Analysis Output:")
            summary.extend(lines)

        summary.append(
            f"\n💡 Use 'file_io' to examine specific config files or 'bash' to explore project structure."
        )

        return "\n".join(summary)

    def execute(
        self,
        action: str,
        repository_url: Optional[str] = None,
        target_directory: Optional[str] = None,
        branch: Optional[str] = None,
        ref: Optional[str] = None,
        working_directory: str = "/workspace",
        **kwargs,
    ) -> ToolResult:
        """
        Execute project setup actions.

        Args:
            action: Action to perform ('clone', 'detect_project_type', 'install_dependencies', 'analyze_structure')
            repository_url: Git repository URL (required for 'clone')
            target_directory: Directory to clone into (optional, auto-generated if not provided)
            branch: Legacy branch/ref handle to check out after cloning (optional)
            ref: Git branch, tag, release tag, or commit hash to check out after cloning
            working_directory: Base directory for operations

        `clone` is side-effect free (spec §3.4-1): dependency/toolchain
        installation is reached only through `install_dependencies` (the
        `build(action='deps')` path) or `project(action='provision')`. A legacy
        `auto_install_deps` argument is accepted and ignored via **kwargs.
        """

        valid_actions = [
            "clone",
            "detect_project_type",
            "install_dependencies",
            "analyze_structure",
        ]

        if action not in valid_actions:
            raise ToolError(
                message=f"Invalid action '{action}'. Must be one of: {', '.join(valid_actions)}",
                suggestions=[
                    f"Use one of the valid actions: {', '.join(valid_actions)}",
                    "• clone: Clone a repository",
                    "• detect_project_type: Detect project type and build system",
                    "• install_dependencies: Install project dependencies",
                    "• analyze_structure: Analyze project structure and suggest setup steps",
                ],
                error_code="INVALID_ACTION",
            )

        try:
            if action == "clone":
                return self._clone_repository(
                    repository_url,
                    target_directory,
                    branch,
                    ref,
                    working_directory,
                )
            elif action == "detect_project_type":
                return self._detect_project_type(working_directory)
            elif action == "install_dependencies":
                return self._install_dependencies(working_directory)
            elif action == "analyze_structure":
                return self._analyze_structure(working_directory)

        except Exception as e:
            raise ToolError(
                message=f"Project setup failed: {str(e)}",
                suggestions=[
                    "Check network connectivity for repository cloning",
                    "Verify repository URL is accessible",
                    "Ensure sufficient disk space in the container",
                    "Check if required tools are installed",
                ],
                error_code="PROJECT_SETUP_ERROR",
            )

    def _clone_repository(
        self,
        repository_url: str,
        target_directory: str,
        branch: str,
        ref: Optional[str],
        working_directory: str,
    ) -> ToolResult:
        """Clone a repository with comprehensive error handling.

        Side-effect free: nothing is installed here (spec §3.4-1)."""

        if not repository_url:
            raise ToolError(
                message="repository_url is required for clone action",
                suggestions=[
                    "Constraint: clone requires a non-empty repository URL",
                    "Constraint: the repository must be reachable with the container's credentials",
                ],
                error_code="MISSING_REPOSITORY_URL",
            )

        if not self.web_access:
            refusal = self._refuse_other_repository(repository_url)
            if refusal is not None:
                return refusal

        # Generate target directory if not provided
        if not target_directory:
            target_directory = repository_url.split("/")[-1].replace(".git", "")

        legacy_branch = branch if branch and not ref else None
        requested_ref = ref or legacy_branch

        # Build git clone command
        clone_cmd = f"git clone {shlex.quote(repository_url)} {shlex.quote(target_directory)}"

        # Check if git is installed
        git_check = self.orchestrator.execute_command("which git", workdir=working_directory)
        if git_check["exit_code"] != 0:
            raise ToolError(
                message="Git is not installed in the container",
                suggestions=[
                    "Observed capability: no Git executable is available",
                    "Constraint: cloning requires a working Git executable",
                ],
                documentation_links=[
                    "https://git-scm.com/book/en/v2/Getting-Started-Installing-Git"
                ],
                error_code="GIT_NOT_INSTALLED",
            )

        # Execute clone command
        logger.info(f"Cloning repository: {repository_url}")
        result = self.orchestrator.execute_command(clone_cmd, workdir=working_directory)

        if result["exit_code"] != 0:
            return self._handle_clone_error(
                result["output"],
                repository_url,
                target_directory,
                clone_cmd,
                requested_ref=requested_ref,
                clone_path=os.path.join(working_directory, target_directory),
                working_directory=working_directory,
            )

        # Verify clone was successful
        clone_path = os.path.join(working_directory, target_directory)
        verify_result = self.orchestrator.execute_command(
            f"ls -la {clone_path}", workdir=working_directory
        )

        if verify_result["exit_code"] != 0:
            raise ToolError(
                message="Repository clone verification failed",
                suggestions=[
                    "Observed fact: the expected clone directory could not be listed",
                    "Relevant constraints: target path, disk space, and permissions",
                ],
                error_code="CLONE_VERIFICATION_FAILED",
            )

        ref_fetched_directly = False
        if requested_ref:
            checkout_result, ref_fetched_directly = self._checkout_ref(
                clone_path=clone_path,
                requested_ref=requested_ref,
                working_directory=working_directory,
                repository_url=repository_url,
                target_directory=target_directory,
            )
            if checkout_result is not None:
                return checkout_result

        # Recurse git submodules AFTER the ref is checked out (submodule pins
        # follow the checked-out commit). `git clone` is not recursive, so a repo
        # whose real sources live in submodules (TVM's 3rdparty/tvm-ffi, dlpack,
        # ...) would otherwise clone empty and fail the native build — and the
        # agent burns iterations rediscovering it. Best-effort: a submodule fetch
        # failure (network, private submodule) must never fail the clone.
        submodule_status = self._init_submodules(clone_path, working_directory)

        ownership_failure = self._hand_checkout_to_project_user(clone_path, repository_url)
        if ownership_failure is not None:
            return ownership_failure

        resolved_commit = self._resolve_commit(clone_path, working_directory)

        output = f"✅ Repository cloned successfully!\n\n"
        output += f"📂 Repository: {repository_url}\n"
        output += f"📁 Directory: {clone_path}\n"
        if legacy_branch:
            output += f"🌿 Branch: {legacy_branch}\n"
        if requested_ref:
            output += f"🔖 Ref: {requested_ref}\n"
        if ref_fetched_directly:
            output += (
                "📥 No branch or tag of the remote reaches this ref, "
                "so it was fetched directly from origin before the checkout\n"
            )
        if resolved_commit:
            output += f"🧾 Commit: {resolved_commit}\n"
        if submodule_status:
            output += f"🔗 Submodules: {submodule_status}\n"

        # Detect project type
        project_type = self._detect_project_type_in_directory(clone_path)
        output += f"🔍 Project Type: {project_type['type']}\n"

        if project_type["build_files"]:
            output += f"📋 Build Files: {', '.join(project_type['build_files'])}\n"

        # Detect the Java requirements for Java projects. The JDK to use is
        # not narrated here: the `project` facade adds the survey's java line
        # to every clone answer, from the survey, so a fresh clone and an
        # existing checkout say the same thing.
        java_version_required = None
        if project_type["type"] in ["maven", "gradle"]:
            java_version_required = self._detect_java_version_requirement(clone_path, project_type)

        metadata = {
            "repository_url": repository_url,
            "target_directory": target_directory,
            "clone_path": clone_path,
            "project_type": project_type,
            "java_version_required": java_version_required,
            "ref": requested_ref,
            "resolved_commit": resolved_commit,
        }
        detected = getattr(self, "_detected_java_requirements", None)
        if detected and detected[0] == clone_path:
            metadata["java_requirements"] = detected[1]
        if legacy_branch:
            metadata["branch"] = legacy_branch
        if ref_fetched_directly:
            metadata["ref_fetched_directly"] = True

        # Clone is side-effect free (spec §3.4-1): fetch, submodules, detect,
        # stop.  The result ends with observed project facts.  Phase policy and
        # the model choose any later action; clone does not append a generated
        # setup plan or an exact provision/build call.

        return ToolResult.completed_success(output=output, metadata=metadata)

    def _checkout_ref(
        self,
        *,
        clone_path: str,
        requested_ref: str,
        working_directory: str,
        repository_url: str,
        target_directory: str,
    ) -> tuple[Optional[ToolResult], bool]:
        """Fetch tags and check out the requested repository ref.

        Returns ``(failure, fetched_directly)``: ``failure`` is None when the
        checkout succeeded, and ``fetched_directly`` says the ref had to be
        fetched from origin by name because no branch or tag reached it (a
        pinned commit left behind by a force-push still checks out this way
        while the remote serves it).
        """

        fetch_cmd = f"git -C {shlex.quote(clone_path)} fetch --tags --force"
        fetch_result = self.orchestrator.execute_command(fetch_cmd, workdir=working_directory)
        if fetch_result["exit_code"] != 0:
            return (
                self._handle_ref_checkout_error(
                    output=fetch_result.get("output", ""),
                    repository_url=repository_url,
                    target_directory=target_directory,
                    clone_path=clone_path,
                    requested_ref=requested_ref,
                    command=fetch_cmd,
                    error_code="REF_FETCH_FAILED",
                ),
                False,
            )

        checkout_cmd = (
            f"git -C {shlex.quote(clone_path)} checkout --detach {shlex.quote(requested_ref)}"
        )
        checkout_result = self.orchestrator.execute_command(checkout_cmd, workdir=working_directory)
        if checkout_result["exit_code"] == 0:
            return None, False

        # The clone only brings what branches and tags reach. A pinned commit
        # the remote no longer reaches that way can still be fetched by name.
        direct_fetch_cmd = (
            f"git -C {shlex.quote(clone_path)} fetch --force origin {shlex.quote(requested_ref)}"
        )
        direct_fetch_result = self.orchestrator.execute_command(
            direct_fetch_cmd, workdir=working_directory
        )
        details = [f"$ {direct_fetch_cmd}", direct_fetch_result.get("output", "")]
        if direct_fetch_result["exit_code"] == 0:
            retry_result = self.orchestrator.execute_command(
                checkout_cmd, workdir=working_directory
            )
            if retry_result["exit_code"] == 0:
                return None, True
            note = (
                "A direct fetch of this ref from origin succeeded, "
                "but the checkout still failed."
            )
            details += [f"$ {checkout_cmd}", retry_result.get("output", "")]
        else:
            note = "A direct fetch of this ref from origin was also tried, and it failed."

        return (
            self._handle_ref_checkout_error(
                output=checkout_result.get("output", ""),
                repository_url=repository_url,
                target_directory=target_directory,
                clone_path=clone_path,
                requested_ref=requested_ref,
                command=checkout_cmd,
                error_code="REF_CHECKOUT_FAILED",
                note=note,
                details="\n".join(details),
            ),
            False,
        )

    def _hand_checkout_to_project_user(
        self, clone_path: str, repository_url: str
    ) -> Optional[ToolResult]:
        """Give the finished checkout to the project user, when one is set.

        Root cloned it (the workspace belongs to the harness); the project's
        own builds and tests run as the project user and must be able to write
        to it. Runs through the control channel, after the ref checkout and the
        submodules, so nothing root writes later in the clone is left behind.
        """
        user = configured_project_user(self.orchestrator)
        if not user:
            return None
        command = f"chown -R {user}:{user} {shlex.quote(clone_path)}"
        result = self.orchestrator.execute_control_command(command, workdir=None)
        if result.get("exit_code") == 0 and result.get("success") is not False:
            return None
        return ToolResult.completed_failure(
            output=result.get("output", ""),
            error=(
                f"The repository was cloned, but the checkout could not be given to the "
                f"project user {user!r}, so the project's own commands could not write to it"
            ),
            error_code="CHECKOUT_OWNERSHIP_FAILED",
            suggestions=[
                f"Observed fact: `{command}` exited with {result.get('exit_code')}",
                f"Constraint: the container image must define the account {user!r}",
            ],
            metadata={
                "repository_url": repository_url,
                "target_directory": clone_path,
                "command": command,
                "exit_code": result.get("exit_code"),
            },
        )

    def _init_submodules(self, clone_path: str, working_directory: str) -> Optional[str]:
        """Recurse git submodules when the repo declares any (`.gitmodules`).

        Returns a short status for the clone output, or None when the repo has no
        submodules. Best-effort: submodule fetch failures are logged and reported
        but never fail the clone (the agent can still work with what cloned).
        """
        probe = self.orchestrator.execute_command(
            f"test -f {shlex.quote(clone_path)}/.gitmodules", workdir=working_directory
        )
        if probe.get("exit_code") != 0:
            return None  # no submodules declared

        logger.info("Repository declares submodules — recursing (git submodule update)")
        result = self.orchestrator.execute_command(
            f"git -C {shlex.quote(clone_path)} submodule update --init --recursive",
            workdir=working_directory,
            timeout=1200,
        )
        if result.get("exit_code") == 0:
            return "initialized"
        logger.warning(
            f"Submodule init did not fully complete (continuing): {result.get('output', '')[:200]}"
        )
        return "init incomplete"

    def _resolve_commit(self, clone_path: str, working_directory: str) -> Optional[str]:
        """Resolve the checked-out commit SHA for traceable setup reports."""

        commit_cmd = f"git -C {shlex.quote(clone_path)} rev-parse HEAD"
        commit_result = self.orchestrator.execute_command(commit_cmd, workdir=working_directory)
        if commit_result["exit_code"] != 0:
            logger.warning(
                f"Could not resolve git commit for cloned repository: {commit_result.get('output', '')}"
            )
            return None

        resolved_commit = commit_result.get("output", "").strip()
        return resolved_commit or None

    def _handle_ref_checkout_error(
        self,
        *,
        output: str,
        repository_url: str,
        target_directory: str,
        clone_path: str,
        requested_ref: str,
        command: str,
        error_code: str,
        note: Optional[str] = None,
        details: Optional[str] = None,
    ) -> ToolResult:
        """Return a clone result failure when the requested ref cannot be checked out.

        ``note`` is one extra line for the error, and ``details`` is extra
        command output appended after ``output`` in the raw output."""

        error = f"Failed to check out repository ref '{requested_ref}'"
        if note:
            error += f"\n{note}"
        raw_output = output
        if details:
            raw_output = f"{output}\n\n{details}" if output else details

        return ToolResult.completed_failure(
            output="",
            error=error,
            error_code=error_code,
            suggestions=[
                "Constraint: the requested ref must resolve to a branch, tag, or commit",
                "Constraint: abbreviated commit ids must be unambiguous",
            ],
            raw_output=raw_output,
            metadata={
                "repository_url": repository_url,
                "target_directory": target_directory,
                "clone_path": clone_path,
                "ref": requested_ref,
                "command": command,
            },
        )

    def _detect_project_type(self, working_directory: str) -> ToolResult:
        """Detect project type based on files in the directory."""

        project_type = self._detect_project_type_in_directory(working_directory)

        output = f"🔍 Project Type Detection Results\n\n"
        output += f"📋 Project Type: {project_type['type']}\n"

        if project_type["build_files"]:
            output += f"📄 Build Files Found:\n"
            for file in project_type["build_files"]:
                output += f"  • {file}\n"

        if project_type["language"]:
            output += f"💻 Primary Language: {project_type['language']}\n"

        if project_type["dependencies"]:
            output += f"📦 Dependencies: {', '.join(project_type['dependencies'])}\n"

        if project_type["suggested_tools"]:
            output += f"\n🔧 Recommended Tools:\n"
            for tool in project_type["suggested_tools"]:
                output += f"  • {tool}\n"

        return ToolResult.completed_success(output=output, metadata=project_type)

    def _detect_project_type_in_directory(self, directory: str) -> Dict[str, Any]:
        """Detect project type in a specific directory."""

        # Check for common build files
        result = self.orchestrator.execute_command(
            f"find {directory} -maxdepth 2 -name 'pom.xml' -o -name 'build.gradle' -o -name 'package.json' -o -name 'pyproject.toml' -o -name 'requirements.txt' -o -name 'Cargo.toml' -o -name 'go.mod'",
            workdir=directory,
        )

        if result["exit_code"] != 0:
            return {
                "type": "unknown",
                "build_files": [],
                "language": None,
                "dependencies": [],
                "suggested_tools": ["bash"],
            }

        build_files = [f.strip() for f in result["output"].split("\n") if f.strip()]

        # Determine project type
        project_type = "unknown"
        language = None
        dependencies = []
        suggested_tools = []

        # Root markers WIN over nested (subdirectory) markers. The find above is
        # maxdepth-2, so a binding subdirectory's build file (TVM's jvm/pom.xml)
        # can appear alongside — and before — the repo's root marker
        # (pyproject.toml). First-match-wins over the raw list let the java
        # binding displace the python primary; classify from the root files when
        # any exist, so the PRIMARY language wins. Only when the root has no
        # marker at all do we fall back to the nested ones (single-module repos
        # whose only pom.xml lives one level down).
        directory_prefix = directory.rstrip("/") + "/"

        def _is_root_file(path: str) -> bool:
            # A file directly in `directory` has no further "/" after the prefix.
            if not path.startswith(directory_prefix):
                # Relative or unexpected shape: treat "bare-name" (no slash) as root.
                return "/" not in path
            return "/" not in path[len(directory_prefix) :]

        root_files = [f for f in build_files if _is_root_file(f)]
        classify_files = root_files or build_files

        for file in classify_files:
            if "pom.xml" in file:
                project_type = "maven"
                language = "java"
                suggested_tools = ["maven", "bash"]
                break
            elif "build.gradle" in file:
                project_type = "gradle"
                language = "java"
                suggested_tools = ["gradle", "bash"]
                break
            elif "package.json" in file:
                project_type = "npm"
                language = "javascript"
                suggested_tools = ["npm", "bash"]
                break
            elif "pyproject.toml" in file:
                project_type = "python"
                language = "python"
                suggested_tools = ["uv", "bash"]
                break
            elif "requirements.txt" in file:
                project_type = "python"
                language = "python"
                suggested_tools = ["uv", "bash"]
                break
            elif "Cargo.toml" in file:
                project_type = "rust"
                language = "rust"
                suggested_tools = ["cargo", "bash"]
                break
            elif "go.mod" in file:
                project_type = "go"
                language = "go"
                suggested_tools = ["go", "bash"]
                break

        return {
            "type": project_type,
            "build_files": build_files,
            "language": language,
            "dependencies": dependencies,
            "suggested_tools": suggested_tools,
        }

    def _detect_java_version_requirement(
        self, project_path: str, project_type: Dict[str, Any]
    ) -> Optional[str]:
        """
        Detect the required Java version for Maven/Gradle projects.

        Returns:
            str: Java version (e.g., "17", "11", "8") or None if not detected
        """
        if project_type.get("type") not in ["maven", "gradle"] or not self.orchestrator:
            return None

        logger.info(
            f"Detecting Java version requirement for {project_type.get('type')} project at {project_path}"
        )

        if project_type.get("type") == "maven":
            return self._detect_maven_java_version(project_path)
        elif project_type.get("type") == "gradle":
            return self._detect_gradle_java_version(project_path)

        return None

    def _detect_maven_java_version(self, project_path: str) -> Optional[str]:
        """Detect Java version from Maven pom.xml files."""
        # Read main pom.xml UNTRUNCATED — parsed internally (enforcer requireJavaVersion,
        # maven.compiler.*, compiler-plugin <source>/<target>) and never shown to the
        # model. XML-aware truncation drops enforcer/plugin-config blocks on large poms,
        # so the required JDK could be missed (cassandra-java-driver: <source>1.8 at
        # line 620 -> defaulted to 11 -> core won't compile).
        main_pom_result = self.orchestrator.execute_command(
            f"cat {project_path}/pom.xml", truncate_output=False
        )
        if main_pom_result["exit_code"] != 0 or not main_pom_result.get("output"):
            logger.warning(f"Could not read main pom.xml at {project_path}")
            return None

        main_pom_content = main_pom_result["output"]
        all_pom_contents = [main_pom_content]
        pom_locations = [f"{project_path}/pom.xml"]

        # Check for parent POM (multi-module projects)
        parent_pattern = r"<parent>.*?<artifactId>([^<]+)</artifactId>.*?</parent>"
        parent_match = re.search(parent_pattern, main_pom_content, re.DOTALL)
        if parent_match:
            parent_artifact_id = parent_match.group(1)
            # Look for parent POM in common locations
            possible_parent_paths = [
                f"{project_path}/{parent_artifact_id}/pom.xml",
                f"{project_path}/../{parent_artifact_id}/pom.xml",
            ]

            for parent_path in possible_parent_paths:
                # Extract properties section from parent POM to avoid large content
                props_result = self.orchestrator.execute_command(
                    f"sed -n '/<properties>/,/<\\/properties>/p' {parent_path} 2>/dev/null || echo ''"
                )
                if props_result.get("success") and props_result.get("output"):
                    minimal_parent = f"<project>{props_result.get('output', '')}</project>"
                    all_pom_contents.append(minimal_parent)
                    pom_locations.append(parent_path)
                    logger.info(f"Found parent POM at: {parent_path}")
                    break

        from sag.agent.physical_survey import read_ci_java_versions_from_checkout

        from .java_versions import choose_java_major, maven_java_requirements

        requirements = maven_java_requirements(list(zip(all_pom_contents, pom_locations)))
        ci = read_ci_java_versions_from_checkout(self.orchestrator, project_path)
        requirements["ci_java_majors"] = [str(major) for major in ci.majors]
        requirements["java_version_file_major"] = (
            str(ci.version_file_major) if ci.version_file_major is not None else None
        )
        self._detected_java_requirements = (project_path, requirements)
        # The survey's rule on the same requirements: the active JDK has no say.
        choice = choose_java_major(requirements)
        self._detected_java_basis = choice.basis
        return choice.major

    def _detect_gradle_java_version(self, project_path: str) -> Optional[str]:
        """Detect Java version from Gradle build files."""
        # Try build.gradle first, then build.gradle.kts
        gradle_files = ["build.gradle", "build.gradle.kts"]
        gradle_content = None

        for gradle_file in gradle_files:
            result = self.orchestrator.execute_command(f"cat {project_path}/{gradle_file}")
            if result.get("success") and result.get("output"):
                gradle_content = result.get("output", "")
                logger.info(f"Reading Gradle configuration from {gradle_file}")
                break

        if not gradle_content:
            logger.warning(f"Could not read Gradle build files at {project_path}")
            return None

        # Extract Java version from Gradle configuration
        java_version_patterns = [
            # Java toolchain configuration (highest priority)
            r"java\s*\{\s*toolchain\s*\{\s*languageVersion\s*=\s*JavaLanguageVersion\.of\((\d+)\)",
            r"languageVersion\.set\(JavaLanguageVersion\.of\((\d+)\)\)",
            r"java\.toolchain\.languageVersion\s*=\s*JavaLanguageVersion\.of\((\d+)\)",
            # Source/Target compatibility
            r"sourceCompatibility\s*=\s*['\"]?(\d+(?:\.\d+)?)['\"]?",
            r"targetCompatibility\s*=\s*['\"]?(\d+(?:\.\d+)?)['\"]?",
            r"sourceCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)",
            r"targetCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)",
            # Kotlin DSL style
            r"java\.sourceCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)",
            r"java\.targetCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)",
        ]

        for pattern in java_version_patterns:
            match = re.search(pattern, gradle_content, re.IGNORECASE | re.MULTILINE)
            if match:
                version = _normalize_java_version(match.group(1))
                if not version:
                    # Rejected capture: fall through to the next pattern.
                    continue
                logger.info(f"Found Java version from Gradle: {version}")
                return version

        logger.warning(f"No Java version found in Gradle configuration for {project_path}")
        return None

    def _install_dependencies_for_project_type(
        self, project_type: Dict[str, Any], directory: str, java_version: Optional[str] = None
    ) -> Dict[str, Any]:
        """Install dependencies based on project type and detected Java version."""

        if project_type["type"] == "maven":
            detected = getattr(self, "_detected_java_requirements", None)
            if detected and detected[0] == directory:
                requirements = detected[1]
                # The CI's majors and the version file count too: a choice made
                # from them is installed by the pre-flight, never by apt below.
                if any(
                    requirements.get(key)
                    for key in (
                        "runtime",
                        "compiler_release",
                        "unresolved",
                        "ci_java_majors",
                        "java_version_file_major",
                    )
                ):
                    outcome = JdkPreflight(self.orchestrator).run(
                        java_version, requirements=requirements
                    )
                    # A JDK the hold made active satisfies the call as a
                    # matching one does (the toolchain note alone does not
                    # make it unknown).
                    satisfied = outcome.matched or outcome.provisioned
                    if outcome.mismatch or (outcome.unknown and not satisfied):
                        return {
                            "success": False,
                            "error": outcome.narration,
                            "java_requirements": requirements,
                            "java_requirement_status": "unknown" if outcome.unknown else "mismatch",
                        }
                    # The preflight has already proved or activated the Maven
                    # JVM. Installing default-jdk here could silently replace it.
                    installed = self.orchestrator.execute_command(
                        "DEBIAN_FRONTEND=noninteractive apt-get install -y maven", workdir=directory
                    )
                    if installed.get("success"):
                        self._register_maven_runtime_overlay()
                        self._provision_required_maven_if_needed(directory)
                    return {
                        "success": bool(installed.get("success")),
                        "installed": (
                            f"Maven; Java {outcome.active_version} made active by the pre-flight"
                            if outcome.provisioned
                            else "Maven; active Java preserved after constraint verification"
                        ),
                        "error": (
                            None
                            if installed.get("success")
                            else installed.get("output", "Maven installation failed")
                        ),
                        "java_version": outcome.active_version,
                        "java_requirements": requirements,
                        "java_requirement_status": "unknown" if outcome.unknown else "satisfied",
                        "output": outcome.narration + "\n" + installed.get("output", ""),
                    }
            # Determine which Java package to install
            if java_version and java_version.isdigit():
                java_package = f"openjdk-{java_version}-jdk"
                logger.info(
                    f"Installing dependencies for Maven project with Java {java_version}: {java_package}, maven"
                )
            else:
                java_package = "default-jdk"
                logger.info("Installing dependencies for Maven project: default-jdk, maven")

            # 1. Update package lists
            logger.info("Updating package lists with apt-get update...")
            update_result = self.orchestrator.execute_command("apt-get update")
            if not update_result["success"]:
                logger.warning(
                    f"apt-get update failed, but proceeding with install: {update_result['output']}"
                )

            # 2. Install packages
            install_cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y {java_package} maven"
            result = self.orchestrator.execute_command(install_cmd, workdir=directory)

            if result["success"]:
                # Setup Java environment after installation
                java_home = self._setup_java_environment(java_version)
                if java_home:
                    self._register_java_runtime_overlay(java_home, java_version)
                self._register_maven_runtime_overlay()
                self._provision_required_maven_if_needed(directory)

                installed_description = (
                    f"Java JDK {java_version or 'default'} and Maven with environment setup"
                )
                return {
                    "success": True,
                    "installed": installed_description,
                    "java_version": java_version,
                    "java_home": java_home,
                    "output": result["output"],
                }
            else:
                # Try alternative packages if specific version fails
                if java_version and java_package != "default-jdk":
                    logger.warning(f"Failed to install {java_package}, trying alternative packages")
                    alt_packages = [
                        f"openjdk-{java_version}-jdk-headless",
                        f"java-{java_version}-openjdk",
                        "default-jdk",  # Final fallback
                    ]

                    for alt_package in alt_packages:
                        logger.info(f"Trying alternative package: {alt_package}")
                        alt_cmd = (
                            f"DEBIAN_FRONTEND=noninteractive apt-get install -y {alt_package} maven"
                        )
                        alt_result = self.orchestrator.execute_command(alt_cmd, workdir=directory)
                        if alt_result["success"]:
                            java_home = self._setup_java_environment(
                                java_version if alt_package != "default-jdk" else None
                            )
                            if java_home:
                                self._register_java_runtime_overlay(
                                    java_home,
                                    java_version if alt_package != "default-jdk" else None,
                                )
                            self._register_maven_runtime_overlay()
                            self._provision_required_maven_if_needed(directory)
                            return {
                                "success": True,
                                "installed": f"{alt_package} and Maven with environment setup",
                                "java_version": (
                                    java_version if alt_package != "default-jdk" else None
                                ),
                                "java_home": java_home,
                                "output": alt_result["output"],
                            }

                return {
                    "success": False,
                    "error": result["output"],
                    "exit_code": result["exit_code"],
                    "java_version_requested": java_version,
                }

        elif project_type["type"] == "gradle":
            # Gradle ships its own build tool via the gradlew wrapper, so only the
            # JDK needs provisioning here. Do NOT install the maven package.
            if java_version and java_version.isdigit():
                java_package = f"openjdk-{java_version}-jdk"
                logger.info(
                    f"Installing dependencies for Gradle project with Java {java_version}: {java_package}"
                )
            else:
                java_package = "default-jdk"
                logger.info("Installing dependencies for Gradle project: default-jdk")

            # 1. Update package lists
            logger.info("Updating package lists with apt-get update...")
            update_result = self.orchestrator.execute_command("apt-get update")
            if not update_result["success"]:
                logger.warning(
                    f"apt-get update failed, but proceeding with install: {update_result['output']}"
                )

            # 2. Install the JDK package only (gradlew wrapper handles the build tool)
            install_cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y {java_package}"
            result = self.orchestrator.execute_command(install_cmd, workdir=directory)

            if result["success"]:
                # Setup Java environment after installation
                java_home = self._setup_java_environment(java_version)
                if java_home:
                    self._register_java_runtime_overlay(java_home, java_version)

                installed_description = (
                    f"Java JDK {java_version or 'default'} with environment setup "
                    "(Gradle uses the gradlew wrapper)"
                )
                return {
                    "success": True,
                    "installed": installed_description,
                    "java_version": java_version,
                    "java_home": java_home,
                    "output": result["output"],
                }
            else:
                # Try alternative packages if the specific version fails
                if java_version and java_package != "default-jdk":
                    logger.warning(f"Failed to install {java_package}, trying alternative packages")
                    alt_packages = [
                        f"openjdk-{java_version}-jdk-headless",
                        f"java-{java_version}-openjdk",
                        "default-jdk",  # Final fallback
                    ]

                    for alt_package in alt_packages:
                        logger.info(f"Trying alternative package: {alt_package}")
                        alt_cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y {alt_package}"
                        alt_result = self.orchestrator.execute_command(alt_cmd, workdir=directory)
                        if alt_result["success"]:
                            effective_version = (
                                java_version if alt_package != "default-jdk" else None
                            )
                            java_home = self._setup_java_environment(effective_version)
                            if java_home:
                                self._register_java_runtime_overlay(java_home, effective_version)
                            return {
                                "success": True,
                                "installed": (
                                    f"{alt_package} with environment setup "
                                    "(Gradle uses the gradlew wrapper)"
                                ),
                                "java_version": effective_version,
                                "java_home": java_home,
                                "output": alt_result["output"],
                            }

                return {
                    "success": False,
                    "error": result["output"],
                    "exit_code": result["exit_code"],
                    "java_version_requested": java_version,
                }

        elif project_type["type"] == "python":
            result = self._install_python_dependencies(directory)
            # ADDITIVE, never substitutive: a python-primary repo that also ships
            # a JVM binding (TVM's jvm/pom.xml) still needs Java+Maven for that
            # binding. Python provisioning above must not displace it. This runs
            # regardless of the python result so a python hiccup never silently
            # drops the Java toolchain the binding requires.
            binding_dir = detect_jvm_binding_dir(project_type, directory)
            if binding_dir:
                jvm = self._provision_jvm_binding(binding_dir)
                self._merge_jvm_binding_result(result, jvm)
            return result

        # Add more project types as needed
        return {
            "success": False,
            "error": f"Auto-installation not implemented for project type: {project_type['type']}",
        }

    def _provision_jvm_binding(self, binding_dir: str) -> Dict[str, Any]:
        """Provision Java + Maven for a JVM binding subdirectory of a python repo.

        Reuses the same Java-version detection and apt install path the Maven
        branch uses, so the JDK/Maven install is identical to a Java-primary
        repo's — this is the ADDITIVE half of the python+jvm contract. Returns a
        result dict describing what was installed; failures are surfaced (never a
        false green) but do not raise, so python setup already done is preserved.
        """
        binding_dir = binding_dir.rstrip("/")
        binding_type = {"type": "maven", "build_files": [f"{binding_dir}/pom.xml"]}
        java_version = self._detect_java_version_requirement(binding_dir, binding_type)
        logger.info(
            f"Python-primary repo ships a JVM binding at {binding_dir}; "
            f"additively provisioning Java+Maven (required Java: {java_version or 'default'})"
        )
        return self._install_dependencies_for_project_type(binding_type, binding_dir, java_version)

    @staticmethod
    def _merge_jvm_binding_result(
        python_result: Dict[str, Any], jvm_result: Dict[str, Any]
    ) -> None:
        """Fold an additive JVM-binding install into the python result in place.

        The overall install is a success only when python succeeded; the Java
        toolchain is recorded under a dedicated key so neither result masks the
        other (additive, honest — a Java failure is reported, not swallowed, and
        never flips python's success to false or vice versa).
        """
        python_result["jvm_binding"] = jvm_result
        if jvm_result.get("success"):
            installed = jvm_result.get("installed", "Java toolchain for JVM binding")
            existing = python_result.get("installed")
            python_result["installed"] = (
                f"{existing}; additionally {installed}" if existing else installed
            )
        else:
            python_result["jvm_binding_error"] = jvm_result.get(
                "error", "JVM binding provisioning failed"
            )

    def _install_python_dependencies(self, directory: str) -> Dict[str, Any]:
        """Real python setup via the shared helpers (spec 2026-07-07):
        PythonPreflight (manifest-driven, check-and-fix, never a hard block)
        -> project venv -> the detect_installer ladder commands -> env
        overlay. The ladder strings live ONLY in python_env.detect_installer;
        this method never invents install commands."""
        directory = directory.rstrip("/")
        manifest_read = read_live_build_requirements(self.orchestrator)
        if (
            not manifest_read.complete
            or manifest_read.conflict is not None
            or manifest_read.payload is None
        ):
            return {
                "success": False,
                "error": "live build requirements unavailable",
                "error_code": "BUILD_REQUIREMENTS_UNAVAILABLE",
                "blocker_owner": "harness",
                "build_requirements_status": manifest_read.conflict or "absent",
            }
        requirements = dict(manifest_read.payload)
        venv = requirements.get("python_venv") or f"{directory}/.venv"

        # Pre-flight FIRST (same pattern as python_tool.setup_env): satisfied
        # or absent requirement is a no-op; a mismatch provisions and narrates.
        outcome = PythonPreflight(self.orchestrator).run(
            requirements.get("python_version"),
            constraint=requirements.get("python_constraint"),
            source=requirements.get("python_version_source") or "requires-python",
            venv_path=venv,
        )
        if outcome.narration:
            logger.info(outcome.narration)

        # Venv next. A provisioning pre-flight already created it (uv/apt).
        creation_failure: Optional[Dict[str, Any]] = None
        # The venv and the installs are the project's own: they run as the
        # project user when one is configured.
        as_user = project_user_kwargs(self.orchestrator)
        if not outcome.provisioned and not self._python_venv_exists(venv):
            made = self.orchestrator.execute_command(
                f"python3 -m venv {venv}", workdir=directory, **as_user
            )
            if not made.get("success"):
                # Do NOT return here. The exact live failure (Debian splits
                # ensurepip out of the system python — 2026-07-24 TVM run) is
                # what the ensure_venv_pip ladder below repairs; an early
                # return made that ladder unreachable for creation failures.
                creation_failure = made

        output_lines = [outcome.narration] if outcome.narration else []

        # Bug #13 defect 1: a reused venv can be pip-less/broken (this very
        # phase left one behind in the live run) — probe/repair/recreate
        # BEFORE anything installs, narrated.
        repair = ensure_venv_pip(
            self.orchestrator, venv, python_version=requirements.get("python_version")
        )
        repair_note = venv_repair_note(repair, venv)
        if repair_note:
            logger.info(repair_note)
            output_lines.append(repair_note)

        if creation_failure is not None and not repair.get("ok"):
            return {
                "success": False,
                "error": (
                    f"could not create venv at {venv}: "
                    f"{creation_failure.get('output', '')} "
                    f"(repair ladder exhausted: {', '.join(repair.get('ladder') or [])})"
                ),
                "exit_code": creation_failure.get("exit_code"),
                "venv": venv,
            }

        # The project's OWN declared installer (shared faithfulness ladder).
        listing = self.orchestrator.execute_command(f"ls -A1 {directory}", workdir=directory)
        files_present = {
            line.strip() for line in (listing.get("output") or "").splitlines() if line.strip()
        }
        # Bug #13 defect 3: real extras only — read the metadata the editable
        # rungs verify their extras against.
        contents = {}
        for name in ("pyproject.toml", "setup.cfg"):
            if name in files_present:
                read = self.orchestrator.execute_command(
                    f"cat {directory}/{name}", workdir=directory
                )
                contents[name] = (read.get("output") or "") if read.get("success") else ""
        ladder = detect_installer(files_present, contents)
        if ladder.get("note"):
            logger.info(f"[setup] {ladder['note']}")
            output_lines.append(f"[setup] {ladder['note']}")
        commands = [
            c.replace("{venv}", venv).replace("{dir}", directory) for c in ladder["commands"]
        ]
        for cmd in commands:
            result = self.orchestrator.execute_command(cmd, workdir=directory, **as_user)
            output_lines.append(f"$ {cmd}")
            if not result.get("success"):
                return {
                    "success": False,
                    "error": result.get("output", ""),
                    "exit_code": result.get("exit_code"),
                    "installer": ladder["installer"],
                    "command": cmd,
                    "venv": venv,
                }

        python_version = requirements.get("python_version") or outcome.active_version
        self._register_python_runtime_overlay(venv, python_version)

        if commands:
            installed = (
                f"Python dependencies via {ladder['installer']} "
                f"(source: {ladder['source']}), venv at {venv}"
            )
        else:
            # Honest empty ladder: nothing declared means nothing installed.
            installed = (
                f"Python venv at {venv}; no declared install commands found — " "nothing installed"
            )
        return {
            "success": True,
            "installed": installed,
            "installer": ladder["installer"],
            "install_commands": commands,
            "venv": venv,
            "python_version": python_version,
            "output": "\n".join(output_lines),
        }

    def _python_venv_exists(self, venv: str) -> bool:
        probe = self.orchestrator.execute_command(
            f"test -x {venv}/bin/python && echo EXISTS || echo MISSING"
        )
        return "EXISTS" in (probe.get("output") or "")

    def _register_python_runtime_overlay(self, venv: str, version: Optional[str]) -> None:
        """Register the project venv interpreter (mirrors the Java overlay)."""
        try:
            EnvOverlayStore(self.orchestrator).register(
                "python",
                f"{venv}/bin/python",
                version=version,
                source="project_setup_install",
                env={"VIRTUAL_ENV": venv},
                path_prepend=[f"{venv}/bin"],
                activate=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to register Python env overlay: {exc}")

    def _register_java_runtime_overlay(self, java_home: str, java_version: Optional[str]) -> None:
        """Register the Java runtime selected by setup without changing install semantics."""
        java_home = java_home.rstrip("/")
        java_bin = f"{java_home}/bin/java"
        try:
            EnvOverlayStore(self.orchestrator).register(
                "java",
                java_bin,
                version=java_version,
                source="project_setup_install",
                env={"JAVA_HOME": java_home},
                path_prepend=[f"{java_home}/bin"],
                activate=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to register Java env overlay: {exc}")

    def _register_maven_runtime_overlay(self) -> None:
        """Register Maven from PATH after package installation."""
        try:
            result = self.orchestrator.execute_command("command -v mvn")
            if result.get("exit_code") != 0:
                return

            output = result.get("output", "")
            mvn_bin = output.strip().splitlines()[0].strip() if output.strip() else ""
            if not mvn_bin:
                return

            EnvOverlayStore(self.orchestrator).register(
                "maven",
                mvn_bin,
                source="project_setup_install",
                path_prepend=[os.path.dirname(mvn_bin)],
                activate=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to register Maven env overlay: {exc}")

    def _provision_required_maven_if_needed(self, directory: str) -> bool:
        """Proactively provision a newer Maven when the POM enforces a higher minimum.

        Projects frequently pin a Maven minimum via the enforcer plugin's
        ``requireMavenVersion`` rule. The base image ships an older Maven (e.g. 3.8.7),
        so the build would otherwise fail with "Detected Maven Version ... is not in the
        allowed range" and waste iterations. Installing the enforced minimum up-front,
        before the first build, avoids that reactive churn.

        Conservative by design: only acts when an enforced minimum is detected AND the
        installed Maven does not already satisfy it.
        """
        try:
            required = self._detect_maven_version_requirement(directory)
            if not required:
                return False

            if self._version_lt(MAVEN_PROVISION_VERSION, required):
                logger.warning(
                    f"Enforced Maven minimum {required} exceeds the provisionable version "
                    f"{MAVEN_PROVISION_VERSION}; leaving Maven resolution to the build step"
                )
                return False

            base_version = self._detect_installed_maven_version()
            if base_version and not self._version_lt(base_version, required):
                logger.info(
                    f"Installed Maven {base_version} already satisfies enforced minimum {required}"
                )
                return False

            logger.info(
                f"POM enforces Maven >= {required} but base Maven is "
                f"{base_version or 'unknown'}; provisioning Maven {MAVEN_PROVISION_VERSION}"
            )
            return self._provision_standalone_maven(required)
        except Exception as exc:
            logger.warning(f"Proactive Maven provisioning skipped due to error: {exc}")
            return False

    def _detect_maven_version_requirement(self, directory: str) -> Optional[str]:
        """Detect an enforced minimum Maven version from the POM's requireMavenVersion rule."""
        pom_result = self.orchestrator.execute_command(f"cat {directory}/pom.xml")
        if pom_result.get("exit_code") != 0 or not pom_result.get("output"):
            return None

        match = re.search(
            r"<requireMavenVersion>.*?<version>\s*([^<]+?)\s*</version>.*?</requireMavenVersion>",
            pom_result["output"],
            re.DOTALL | re.IGNORECASE,
        )
        if not match:
            return None

        minimum = self._extract_minimum_version(match.group(1))
        if minimum:
            logger.info(f"Detected enforced Maven minimum version: {minimum}")
        return minimum

    @staticmethod
    def _extract_minimum_version(raw: str) -> Optional[str]:
        """Extract the lower-bound version from a Maven version requirement string.

        Handles ranges like ``[3.9,)`` / ``(3.6,4.0)`` and plain pins like ``3.9.9``
        or ``>=3.9`` by returning the first dotted version sequence found.
        """
        match = re.search(r"\d+(?:\.\d+)*", raw or "")
        return match.group(0) if match else None

    def _detect_installed_maven_version(self) -> Optional[str]:
        """Return the version reported by the Maven currently on PATH, if any."""
        result = self.orchestrator.execute_command("mvn -version")
        output = result.get("output", "") or ""
        match = re.search(r"Apache Maven\s+(\d+(?:\.\d+)*)", output)
        return match.group(1) if match else None

    def _provision_standalone_maven(self, required_version: str) -> bool:
        """Download a standalone Maven distribution and register it as the active runtime."""
        maven_version = MAVEN_PROVISION_VERSION
        install_root = "/opt"
        maven_dir = f"{install_root}/apache-maven-{maven_version}"
        mvn_bin = f"{maven_dir}/bin/mvn"
        archive = f"/tmp/apache-maven-{maven_version}-bin.tar.gz"
        url = (
            "https://archive.apache.org/dist/maven/maven-3/"
            f"{maven_version}/binaries/apache-maven-{maven_version}-bin.tar.gz"
        )

        download_cmd = (
            f"mkdir -p {install_root} && "
            f"(curl -fsSL {url} -o {archive} || wget -qO {archive} {url}) && "
            f"tar -xzf {archive} -C {install_root}"
        )
        download_result = self.orchestrator.execute_command(download_cmd)
        if not download_result.get("success"):
            logger.warning(
                f"Failed to download Maven {maven_version}: {download_result.get('output', '')}"
            )
            return False

        verify_result = self.orchestrator.execute_command(f"test -x {mvn_bin} && echo present")
        if "present" not in verify_result.get("output", ""):
            logger.warning(f"Provisioned Maven binary not found at {mvn_bin}")
            return False

        try:
            EnvOverlayStore(self.orchestrator).register(
                "maven",
                mvn_bin,
                version=maven_version,
                source="project_setup_install",
                path_prepend=[f"{maven_dir}/bin"],
                activate=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to register provisioned Maven env overlay: {exc}")
            return False

        logger.info(
            f"Provisioned and registered Maven {maven_version} to satisfy enforced "
            f"minimum {required_version}"
        )
        return True

    @staticmethod
    def _version_lt(left: str, right: str) -> bool:
        """Return True when version ``left`` is strictly lower than ``right``."""

        def to_tuple(version: str):
            parts = re.findall(r"\d+", version or "")
            return tuple(int(part) for part in parts) if parts else (0,)

        return to_tuple(left) < to_tuple(right)

    def _setup_java_environment(self, java_version: Optional[str] = None):
        """Setup JAVA_HOME environment variable and alternatives for specific Java version."""
        try:
            # Determine which Java installation to use
            if java_version and java_version.isdigit():
                # Look for specific Java version first
                specific_java_cmds = [
                    # Try different possible architectures
                    f"ls -d /usr/lib/jvm/java-{java_version}-openjdk-* 2>/dev/null | head -1",
                    f"find /usr/lib/jvm -name 'java-{java_version}-openjdk*' -type d | head -1",
                ]

                java_home = None
                for cmd in specific_java_cmds:
                    find_java_result = self.orchestrator.execute_command(cmd)
                    if find_java_result["exit_code"] == 0 and find_java_result["output"].strip():
                        java_home = find_java_result["output"].strip()
                        logger.info(f"Found Java {java_version} installation at: {java_home}")
                        break

                if not java_home:
                    logger.warning(
                        f"Could not find Java {java_version} installation, falling back to latest"
                    )
                    find_java_result = self.orchestrator.execute_command(
                        "find /usr/lib/jvm -name 'java-*-openjdk*' -type d | sort -V | tail -1"
                    )
                    if find_java_result["exit_code"] == 0 and find_java_result["output"].strip():
                        java_home = find_java_result["output"].strip()
                        logger.info(f"Found fallback Java installation at: {java_home}")
            else:
                # Find the latest available JDK
                find_java_result = self.orchestrator.execute_command(
                    "find /usr/lib/jvm -name 'java-*-openjdk*' -type d | sort -V | tail -1"
                )
                if find_java_result["exit_code"] == 0 and find_java_result["output"].strip():
                    java_home = find_java_result["output"].strip()
                    logger.info(f"Found Java installation at: {java_home}")
                else:
                    java_home = None

            if not java_home:
                logger.warning("Could not find any Java installation directory")
                return None

            # Set up Java binaries paths
            java_bin = f"{java_home}/bin/java"
            javac_bin = f"{java_home}/bin/javac"

            # Verify binaries exist
            verify_java = self.orchestrator.execute_command(
                f"test -f {java_bin} && test -f {javac_bin} && echo 'verified'"
            )
            if "verified" not in verify_java.get("output", ""):
                logger.warning(f"Java binaries not found at {java_home}")
                return None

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

            # Set up alternatives for java and javac
            alternatives_commands = [
                f"update-alternatives --install /usr/bin/java java {java_bin} 100",
                f"update-alternatives --install /usr/bin/javac javac {javac_bin} 100",
                f"update-alternatives --set java {java_bin}",
                f"update-alternatives --set javac {javac_bin}",
            ]

            for cmd in alternatives_commands:
                result = self.orchestrator.execute_command(cmd)
                if not result["success"]:
                    logger.warning(f"Failed to set alternative: {cmd} - {result.get('output', '')}")
                else:
                    logger.info(f"Successfully executed: {cmd}")

            # Verify the setup
            verify_result = self.orchestrator.execute_command(
                "java -version 2>&1 && echo '---' && javac -version 2>&1"
            )
            if verify_result["exit_code"] == 0:
                logger.info(f"Java environment setup completed successfully")
                logger.info(f"Verification output: {verify_result['output'][:200]}...")
                logger.info(f"Set JAVA_HOME to {java_home}")
                return java_home
            else:
                logger.warning(
                    f"Java environment verification failed: {verify_result.get('output', '')}"
                )
                return None

        except Exception as e:
            logger.warning(f"Failed to setup Java environment: {e}")
            return None

    def _refuse_other_repository(self, repository_url: str) -> Optional[ToolResult]:
        """None when `repository_url` is this run's repository; otherwise the refusal."""

        wanted = repository_identity(self.run_repository_url)
        if wanted is not None and repository_identity(repository_url) == wanted:
            return None
        run_text = str(self.run_repository_url or "").strip().rstrip("/")
        # A local path or file:// URL has no host/path identity: only the
        # run's own text, give or take a trailing slash, is that repository.
        if wanted is None and run_text and str(repository_url).strip().rstrip("/") == run_text:
            return None
        if not run_text:
            error = (
                "Web access is turned off for this run, and this run names no repository "
                "to clone, so clone fetches nothing."
            )
        else:
            error = (
                "Web access is turned off for this run: clone fetches only this run's "
                f"repository, {self.run_repository_url}."
            )
        return ToolResult.completed_failure(
            output="",
            error=error,
            error_code="CLONE_NOT_RUN_REPOSITORY",
            suggestions=["Work with the checkout this run already has under /workspace"],
            metadata={"repository_url": repository_url, "run_repository_url": self.run_repository_url},
        )

    def _handle_clone_error(
        self,
        output: str,
        repository_url: str,
        target_directory: str,
        command: str,
        *,
        requested_ref: Optional[str] = None,
        clone_path: Optional[str] = None,
        working_directory: str = "/workspace",
    ) -> ToolResult:
        """Handle git clone errors with specific suggestions."""

        error_suggestions = []
        documentation_links = []
        error_code = "CLONE_ERROR"

        # CRITICAL FIX: Before treating as error, verify if clone actually succeeded
        # Sometimes git clone outputs warnings but still succeeds
        if "already exists" in output:
            # Check if the target directory contains a valid git repository
            verification_result = self._verify_clone_success(target_directory)
            if verification_result["success"]:
                logger.info(f"✅ Clone succeeded despite 'already exists' warning")
                logger.info(f"✅ Verified git repository at: {target_directory}")

                # The checkout already there is used as it is, in every
                # configuration, and the answer says which commit it is at:
                # the run pin takes its commit from this answer.
                return self._existing_checkout_result(
                    repository_url=repository_url,
                    target_directory=target_directory,
                    clone_path=clone_path or os.path.join(working_directory, target_directory),
                    working_directory=working_directory,
                    requested_ref=requested_ref,
                    verification_details=verification_result["details"],
                )
            else:
                # Actually failed due to directory conflict
                error_code = "DIRECTORY_EXISTS"
                error_suggestions.extend(
                    [
                        f"Observed fact: directory '{target_directory}' already contains conflicting content",
                        "Constraint: the clone target must be absent or an already-compatible checkout",
                    ]
                )

        elif "fatal: repository" in output and "not found" in output:
            error_code = "REPOSITORY_NOT_FOUND"
            error_suggestions.extend(
                [
                    "Observed category: repository was not found",
                    "Relevant constraints: repository identity, existence, visibility, and credentials",
                ]
            )

        elif "fatal: could not read" in output or "Connection refused" in output:
            error_code = "CONNECTION_ERROR"
            error_suggestions.extend(
                [
                    "Observed category: repository transport connection failed",
                    "Relevant constraints: container network, DNS, protocol access, and firewall policy",
                ]
            )

        elif "Permission denied" in output:
            error_code = "PERMISSION_ERROR"
            error_suggestions.extend(
                [
                    "Observed category: permission denied",
                    "Constraint: the clone process requires write access to the target directory",
                ]
            )

        else:
            error_suggestions = [
                "Observed fact: Git returned a non-zero clone result",
                "Relevant constraints: repository URL, credentials, network, target path, and Git capability",
            ]

        return ToolResult.completed_failure(
            output="",
            error=f"Failed to clone repository: {repository_url}",
            error_code=error_code,
            suggestions=error_suggestions,
            documentation_links=documentation_links,
            raw_output=output,
            metadata={
                "repository_url": repository_url,
                "target_directory": target_directory,
                "command": command,
            },
        )

    def _existing_checkout_result(
        self,
        *,
        repository_url: str,
        target_directory: str,
        clone_path: str,
        working_directory: str,
        requested_ref: Optional[str],
        verification_details: str,
    ) -> ToolResult:
        """The checkout that was already in the target directory, used as it is.

        Nothing is fetched, reset, cleaned or checked out: a checkout someone
        else made (the benchmark framework's, at its frozen commit, or one made
        earlier in the run with git itself) stays exactly as it was. The result states which commit it is at, read
        locally, and whether that is the requested ref, so a pinned task can
        tell whether the checkout is the one it asked for.
        """

        resolved_commit = self._resolve_commit(clone_path, working_directory)
        output = f"Repository cloned successfully to {target_directory}\n"
        output += (
            f"The directory {clone_path} already held a checkout of the repository; "
            "it was used as it is (nothing fetched or checked out).\n"
        )
        if resolved_commit:
            output += f"Commit: {resolved_commit}\n"
        metadata: Dict[str, Any] = {
            "repository_url": repository_url,
            "target_directory": target_directory,
            "clone_path": clone_path,
            "verification_details": verification_details,
            "clone_warning": "Directory already existed but clone succeeded",
            "resolved_commit": resolved_commit,
            "existing_checkout": True,
        }
        if requested_ref:
            metadata["ref"] = requested_ref
            ref_matches = ref_names_commit(
                self.orchestrator.execute_command,
                clone_path,
                requested_ref,
                resolved_commit,
                workdir=working_directory,
            )
            metadata["ref_matches"] = ref_matches
            if not ref_matches:
                output += (
                    f"The existing checkout is at {resolved_commit or 'an unreadable commit'}, "
                    f"not at {requested_ref}; it was left as it is.\n"
                )
        return ToolResult.completed_success(output=output, metadata=metadata)

    def _verify_clone_success(self, target_directory: str) -> Dict[str, Any]:
        """
        Verify if a git clone operation actually succeeded by checking the target directory.

        Returns:
            Dict with 'success' (bool) and 'details' (str) keys
        """
        try:
            # CRITICAL FIX: Properly handle path construction for verification
            # The target_directory might be:
            # 1. Just the repo name (e.g., "commons-cli") - relative to working directory
            # 2. An absolute path (e.g., "/workspace/commons-cli")
            # 3. Incorrectly set to working directory itself (e.g., "/workspace")

            if target_directory.startswith("/"):
                # Absolute path - use as is, but check if it's actually the working directory
                if target_directory == "/workspace":
                    # CRITICAL: If target_directory is just "/workspace", this is a bug!
                    # The actual cloned repo should be in a subdirectory
                    # Try to find the actual repository directory
                    logger.warning(
                        f"🐛 BUG DETECTED: target_directory is '{target_directory}' which is the working directory itself"
                    )

                    # Look for git repositories in the workspace
                    find_git_cmd = (
                        "find /workspace -maxdepth 1 -type d -name '.git' -exec dirname {} \\;"
                    )
                    find_result = self.orchestrator.execute_command(find_git_cmd, workdir=None)

                    if find_result.get("success") and find_result.get("output", "").strip():
                        # Found git repositories, use the first one
                        git_dirs = [
                            d.strip()
                            for d in find_result["output"].strip().split("\n")
                            if d.strip()
                        ]
                        if git_dirs:
                            check_path = git_dirs[0]
                            logger.info(
                                f"🔧 AUTOFIX: Found git repository at {check_path}, using as check_path"
                            )
                        else:
                            check_path = target_directory
                    else:
                        # Fallback: Look for any subdirectories that might be the repo
                        find_dirs_cmd = "find /workspace -maxdepth 1 -type d ! -name '.*' ! -name 'workspace' | grep -v '^/workspace$'"
                        dirs_result = self.orchestrator.execute_command(find_dirs_cmd, workdir=None)

                        if dirs_result.get("success") and dirs_result.get("output", "").strip():
                            dirs = [
                                d.strip()
                                for d in dirs_result["output"].strip().split("\n")
                                if d.strip()
                            ]
                            if dirs:
                                # Check if any of these directories contains .git
                                for potential_repo in dirs:
                                    git_test = self.orchestrator.execute_command(
                                        f"test -d '{potential_repo}/.git' && echo 'FOUND'",
                                        workdir=None,
                                    )
                                    if git_test.get("success") and "FOUND" in git_test.get(
                                        "output", ""
                                    ):
                                        check_path = potential_repo
                                        logger.info(
                                            f"🔧 AUTOFIX: Found git repository at {check_path}"
                                        )
                                        break
                                else:
                                    check_path = target_directory
                            else:
                                check_path = target_directory
                        else:
                            check_path = target_directory
                else:
                    check_path = target_directory
            else:
                # Relative path - assume it's relative to /workspace (the standard working directory)
                check_path = f"/workspace/{target_directory}"

            logger.debug(f"🔍 Verifying clone success at path: {check_path}")

            # Check if directory exists and contains .git
            git_check = self.orchestrator.execute_command(
                f"test -d '{check_path}/.git' && echo 'HAS_GIT' || echo 'NO_GIT'", workdir=None
            )

            if git_check.get("success") and "HAS_GIT" in git_check.get("output", ""):
                # Further verify it's a valid git repository
                verify_cmd = (
                    f"cd '{check_path}' && {harness_git_prefix(self.orchestrator)}git status "
                    "2>/dev/null && echo 'VALID_REPO' || echo 'INVALID_REPO'"
                )
                verify_result = self.orchestrator.execute_command(verify_cmd, workdir=None)

                if verify_result.get("success") and "VALID_REPO" in verify_result.get("output", ""):
                    # Get some details about the repository
                    details_cmd = f"cd '{check_path}' && git remote -v | head -1"
                    details_result = self.orchestrator.execute_command(details_cmd, workdir=None)

                    logger.info(f"✅ VERIFICATION SUCCESS: Valid git repository at {check_path}")

                    return {
                        "success": True,
                        "details": f"Valid git repository found at {check_path}. "
                        + (
                            details_result.get("output", "").strip()
                            if details_result.get("success")
                            else ""
                        ),
                    }
                else:
                    logger.warning(
                        f"❌ VERIFICATION FAILED: Directory {check_path} exists but git status failed"
                    )
                    logger.debug(f"Git status output: {verify_result.get('output', 'no output')}")
                    return {
                        "success": False,
                        "details": f"Directory {check_path} exists but is not a valid git repository",
                    }
            else:
                logger.warning(f"❌ VERIFICATION FAILED: No .git directory found at {check_path}")
                logger.debug(f"Git check output: {git_check.get('output', 'no output')}")
                return {
                    "success": False,
                    "details": f"Directory {check_path} does not exist or does not contain .git",
                }

        except Exception as e:
            logger.warning(f"Clone verification failed with exception: {e}")
            return {"success": False, "details": f"Verification failed due to exception: {str(e)}"}

    def _install_dependencies(self, working_directory: str) -> ToolResult:
        """Install dependencies based on detected project type."""

        project_type = self._detect_project_type_in_directory(working_directory)

        if project_type["type"] == "unknown":
            return ToolResult.completed_failure(
                output="",
                error="Cannot install dependencies: Unknown project type",
                suggestions=[
                    "Use detect_project_type action first",
                    "Install dependencies manually using appropriate tools",
                    "Check if the project has build files in the correct location",
                ],
                error_code="UNKNOWN_PROJECT_TYPE",
            )

        # Detect Java version if it's a Java project
        java_version = None
        if project_type["type"] in ["maven", "gradle"]:
            java_version = self._detect_java_version_requirement(working_directory, project_type)

        # Install dependencies based on project type
        try:
            result = self._install_dependencies_for_project_type(
                project_type, working_directory, java_version
            )

            if result["success"]:
                return ToolResult.completed_success(
                    output=f"✅ Dependencies installed successfully for {project_type['type']} project!\n\nInstalled: {result['installed']}",
                    metadata=result,
                )
            else:
                return ToolResult.completed_failure(
                    output="",
                    error=result["error"],
                    suggestions=[
                        "Install dependencies manually using the appropriate tool",
                        "Check if the container has package management tools",
                        "Verify network connectivity for package downloads",
                    ],
                    error_code="DEPENDENCY_INSTALLATION_FAILED",
                    metadata=result,
                )

        except Exception as e:
            raise ToolError(
                message=f"Dependency installation failed: {str(e)}",
                suggestions=[
                    "Try installing dependencies manually",
                    "Check container permissions and network access",
                    "Use the appropriate language-specific tool",
                ],
                error_code="DEPENDENCY_INSTALLATION_ERROR",
            )

    def _analyze_structure(self, working_directory: str) -> ToolResult:
        """Analyze project structure and suggest setup steps."""

        # Get directory structure
        structure_result = self.orchestrator.execute_command(
            f"find {working_directory} -type f -name '*.java' -o -name '*.py' -o -name '*.js' -o -name '*.ts' -o -name '*.go' -o -name '*.rs' | head -20",
            workdir=working_directory,
        )

        # Get project type
        project_type = self._detect_project_type_in_directory(working_directory)

        output = f"📊 Project Structure Analysis\n\n"
        output += f"📁 Working Directory: {working_directory}\n"
        output += f"🔍 Project Type: {project_type['type']}\n\n"

        if structure_result["exit_code"] == 0 and structure_result["output"].strip():
            output += f"📄 Source Files Found:\n"
            for file in structure_result["output"].strip().split("\n"):
                if file.strip():
                    output += f"  • {file.strip()}\n"
        else:
            output += f"📄 No source files found in common locations\n"

        # Suggest setup steps
        output += f"\n📝 Suggested Setup Steps:\n"

        if project_type["type"] == "maven":
            output += f"1. Install Java and Maven: project_setup(action='install_dependencies')\n"
            output += f"2. Compile project: maven(command='compile')\n"
            output += f"3. Run tests: maven(command='test')\n"
            output += f"4. Package application: maven(command='package')\n"
        elif project_type["type"] == "gradle":
            output += f"1. Install Java and Gradle: project_setup(action='install_dependencies')\n"
            output += f"2. Build project: gradle(task='build')\n"
            output += f"3. Run tests: gradle(task='test')\n"
        elif project_type["type"] == "npm":
            output += f"1. Install Node.js and npm: project_setup(action='install_dependencies')\n"
            output += f"2. Install packages: npm(command='install')\n"
            output += f"3. Run build: npm(command='run build')\n"
        elif project_type["type"] == "python":
            output += (
                f"1. Set up the Python environment: project_setup(action='install_dependencies')\n"
            )
            output += f"2. Install packages into ./.venv: build(action='deps')\n"
            output += f"3. Run tests: build(action='test')\n"
        else:
            output += f"1. Examine build files manually\n"
            output += f"2. Use bash tool for custom setup commands\n"
            output += f"3. Check project documentation for setup instructions\n"

        return ToolResult.completed_success(
            output=output,
            metadata={
                "project_type": project_type,
                "working_directory": working_directory,
                "structure_analysis": structure_result["output"],
            },
        )

    def get_usage_example(self) -> str:
        """Get usage examples for project setup tool."""
        return """
Project Setup Tool Usage Examples:

1. Clone a repository (read-only Java version DETECTION; nothing is installed):
   project_setup(action="clone", repository_url="https://github.com/apache/tika.git")
   # Detects the Java requirements and stops; the `project` facade's clone
   # answer adds the survey's java line ("java version to use: 17 ... Builds run
   # on Java 17 until a build on it has failed."). Install another JDK
   # explicitly with project(action='provision', java_version='21').

2. Clone with specific options:
   project_setup(action="clone", repository_url="https://github.com/user/repo.git",
                 target_directory="my-project", ref="v1.2.3")
   # ref may be a branch, tag, release tag, short commit, or full commit hash.
   # branch is still accepted as a legacy alias when ref is absent.

3. Detect project type:
   project_setup(action="detect_project_type")

4. Install dependencies (with Java version detection):
   project_setup(action="install_dependencies")
   # Detects required Java version from pom.xml/build.gradle and installs correct JDK

5. Analyze project structure:
   project_setup(action="analyze_structure")

Java Version Detection Features:
- Maven Enforcer plugin RequireJavaVersion detection (highest priority)
- maven.compiler.release/target/source property analysis  
- Parent POM support for multi-module projects
- Gradle toolchain and compatibility settings
- Automatic update-alternatives configuration
- JAVA_HOME environment setup

Common Workflow:
1. Clone repository (side-effect free)
2. Detect project type and Java version (reported by clone; read-only)
3. Install the toolchain explicitly: project(action='provision', java_version='17')
4. Install dependencies explicitly: build(action='deps')
5. Use language-specific tools (maven, gradle, npm, etc.) with the provisioned environment
"""
