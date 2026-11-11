"""Prompt construction for the native executor loop.

`build_initial_system_prompt` is the ONLY prompt render: it becomes the
`{"role": "system"}` message of every request, and the conversation itself is
rendered from `self.steps` by `native_messages.render_messages`. The flat
per-iteration rebuild (`build_next_prompt`), the THINK/ACTION mode wrapper
(`build_mode_prompt`) and the "stuck thinking" nudge died with the text
protocol in Plan 2 Task 8.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sag.config.prompt_loader import PromptConfig
from sag.tools.base import BaseTool

if TYPE_CHECKING:
    from .phase_handoff import HandoffProjection


#: With web search off, the prompt sentences that offer the web are rewritten
#: to the same sentence without it. Applied to the text loaded from
#: react_engine.yaml, so the bundle (and its hash in the run pin) is the same
#: either way, and with web search on the prompt is byte-for-byte unchanged.
WEB_OFF_PROMPT_REWRITES: tuple[tuple[str, str], ...] = (
    (
        "Search stored output refs, container files, job logs, or the web (target='web:<query>')",
        "Search stored output refs, container files, or job logs",
    ),
    (
        "search supports stored output refs, container files, job logs, and web targets",
        "search supports stored output refs, container files, and job logs",
    ),
)


def _without_web(text: str) -> str:
    for before, after in WEB_OFF_PROMPT_REWRITES:
        text = text.replace(before, after)
    return text


class ReActPromptBuilder:
    """Render the system prompt and the per-phase intro guidance."""

    def __init__(
        self,
        *,
        prompts: PromptConfig,
        context_manager: Any,
        tools: dict[str, BaseTool],
    ):
        self.prompts = prompts
        self.context_manager = context_manager
        self.tools = tools

    def build_initial_system_prompt(
        self,
        *,
        repository_url: str | None,
        repository_ref: str | None = None,
        workflow_mode: str = "setup",
        compact_setup_prompt: bool = False,
    ) -> str:
        """Build the system prompt sent with EVERY native request.

        Names the tools, the phase workflow and the evidence rules; the
        conversation itself (assistant tool calls and their tool results) is
        rendered from `self.steps`, so this text carries no response-format
        protocol."""

        # Get current context info
        context_info = self.context_manager.get_current_context_info()
        parts = []
        is_run_task = workflow_mode == "run_task"

        # Prompt key: initial_system.identity
        parts.append(self.prompts.get("initial_system.identity"))

        # Add repository URL at the very beginning if available
        if repository_url and not is_run_task:
            # Prompt key: initial_system.repository_url_notice
            parts.append(
                self.prompts.format(
                    "initial_system.repository_url_notice",
                    repository_url=repository_url,
                    repository_ref_notice=self._repository_ref_notice(repository_ref),
                )
            )

        if is_run_task:
            # Prompt key: initial_system.run_task_context_management
            parts.append(self.prompts.get("initial_system.run_task_context_management"))
        else:
            # Prompt key: initial_system.context_management
            parts.append(self.prompts.get("initial_system.context_management"))

        # Tool capabilities and parameter enums travel in the native function
        # schemas.  Do not duplicate free-form descriptions or usage examples
        # in the setup prompt: examples such as ``npm install`` and imperative
        # descriptions can silently choose a call or an ordering before the
        # current run has supplied evidence.  The YAML below names only the
        # stable lifecycle surface and factual facade boundaries.

        # Add explicit tool name clarification. The clarification is
        # mode-specific: setup runs teach the phase lifecycle surface (the
        # engine owns phase order; manage_context is not registered there),
        # run-task keeps the legacy manage_context surface.
        if is_run_task:
            # Prompt key: initial_system.run_task_tool_clarification
            parts.append(self.prompts.get("initial_system.run_task_tool_clarification"))
        else:
            # Prompt key: initial_system.tool_clarification
            parts.append(self.prompts.get("initial_system.tool_clarification"))
            # Prompt key: initial_system.intelligent_setup_workflow
            parts.append(self.prompts.get("initial_system.intelligent_setup_workflow"))
            # When to consult the advisor. The three mechanical guarantees are
            # the floor, not the ceiling: this block is what lets the model
            # consult BEFORE a redirect has to make it.
            # Prompt key: initial_system.advisor_guidance
            if "advisor" in self.tools:
                parts.append(self.prompts.get("initial_system.advisor_guidance"))

        context_part = f"""

CURRENT CONTEXT:
Context Type: {context_info.get('context_type', 'unknown')}
Context ID: {context_info.get('context_id', 'unknown')}
"""

        if context_info.get("context_type") == "trunk" and not is_run_task:
            context_part += f"""
Goal: {context_info.get('goal', 'Not specified')}
Progress: {context_info.get('progress', 'Not available')}
Next Task: {context_info.get('next_task', 'No pending tasks')}
"""
        elif context_info.get("context_type") == "branch" and not is_run_task:
            context_part += f"""
Current Task: {context_info.get('task', 'Not specified')}
Current Focus: {context_info.get('focus', 'Not specified')}
"""
        if compact_setup_prompt and not is_run_task:
            context_lines = [
                f"{label}: {context_info[key]}"
                for key, label in (
                    ("goal", "Goal"),
                    ("task", "Current Task"),
                    ("focus", "Current Focus"),
                    ("progress", "Progress"),
                    ("next_task", "Next Task"),
                )
                if context_info.get(key)
                not in (None, "", "unknown", "Not specified", "Not available", "No pending tasks")
            ]
            context_part = "\n".join(["CURRENT CONTEXT:", *context_lines]) if context_lines else ""
        parts.append(context_part.strip())

        if is_run_task:
            # Prompt key: initial_system.run_task_response_format
            parts.append(self.prompts.get("initial_system.run_task_response_format"))
        elif not compact_setup_prompt:
            # Prompt key: initial_system.response_format
            parts.append(self.prompts.get("initial_system.response_format"))

        # Add repository URL reminder if available
        if repository_url and not is_run_task and not compact_setup_prompt:
            # Prompt key: initial_system.repository_url_reminder
            parts.append(
                self.prompts.format(
                    "initial_system.repository_url_reminder",
                    repository_url=repository_url,
                    repository_ref_notice=self._repository_ref_notice(repository_ref),
                )
            )

        if is_run_task:
            # Prompt key: initial_system.run_task_completion_reminder
            parts.append(self.prompts.get("initial_system.run_task_completion_reminder"))
        elif not compact_setup_prompt:
            # Prompt key: initial_system.continuous_cycle_reminder
            parts.append(self.prompts.get("initial_system.continuous_cycle_reminder"))

        prompt = "\n\n".join(part.rstrip() for part in parts if part).rstrip() + "\n"
        return prompt if self._web_access() else _without_web(prompt)

    def _web_access(self) -> bool:
        """Whether this run's search tool offers `web:` and `url:` targets."""

        search = self.tools.get("search") if isinstance(self.tools, dict) else None
        return getattr(search, "web_access", True) is not False

    def _repository_ref_notice(self, repository_ref: str | None) -> str:
        if not repository_ref:
            return ""
        return (
            f"Repository ref: {repository_ref}\n"
            "A valid checkout must resolve exactly this ref; a default-branch checkout "
            "is not equivalent evidence when resolution fails."
        )

    @staticmethod
    def build_phase_intro_guidance(
        *,
        phase_contract: str,
        handoff_projection: "HandoffProjection | None",
    ) -> str:
        """Join the engine-owned contract to a typed, explicitly untrusted digest."""
        contract = str(phase_contract).rstrip()
        if handoff_projection is None:
            return contract
        return f"{contract}\n\n{handoff_projection.to_prompt_text()}"
