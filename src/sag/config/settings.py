"""Configuration settings for Setup-Agent (SAG)."""

import os
from pathlib import Path
from typing import Dict, Literal, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from .models import LogLevel

# Build verdict policy: the required fraction of EXPECTED compiled classes (source-
# weighted across the ACTIVE reactor modules) that must actually be produced for a
# build to count as a full SUCCESS. A setup is only a success when every active
# module compiles, so the default is 1.0 ("every active module must build"). Modules
# disabled in the build config (profile-gated, commented out, not in the effective
# reactor) are never counted as expected. Still configurable via
# SAG_BUILD_COVERAGE_THRESHOLD to loosen per-run when needed; a partial build (real
# output but below this threshold) is reported as PARTIAL, never SUCCESS.
DEFAULT_BUILD_COVERAGE_THRESHOLD = 1.0

# There is deliberately no test pass-rate or test execution-rate threshold here.
# Spec 2026-08-14 §2 retired both: a project's red tests are not SAG's repair
# duty, and an invented 80% cliff adjudicated claims it could not justify. What
# ran against what was discovered is stated as fact (sag.verdict_rates), and the
# rate is named by the band table — never by a configured cut-off.


_ENV_YES = ("true", "1", "yes", "on")
_ENV_NO = ("false", "0", "no", "off")


def _env_flag(name: str, *, default: bool) -> bool:
    """A yes/no setting from the environment.

    true/1/yes/on or false/0/no/off, in any case; unset or empty keeps the
    default. Any other word is an error naming the variable: a typo must not
    quietly turn web search off or leave adoption off.
    """

    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    word = value.strip().lower()
    if word in _ENV_YES:
        return True
    if word in _ENV_NO:
        return False
    raise ValueError(
        f"{name}={value.strip()!r} is not a yes/no value; use one of "
        + "/".join(_ENV_YES)
        + " or "
        + "/".join(_ENV_NO)
    )


class Config(BaseModel):
    """Main configuration class."""

    # Model configuration - separate thinking and action models
    thinking_model: str = Field(default="gpt-5.4-mini")
    thinking_provider: str = Field(default="openai")
    thinking_temperature: float = Field(default=0.1)
    thinking_max_tokens: int = Field(default=16000)
    reasoning_effort: str = Field(default="medium")  # for o1 models and claude thinking
    thinking_budget_tokens: int = Field(default=10000)  # for claude thinking budget

    # GPT-5 specific parameters
    verbosity: str = Field(default="medium")  # for GPT-5 models
    gpt5_reasoning_effort: str = Field(default="medium")  # for GPT-5 models

    action_model: str = Field(default="gpt-4o")
    action_provider: str = Field(default="openai")
    action_temperature: float = Field(default=0.0)
    action_max_tokens: int = Field(default=2000)

    # API Keys (will be loaded from environment)
    openai_api_key: Optional[str] = Field(default=None)
    anthropic_api_key: Optional[str] = Field(default=None)
    groq_api_key: Optional[str] = Field(default=None)
    azure_api_key: Optional[str] = Field(default=None)

    # Base URLs
    openai_base_url: str = Field(default="https://api.openai.com/v1")
    ollama_base_url: str = Field(default="http://localhost:11434")
    azure_api_base: Optional[str] = Field(default=None)
    azure_api_version: str = Field(default="2023-12-01-preview")

    # Logging configuration
    log_level: LogLevel = Field(default=LogLevel.INFO)
    log_file: Optional[str] = Field(default="logs/sag.log")
    verbose: bool = Field(default=False)  # Enable verbose debugging output
    log_rotation: str = Field(default="50 MB")  # Log file rotation size
    log_retention: str = Field(default="30 days")  # Log file retention period

    # Docker configuration
    docker_base_image: str = Field(default="ubuntu:24.04")
    workspace_path: str = Field(default="/workspace")
    # Opt-in per-container limits. None retains Docker's existing defaults.
    docker_memory_limit_bytes: Optional[int] = Field(default=None, gt=0, strict=True)
    # Docker represents a CPU quota in billionths of a core.
    docker_cpu_limit: Optional[float] = Field(
        default=None, ge=1e-9, allow_inf_nan=False, strict=True
    )
    # Opt-in account for the project's own commands (build, test, install and
    # the bash tool). None keeps every command as root, exactly as before.
    project_user: Optional[str] = Field(default=None, pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    # The `web:` and `url:` targets of the search tool (DuckDuckGo search and
    # a page reader). False removes them from the model's tools and prompt for
    # the whole run: the repo-only benchmark gives no agent a web tool.
    web_search_enabled: bool = True
    # `sag project` works inside the container already named for the project
    # (it must be running) instead of creating one, and never starts, stops,
    # recreates or removes it. False keeps today's "already exists" answer.
    adopt_existing_container: bool = False

    # Agent configuration
    max_iterations: int = Field(default=50)
    code_mode: bool = False
    max_logical_tool_calls: int = Field(default=150, ge=1)
    context_switch_threshold: int = Field(default=20)
    # Experimental scheduler heartbeat: require a fresh reasoning turn after
    # this many actor calls without one.  This is a tunable guard, not part of
    # the executable-plan architecture.
    reasoning_heartbeat_actions: int = Field(default=5, ge=1)
    # Global wall-clock cap for a whole run (seconds); the ReAct loop ends with
    # a clear "global time cap" status once exceeded. <=0 disables the cap.
    max_wall_clock_seconds: int = Field(default=7200)
    # Minimum iterations RESERVED for each not-yet-started phase. No phase has
    # a quota (build may use everything the easy phases saved); the engine
    # force-blocks the current phase only when continuing would starve these
    # floors — guaranteeing the run always reaches report and ends honestly.
    phase_min_floors: Dict[str, int] = Field(
        default_factory=lambda: {"analyze": 4, "build": 10, "test": 12, "report": 8}
    )

    # Dispatch-and-poll execution for long build/test commands: the command
    # runs detached (output to a container log file). If still running when the
    # soft window closes, the tool hands back the log tail + poll instructions
    # instead of killing the process.
    dispatch_soft_timeout_seconds: int = Field(default=900)
    dispatch_poll_interval_seconds: int = Field(default=15)
    # Stall window (spec 2026-08-06): hand off a held dispatch after this many
    # seconds without observable progress (stdout growth or build-tree writes).
    # 0 disables the stall clock — fixed-window behavior only.
    dispatch_stall_seconds: int = Field(default=600)

    # Advisor (spec §3.2). "off" is the ablation switch §3.7.6 requires: it
    # disables the consult AND every mechanical guarantee, degrading the run to
    # Plan-2 behavior. "same-model" consults the action model with a fresh
    # context; any other value is used verbatim as a litellm model name.
    advisor_mode: str = Field(default="same-model")
    # Allow automatic phase-entry reviews without exposing a consult tool.
    advisor_actor_access: bool = True
    # None preserves the provider default used by existing advisor runs.
    advisor_reasoning_effort: Optional[Literal["none", "low", "medium", "high", "xhigh", "max"]] = (
        Field(default=None)
    )
    # Reasoning effort for the executor's tool-carrying calls on a GPT-5 action
    # model. None keeps today's request (temperature and max_tokens, no effort).
    # Set, those calls send this effort instead of temperature and max_tokens,
    # which litellm takes to the provider's Responses API for GPT-5.4 and later.
    action_tool_reasoning_effort: Optional[Literal["none", "low", "medium", "high"]] = Field(
        default=None
    )
    # Hard output cap on one consult. Advice is strategy, not a transcript.
    advisor_max_tokens: int = Field(default=2048)
    # Optional total window for an advisor deployment/alias. The local model
    # catalog supplies a conservative input cap when no override is provided.
    advisor_context_window: Optional[int] = Field(default=65536, ge=1024)
    # Compare extractive and on-demand semantic compression without changing
    # advisor model, triggers, task acceptance, or execution policy.
    advisor_context_compression: Literal["extractive", "semantic"] = "extractive"
    # Candidate selection is independent of capacity compression and triggers.
    # Keep the correctness baseline unchanged until the paired ablation closes.
    advisor_context_selection: Literal["all", "relevant", "brief", "on-demand"] = "all"
    advisor_trigger_policy: Literal["phase-entry", "problems", "adaptive"] = "phase-entry"
    advisor_actor_note: bool = True
    # Resource limits, not success criteria. The final round must return advice.
    advisor_max_read_rounds: int = Field(default=3, ge=0, le=16)
    advisor_read_max_chars: int = Field(default=12000, ge=256, le=100000)
    compact_setup_prompt: bool = False
    # At test-phase entry the harness grades a success claim through the real
    # phase gate; when the gate accepts it green with the pinned task complete,
    # the phase closes without a model turn (round 5, 2026-10-21: -27.6% tokens).
    reuse_verified_test_phase: bool = True
    # The harness checks out the pinned commit and installs the pinned JDK and
    # Maven before the first provision-phase model turn when a task is bound.
    provision_from_task: bool = True
    export_runtime_handoff: bool = False
    # Opt-in M1 candidate. Keep the legacy interface for a one-factor ablation.
    phase_context_policy: Literal["legacy", "retained", "facts", "relevant"] = "legacy"
    phase_handoff_char_budget: int = Field(default=6000, ge=1024)
    advisor_summary_context_window: Optional[int] = Field(default=None, ge=1024)
    # Consults allowed per phase; once exhausted the advisor answers "proceed
    # with your best judgment" and the guarantees go inert (never a dead-lock).
    advisor_phase_cap: int = Field(default=4)

    # Validation / verdict policy
    # Minimum source-weighted compiled-class coverage (fraction, 0-1) for a
    # multi-module build to count as green.
    build_coverage_threshold: float = Field(default=DEFAULT_BUILD_COVERAGE_THRESHOLD)

    @classmethod
    def from_env(cls) -> "Config":
        """Create configuration from environment variables."""
        # Load .env file if it exists
        env_file = Path(".env")
        if env_file.exists():
            load_dotenv(env_file)

        return cls(
            # Thinking model config
            thinking_model=os.getenv("SAG_THINKING_MODEL", "gpt-5.4-mini"),
            thinking_provider=os.getenv("SAG_THINKING_PROVIDER", "openai"),
            thinking_temperature=float(os.getenv("SAG_THINKING_TEMPERATURE", "0.1")),
            thinking_max_tokens=int(os.getenv("SAG_MAX_THINKING_TOKENS", "16000")),
            reasoning_effort=os.getenv("SAG_REASONING_EFFORT", "medium"),
            thinking_budget_tokens=int(os.getenv("SAG_THINKING_BUDGET_TOKENS", "10000")),
            # GPT-5 specific parameters
            verbosity=os.getenv("SAG_VERBOSITY", "medium"),
            gpt5_reasoning_effort=os.getenv("SAG_GPT5_REASONING_EFFORT", "medium"),
            # Action model config
            action_model=os.getenv("SAG_ACTION_MODEL", "gpt-4o"),
            action_provider=os.getenv("SAG_ACTION_PROVIDER", "openai"),
            action_temperature=float(os.getenv("SAG_ACTION_TEMPERATURE", "0.0")),
            action_max_tokens=int(os.getenv("SAG_MAX_ACTION_TOKENS", "10000")),
            # API Keys
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
            groq_api_key=os.getenv("GROQ_API_KEY"),
            azure_api_key=os.getenv("AZURE_API_KEY"),
            # Base URLs
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
            azure_api_base=os.getenv("AZURE_API_BASE"),
            azure_api_version=os.getenv("AZURE_API_VERSION", "2023-12-01-preview"),
            # System config
            log_level=LogLevel(os.getenv("SAG_LOG_LEVEL", "INFO")),
            log_file=os.getenv("SAG_LOG_FILE", "logs/sag.log"),
            verbose=os.getenv("SAG_VERBOSE", "false").lower() in ("true", "1", "yes"),
            log_rotation=os.getenv("SAG_LOG_ROTATION", "50 MB"),
            log_retention=os.getenv("SAG_LOG_RETENTION", "30 days"),
            docker_base_image=os.getenv("SAG_DOCKER_BASE_IMAGE", "ubuntu:24.04"),
            workspace_path=os.getenv("SAG_WORKSPACE_PATH", "/workspace"),
            docker_memory_limit_bytes=(
                int(os.environ["SAG_DOCKER_MEMORY_LIMIT_BYTES"])
                if os.getenv("SAG_DOCKER_MEMORY_LIMIT_BYTES")
                else None
            ),
            docker_cpu_limit=(
                float(os.environ["SAG_DOCKER_CPU_LIMIT"])
                if os.getenv("SAG_DOCKER_CPU_LIMIT")
                else None
            ),
            project_user=os.getenv("SAG_PROJECT_USER") or None,
            web_search_enabled=_env_flag("SAG_WEB_SEARCH_ENABLED", default=True),
            adopt_existing_container=_env_flag("SAG_ADOPT_EXISTING_CONTAINER", default=False),
            max_iterations=int(os.getenv("SAG_MAX_ITERATIONS", "50")),
            code_mode=os.getenv("SAG_CODE_MODE", "false").lower() == "true",
            max_logical_tool_calls=int(os.getenv("SAG_MAX_LOGICAL_TOOL_CALLS", "150")),
            context_switch_threshold=int(os.getenv("SAG_CONTEXT_SWITCH_THRESHOLD", "20")),
            reasoning_heartbeat_actions=int(os.getenv("SAG_REASONING_HEARTBEAT_ACTIONS", "5")),
            max_wall_clock_seconds=int(os.getenv("SAG_MAX_WALL_CLOCK_SECONDS", "7200")),
            dispatch_soft_timeout_seconds=int(
                os.getenv("SAG_DISPATCH_SOFT_TIMEOUT_SECONDS", "900")
            ),
            dispatch_poll_interval_seconds=int(
                os.getenv("SAG_DISPATCH_POLL_INTERVAL_SECONDS", "15")
            ),
            dispatch_stall_seconds=int(os.getenv("SAG_DISPATCH_STALL_SECONDS", "600")),
            advisor_mode=os.getenv("SAG_ADVISOR_MODE", "same-model"),
            advisor_actor_access=os.getenv("SAG_ADVISOR_ACTOR_ACCESS", "true").lower() == "true",
            advisor_reasoning_effort=os.getenv("SAG_ADVISOR_REASONING_EFFORT") or None,
            action_tool_reasoning_effort=os.getenv("SAG_ACTION_TOOL_REASONING_EFFORT") or None,
            advisor_max_tokens=int(os.getenv("SAG_ADVISOR_MAX_TOKENS", "2048")),
            advisor_context_window=os.getenv("SAG_ADVISOR_CONTEXT_WINDOW", "65536") or None,
            advisor_context_compression=os.getenv("SAG_ADVISOR_CONTEXT_COMPRESSION", "extractive"),
            advisor_context_selection=os.getenv("SAG_ADVISOR_CONTEXT_SELECTION", "all"),
            advisor_trigger_policy=os.getenv("SAG_ADVISOR_TRIGGER_POLICY", "phase-entry"),
            advisor_actor_note=os.getenv("SAG_ADVISOR_ACTOR_NOTE", "true").lower() == "true",
            advisor_max_read_rounds=int(os.getenv("SAG_ADVISOR_MAX_READ_ROUNDS", "3")),
            advisor_read_max_chars=int(os.getenv("SAG_ADVISOR_READ_MAX_CHARS", "12000")),
            compact_setup_prompt=os.getenv("SAG_COMPACT_SETUP_PROMPT", "false").lower() == "true",
            export_runtime_handoff=os.getenv("SAG_EXPORT_RUNTIME_HANDOFF", "false").lower() == "true",
            phase_context_policy=os.getenv("SAG_PHASE_CONTEXT_POLICY", "legacy"),
            phase_handoff_char_budget=int(os.getenv("SAG_PHASE_HANDOFF_CHAR_BUDGET", "6000")),
            reuse_verified_test_phase=os.getenv("SAG_REUSE_VERIFIED_TEST_PHASE", "true").lower()
            == "true",
            provision_from_task=os.getenv("SAG_PROVISION_FROM_TASK", "true").lower() == "true",
            advisor_summary_context_window=os.getenv("SAG_ADVISOR_SUMMARY_CONTEXT_WINDOW") or None,
            advisor_phase_cap=int(os.getenv("SAG_ADVISOR_PHASE_CAP", "4")),
            build_coverage_threshold=float(
                os.getenv("SAG_BUILD_COVERAGE_THRESHOLD", str(DEFAULT_BUILD_COVERAGE_THRESHOLD))
            ),
        )

    def get_litellm_model_name(self, model_type: str = "action") -> str:
        """Get the full model name for LiteLLM."""
        if model_type == "thinking":
            provider = self.thinking_provider
            model = self.thinking_model
        else:
            provider = self.action_provider
            model = self.action_model

        # LiteLLM format: provider/model
        if provider == "openai":
            return model  # OpenAI models don't need prefix
        elif provider == "anthropic":
            return f"anthropic/{model}"
        elif provider == "groq":
            return f"groq/{model}"
        elif provider == "ollama":
            return f"ollama/{model}"
        elif provider == "azure":
            return f"azure/{model}"
        else:
            return f"{provider}/{model}"

    def is_gpt5_model(self, model_type: str = "action") -> bool:
        """Check if the specified model is a GPT-5 variant."""
        if model_type == "thinking":
            model = self.thinking_model.lower()
        else:
            model = self.action_model.lower()

        # Only check for actual GPT-5 variants (not GPT-4.1)
        return "gpt5" in model or "gpt-5" in model

    def get_thinking_config(self) -> dict:
        """Get thinking configuration based on provider."""
        if self.thinking_provider == "anthropic":
            if self._uses_anthropic_adaptive_thinking():
                return {"reasoning_effort": self.reasoning_effort}

            effort_mapping = {"low": 1024, "medium": 2048, "high": 4096}
            budget_tokens = effort_mapping.get(self.reasoning_effort, self.thinking_budget_tokens)
            return {"thinking": {"type": "enabled", "budget_tokens": budget_tokens}}
        elif self.thinking_provider == "openai" and "o1" in self.thinking_model:
            # For OpenAI o1 models, use reasoning_effort
            return {"reasoning_effort": self.reasoning_effort}
        elif self.thinking_provider == "openai" and self.is_gpt5_model("thinking"):
            # For OpenAI GPT-5 models, use reasoning_effort only
            return {"reasoning_effort": self.gpt5_reasoning_effort}
        else:
            # For other models, no special thinking config
            return {}

    def _uses_anthropic_adaptive_thinking(self) -> bool:
        """Return True for Anthropic models where LiteLLM maps reasoning_effort."""
        model = self.thinking_model.lower()
        adaptive_markers = (
            "4-6",
            "4.6",
            "4-7",
            "4.7",
            "opus-4-5",
            "opus-4.5",
        )
        return any(marker in model for marker in adaptive_markers)


def effective_phase_floor(floor: int, max_iterations: int) -> int:
    """Scale a floor down for small runs so floors can never exceed the cap.

    Normal-sized runs keep their configured floors verbatim; only tiny runs
    (where the summed floors would eat the whole iteration budget) clamp each
    floor to a fraction of the cap.
    """
    return max(1, min(int(floor), max(2, max_iterations // 10)))


def setup_litellm_environment(config: Config) -> None:
    """Setup environment variables for LiteLLM."""

    # Set API keys for LiteLLM
    if config.openai_api_key:
        os.environ["OPENAI_API_KEY"] = config.openai_api_key
    if config.anthropic_api_key:
        os.environ["ANTHROPIC_API_KEY"] = config.anthropic_api_key
    if config.groq_api_key:
        os.environ["GROQ_API_KEY"] = config.groq_api_key
    if config.azure_api_key:
        os.environ["AZURE_API_KEY"] = config.azure_api_key

    # Set base URLs
    if config.openai_base_url:
        os.environ["OPENAI_API_BASE"] = config.openai_base_url
    if config.azure_api_base:
        os.environ["AZURE_API_BASE"] = config.azure_api_base
        os.environ["AZURE_API_VERSION"] = config.azure_api_version

    # LiteLLM environment configured
