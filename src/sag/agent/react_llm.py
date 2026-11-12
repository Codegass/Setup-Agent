"""LiteLLM client for the native executor loop.

One request shape: a full OpenAI-normalized `messages` array in,
`NativeTurn(text, tool_calls)` out, tool-call ids preserved. The ReAct-text
protocol (single-user-message requests, the tool_call -> "ACTION:" flattener,
and the JSON salvage heuristics that repaired it) was deleted with the
scheduler in Plan 2 Task 8.
"""

from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from typing import Any, Callable, Optional

import litellm
from loguru import logger

from sag.config import create_verbose_logger
from sag.tools.base import BaseTool

from .react_types import ReactModelCapabilities, ReactModelMode
from .repair_contexts import repair_context_reference_set

# litellm's Responses bridge raises this (as an APIConnectionError) for a completed
# reply whose output holds no message and no tool call, e.g. reasoning only.
_ITEMLESS_BRIDGED_REPLY = "Unknown items in responses API response"


class _ItemlessBridgedReply(Exception):
    """A bridged actor reply came back with nothing SAG can read."""


@dataclass(frozen=True)
class NativeToolCall:
    """One tool call requested by the executor, with its provider id intact.

    The id is what lets a later ``{"role": "tool", "tool_call_id": ...}`` message
    be correlated back to this call, so it is never empty: a synthetic
    ``call_<index>`` stands in when the provider omits one.
    """

    id: str
    name: str
    arguments: dict  # parsed JSON object; {} when unparseable (see raw_arguments)
    raw_arguments: str


@dataclass(frozen=True)
class NativeTurn:
    """One assistant turn: prose plus the tool calls it requested."""

    text: str  # "" when the model emitted no prose
    tool_calls: tuple  # tuple[NativeToolCall, ...]
    model_used: str


class ReactLLMClient:
    """Own model capabilities, LiteLLM request construction, and response normalization."""

    def __init__(
        self,
        *,
        config: Any,
        tools: dict[str, BaseTool],
        token_tracker: Any,
        logger=logger,
        trace_context: Optional[Callable[[], dict[str, Any]]] = None,
        repair_context_provider: Optional[Callable[[], Any]] = None,
        tool_available: Optional[Callable[[str], bool]] = None,
        request_ledger: Any = None,
    ):
        self.config = config
        self.tools = tools
        self.token_tracker = token_tracker
        self.logger = logger
        self.trace_context = trace_context
        self.repair_context_provider = repair_context_provider
        self.tool_available = tool_available
        self.request_ledger = request_ledger
        self.last_advisor_receipt: dict[str, Any] = {}
        self.last_actor_receipt: dict[str, Any] = {}
        self._capability_cache: dict[ReactModelMode, ReactModelCapabilities] = {}
        self._action_tool_effort_checked = False

    def setup(self) -> None:
        """Setup LiteLLM configuration."""
        litellm.cache = None

        if self.config.log_level.value == "DEBUG":
            litellm.set_verbose = True

        for mode in ReactModelMode:
            self._capability_cache[mode] = self._resolve_capabilities(mode)

        action_capabilities = self.capabilities_for(ReactModelMode.ACTION)
        if action_capabilities.supports_function_calling:
            self.logger.info(
                f"Action model {action_capabilities.model} supports "
                f"{action_capabilities.tool_call_format} function calling"
            )
        else:
            self.logger.warning(
                f"Action model {action_capabilities.model} does not support function calling, "
                "falling back to prompt-based approach"
            )
            litellm.add_function_to_prompt = True

        self._check_action_tool_effort()

        if action_capabilities.supports_parallel_function_calling:
            self.logger.info(
                f"Action model {action_capabilities.model} supports parallel function calling"
            )
        else:
            self.logger.info(
                f"Action model {action_capabilities.model} does not support parallel function calling"
            )

        self.logger.info("LiteLLM configured")

    def capabilities_for(self, mode: ReactModelMode) -> ReactModelCapabilities:
        """Resolve model capabilities for a ReAct model mode."""
        if mode not in self._capability_cache:
            self._capability_cache[mode] = self._resolve_capabilities(mode)

        return self._capability_cache[mode]

    def _resolve_capabilities(self, mode: ReactModelMode) -> ReactModelCapabilities:
        """Compute model capabilities for a ReAct model mode."""
        model_type = self._model_type_for(mode)
        model = self.config.get_litellm_model_name(model_type)
        tool_call_format = self._tool_call_format_for_model(model)
        supports_function_calling = (
            False if tool_call_format == "prompt" else self._supports_function_calling(model)
        )
        supports_parallel_function_calling = (
            False
            if tool_call_format == "prompt"
            else self._supports_parallel_function_calling(model)
        )

        return ReactModelCapabilities(
            mode=mode,
            model=model,
            supports_function_calling=supports_function_calling,
            supports_parallel_function_calling=supports_parallel_function_calling,
            tool_call_format=tool_call_format,
        )

    def build_tools_schema(self, mode: ReactModelMode) -> list[dict[str, Any]]:
        """Build function calling schema from tools for the selected mode model."""
        capabilities = self.capabilities_for(mode)
        tools_schema = []

        for tool in self.tools.values():
            if self.tool_available is not None and not self.tool_available(tool.name):
                continue
            schema = tool.get_parameter_schema()
            schema = self._repair_aware_schema(tool.name, schema)

            if capabilities.tool_call_format == "anthropic":
                tool_def = {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": schema,
                }
            else:
                tool_def = {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": schema,
                    },
                }

            tools_schema.append(tool_def)

        return tools_schema

    def _repair_aware_schema(self, tool_name: str, schema: Any) -> dict[str, Any]:
        """Require model-authored repair semantics only on admissible tools.

        The repair context supplies neutral affordances, never a command.  The
        outer tool call remains the ActionIntent's executable body; this
        nested object records the model's own hypothesis and stop rule and is
        stripped before the public tool validates its parameters.
        """

        base = dict(schema or {})
        provider = self.repair_context_provider
        context = provider() if callable(provider) else None
        if context is None:
            return base
        normalized_tool = str(tool_name or "").strip()
        matching = tuple(
            affordance
            for affordance in getattr(context, "allowed_tool_affordances", ())
            if str(getattr(affordance, "tool", "") or "").strip() == normalized_tool
        )
        if len(matching) != 1:
            return base
        affordance = matching[0]
        allowed_refs = sorted(repair_context_reference_set(context, affordance=affordance))
        observation_types = list(getattr(context, "admissible_observation_types", ()) or ())
        action_kinds = list(getattr(affordance, "action_kinds", ()) or ())
        if getattr(affordance, "action_parameter", None) is None:
            action_kinds = [normalized_tool]
        # Keep per-tool schemas small for weak models. The bounded neutral
        # guidance still lists the complete context when a collection is too
        # large to repeat inside every admissible tool definition.
        schema_refs = allowed_refs if len(allowed_refs) <= 16 else []
        schema_observations = observation_types if len(observation_types) <= 16 else []
        schema_action_kinds = action_kinds if len(action_kinds) <= 16 else []
        properties = dict(base.get("properties") or {})
        properties["repair_intent"] = {
            "type": "object",
            "description": (
                "Your reasoning for this evidence-triggered action. The outer tool call is "
                "the executable action; this object contains no command or argv."
            ),
            "properties": {
                "blocking_fact_refs": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "maxLength": 256,
                        **({"enum": schema_refs} if schema_refs else {}),
                    },
                    "minItems": 1,
                    "maxItems": 64,
                },
                "repair_hypothesis": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                },
                "next_action_kind": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 256,
                    **({"enum": schema_action_kinds} if schema_action_kinds else {}),
                },
                "expected_observation": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "maxLength": 256,
                        **({"enum": schema_observations} if schema_observations else {}),
                    },
                    "minItems": 1,
                    "maxItems": 64,
                },
                "stop_condition": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                },
            },
            "required": [
                "blocking_fact_refs",
                "repair_hypothesis",
                "next_action_kind",
                "expected_observation",
                "stop_condition",
            ],
            "additionalProperties": False,
        }
        required = list(base.get("required") or ())
        if "repair_intent" not in required:
            required.append("repair_intent")
        return {**base, "properties": properties, "required": required}

    def get_native_turn(
        self,
        messages: list[dict[str, Any]],
        *,
        include_tools: bool = True,
    ) -> NativeTurn:
        """One native multi-turn executor call: full message history in,
        structured (text, tool_calls) out.

        Nothing is flattened into text and no tool-call id is discarded, so each
        `{"role": "tool", "tool_call_id": ...}` reply can be correlated back to
        the call that produced it (spec §3.1).
        """
        capabilities = self.capabilities_for(ReactModelMode.ACTION)
        params = self._build_native_request_params(messages, capabilities, include_tools)
        try:
            response = self._completion(params, role="actor")
        except _ItemlessBridgedReply:
            # The chat-completions answer to the same model state is an empty
            # message; the loop answers that with its no-tool cue.
            self.logger.warning(
                "Executor reply held no message and no tool call; treating it as an empty turn"
            )
            turn = NativeTurn(text="", tool_calls=(), model_used=capabilities.model)
            self._log_agent_response_length(capabilities.model, turn)
            return turn
        except Exception as exc:
            # Logged, never swallowed: the loop turns a provider failure into a
            # typed abort, which a None return could not express.
            self.logger.error(f"Native executor request failed: {exc}")
            if self.config.verbose:
                self._log_llm_error(exc)
            raise
        self._track_native_usage(response, capabilities.model)
        turn = self._native_turn_from_response(response, capabilities)
        if self.config.verbose:
            self._log_llm_response(capabilities.model, turn.text, response)
        self._log_agent_response_length(capabilities.model, turn)
        return turn

    def get_advisor_response(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
    ) -> str:
        """One fresh-context advisor consult: plain completion text out.

        No tools, independent reasoning config, a hard output cap — the advisor reviews
        the transcript, it does not act. Provider errors propagate: the ONLY
        caller (`ReActEngine.consult_advisor`) turns them into a success-shaped
        "proceed with your best judgment" result, because a broken advisor must
        degrade to Plan-2 behavior rather than abort the run.
        """
        response = self._advisor_response(messages, model=model, max_tokens=max_tokens)
        return getattr(response.choices[0].message, "content", None) or ""

    def get_advisor_turn(self, messages, *, model, max_tokens, tools) -> NativeTurn:
        """A reviewer turn with an explicit, read-only tool allowlist supplied by the harness."""
        response = self._advisor_response(messages, model=model, max_tokens=max_tokens, tools=tools)
        message = response.choices[0].message
        return NativeTurn(
            text=getattr(message, "content", None) or "",
            tool_calls=tuple(self._native_tool_call(call, i) for i, call in enumerate(
                getattr(message, "tool_calls", None) or ())),
            model_used=getattr(response, "model", None) or model,
        )

    def _advisor_response(self, messages, *, model, max_tokens, tools=None):
        params: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "max_tokens": int(max_tokens),
            # Input packing reserves this output budget. Silently dropping
            # its cap would invalidate that budget; unsupported requests use
            # the existing non-blocking advisor fallback instead.
            "drop_params": False,
        }
        effort = getattr(self.config, "advisor_reasoning_effort", None)
        if effort is not None:
            params["reasoning_effort"] = effort
        if tools:
            params["tools"] = tools
            params["tool_choice"] = "auto"
            params["parallel_tool_calls"] = False
        self.last_advisor_receipt = {}
        self._add_ollama_api_base(params, model)
        try:
            response = self._completion(params, role="advisor")
        except Exception as exc:
            self.last_advisor_receipt = {"error_type": type(exc).__name__}
            raise
        # Every retrieval turn is billable, not just the final prose answer.
        self._track_advisor_usage(response, model, request_type=("advisor_review" if tools is not None else "advisor"))
        choice = response.choices[0]
        content = getattr(choice.message, "content", None) or ""
        usage = getattr(response, "usage", None)
        self.last_advisor_receipt = {
            "model": getattr(response, "model", None),
            "response_id": getattr(response, "id", None),
            "finish_reason": getattr(choice, "finish_reason", None),
            "usage": usage.model_dump(mode="json") if hasattr(usage, "model_dump") else usage,
            "content": content,
            **({"tool_calls": [
                {"id": call.id, "name": call.name, "arguments": call.arguments, "raw_arguments": call.raw_arguments}
                for i, raw in enumerate(getattr(choice.message, "tool_calls", None) or ())
                for call in [self._native_tool_call(raw, i)]
            ]} if tools is not None else {}),
        }
        return response

    def summarize_advisor_context(self, messages, *, max_tokens: int) -> dict:
        """Use the executor model without tools; account separately from advice."""
        model = self.config.get_litellm_model_name("action")
        params = {
            "model": model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "drop_params": False,
            "timeout": 90,
            "num_retries": 0,
        }
        if self.config.is_gpt5_model("action"):
            params["reasoning_effort"] = self.config.gpt5_reasoning_effort
        self._add_ollama_api_base(params, model)
        response = self._completion(params, role="summary")
        if self.token_tracker is not None:
            try:
                self.token_tracker.track_token_usage(response, model, "advisor_compression")
            except Exception as exc:
                self.logger.debug(f"Could not track compression token usage: {type(exc).__name__}")
        choice = response.choices[0]
        usage = getattr(response, "usage", None)
        return {
            "model": getattr(response, "model", None),
            "response_id": getattr(response, "id", None),
            "finish_reason": getattr(choice, "finish_reason", None),
            "usage": usage.model_dump(mode="json") if hasattr(usage, "model_dump") else usage,
            "content": getattr(choice.message, "content", None) or "",
        }

    def _completion(self, params, *, role):
        """Account at the harness boundary without changing provider parameters."""
        ledger = self.request_ledger
        request_id = None
        messages_sha256 = hashlib.sha256(json.dumps(
            params.get("messages", []), sort_keys=True, ensure_ascii=False,
            separators=(",", ":"),
        ).encode()).hexdigest()
        trace = self._get_trace_context()
        if ledger is not None:
            try:
                request_id = ledger.begin(
                    role=role,
                    model=params["model"],
                    iteration=getattr(self.token_tracker, "current_iteration", None),
                    request_phase=trace.get("phase"),
                    messages_sha256=messages_sha256,
                )
            except Exception as exc:
                self.logger.warning(f"Request begin accounting unavailable: {type(exc).__name__}")
        if role == "actor":
            self.last_actor_receipt = {
                "request_id": request_id, "messages_sha256": messages_sha256,
                "response_id": None, "status": "pending",
            }
        try:
            response = litellm.completion(**params)
        except Exception as error:
            if role == "actor" and self._is_itemless_bridged_reply(params, error):
                self.last_actor_receipt.update(
                    status="returned", reply="no_message_or_tool_call",
                    error_type=type(error).__name__,
                )
                if ledger is not None:
                    try:
                        ledger.finish(request_id, unreadable=error)
                    except Exception as exc:
                        self.logger.warning(
                            f"Request response accounting unavailable: {type(exc).__name__}"
                        )
                raise _ItemlessBridgedReply() from error
            if role == "actor":
                self.last_actor_receipt.update(status="error", error_type=type(error).__name__)
            if ledger is not None:
                try:
                    ledger.finish(request_id, error=error)
                except Exception as exc:
                    self.logger.warning(
                        f"Request error accounting unavailable: {type(exc).__name__}"
                    )
            raise
        except BaseException as error:
            if role == "actor":
                self.last_actor_receipt.update(status="error", error_type=type(error).__name__)
            if ledger is not None:
                try:
                    ledger.finish(request_id, error=error)
                except Exception as exc:
                    self.logger.warning(
                        f"Request error accounting unavailable: {type(exc).__name__}"
                    )
            raise
        if role == "actor":
            self.last_actor_receipt.update(status="returned", response_id=getattr(response, "id", None))
        if ledger is not None:
            try:
                ledger.finish(request_id, response=response)
            except Exception as exc:
                self.logger.warning(
                    f"Request response accounting unavailable: {type(exc).__name__}"
                )
        return response

    def _track_advisor_usage(self, response: Any, model: str, request_type="advisor") -> None:
        if self.token_tracker is None:
            return

        try:
            self.token_tracker.track_token_usage(response, model, request_type)
        except Exception as exc:  # pragma: no cover - defensive accounting path
            self.logger.debug(f"Could not track advisor token usage: {exc}")

    def _build_native_request_params(
        self,
        messages: list[dict[str, Any]],
        capabilities: ReactModelCapabilities,
        include_tools: bool,
    ) -> dict[str, Any]:
        model_type = self._model_type_for(ReactModelMode.ACTION)
        params: dict[str, Any] = {
            "model": capabilities.model,
            "messages": list(messages),
        }

        tools_schema: list[dict[str, Any]] = []
        if include_tools and capabilities.supports_function_calling:
            tools_schema = self.build_tools_schema(ReactModelMode.ACTION)

        is_gpt5 = self.config.is_gpt5_model(model_type)
        use_traditional_tool_params = is_gpt5 and bool(tools_schema)
        tool_effort = getattr(self.config, "action_tool_reasoning_effort", None)

        if use_traditional_tool_params and tool_effort is not None:
            # litellm sends a GPT-5.4+ call with function tools and an effort to
            # the Responses API. No max_tokens: the reasoning would spend it.
            self._check_action_tool_effort()
            params["reasoning_effort"] = tool_effort
            params["drop_params"] = True
            # The Responses API documents strict as on by default; SAG's schemas
            # have optional parameters, so say non-strict instead of sending null.
            tools_schema = [_non_strict(tool) for tool in tools_schema]
        elif is_gpt5 and not use_traditional_tool_params:
            params["reasoning_effort"] = self.config.gpt5_reasoning_effort
            params["drop_params"] = True
        else:
            params["temperature"] = self._temperature_for(ReactModelMode.ACTION)
            params["max_tokens"] = self._max_tokens_for(ReactModelMode.ACTION)
            if use_traditional_tool_params:
                params["drop_params"] = True

        self._add_ollama_api_base(params, capabilities.model)

        if tools_schema:
            params["tools"] = tools_schema
            params["tool_choice"] = (
                {"type": "auto"} if capabilities.tool_call_format == "anthropic" else "auto"
            )

        return params

    def _check_action_tool_effort(self) -> None:
        """Refuse an effort litellm would silently drop from a tool-carrying call.

        With drop_params, litellm removes an effort the model's map row does not
        allow (gpt-5 with none, gpt-5-chat-latest with any), which would leave
        neither today's request nor the requested one.
        """
        effort = getattr(self.config, "action_tool_reasoning_effort", None)
        if self._action_tool_effort_checked or effort is None:
            return
        if not self.config.is_gpt5_model(self._model_type_for(ReactModelMode.ACTION)):
            self._action_tool_effort_checked = True
            return
        from litellm.utils import get_optional_params

        model = self.config.get_litellm_model_name("action")
        bare_model, provider, _, _ = litellm.get_llm_provider(model)
        probe_tool = {
            "type": "function",
            "function": {"name": "probe", "parameters": {"type": "object", "properties": {}}},
        }
        kept = get_optional_params(
            model=bare_model,
            custom_llm_provider=provider,
            reasoning_effort=effort,
            tools=[probe_tool],
            drop_params=True,
        ).get("reasoning_effort")
        if kept != effort:
            raise ValueError(
                f"SAG_ACTION_TOOL_REASONING_EFFORT={effort!r} cannot take effect for action "
                f"model {model}: litellm would drop that effort from its tool-carrying calls. "
                "Choose an effort the model supports or leave the setting unset."
            )
        self._action_tool_effort_checked = True

    @staticmethod
    def _is_itemless_bridged_reply(params: dict[str, Any], error: Exception) -> bool:
        return (
            "reasoning_effort" in params
            and bool(params.get("tools"))
            and _ITEMLESS_BRIDGED_REPLY in str(error)
        )

    def _track_native_usage(self, response: Any, model: str) -> None:
        if self.token_tracker is None:
            return

        try:
            self.token_tracker.track_token_usage(response, model, "executor")
        except Exception as exc:  # pragma: no cover - defensive accounting path
            self.logger.debug(f"Could not track executor token usage: {exc}")

    def _native_turn_from_response(
        self,
        response: Any,
        capabilities: ReactModelCapabilities,
    ) -> NativeTurn:
        message = response.choices[0].message
        raw_calls = getattr(message, "tool_calls", None) or ()

        return NativeTurn(
            text=getattr(message, "content", None) or "",
            tool_calls=tuple(
                self._native_tool_call(raw_call, index) for index, raw_call in enumerate(raw_calls)
            ),
            model_used=getattr(response, "model", None) or capabilities.model,
        )

    def _native_tool_call(self, raw_call: Any, index: int) -> NativeToolCall:
        """Read one wire tool call. litellm normalizes both providers to the
        OpenAI `function` shape; the anthropic-native `name`/`input` pair is
        still accepted as a fallback."""
        function = self._get_tool_call_value(raw_call, "function")
        if function is None:
            name = self._get_tool_call_value(raw_call, "name")
            arguments = self._get_tool_call_value(raw_call, "input")
        else:
            name = self._get_tool_call_value(function, "name")
            arguments = self._get_tool_call_value(function, "arguments")

        name = name if isinstance(name, str) else ""
        if name.startswith("functions."):
            name = name[len("functions.") :]

        parsed_arguments, raw_arguments = self._normalize_tool_arguments(arguments)

        return NativeToolCall(
            id=self._get_tool_call_value(raw_call, "id") or f"call_{index}",
            name=name,
            arguments=parsed_arguments,
            raw_arguments=raw_arguments,
        )

    def _normalize_tool_arguments(self, arguments: Any) -> tuple[dict[str, Any], str]:
        """Return the parsed argument object plus the exact wire text.

        Never raises: a malformed call still has to round-trip so the paired
        tool reply can quote back what the model actually sent.
        """
        if isinstance(arguments, dict):
            return arguments, json.dumps(arguments)
        if not isinstance(arguments, str):
            return {}, ""

        try:
            parsed = json.loads(arguments) if arguments else {}
        except (ValueError, TypeError):
            self.logger.warning(f"Failed to parse tool call arguments: {arguments}")
            return {}, arguments

        return (parsed if isinstance(parsed, dict) else {}), arguments

    def _model_type_for(self, mode: ReactModelMode) -> str:
        return "thinking" if mode == ReactModelMode.THINKING else "action"

    def _get_trace_context(self) -> dict[str, Any]:
        if self.trace_context is None:
            return {}

        try:
            return self.trace_context() or {}
        except Exception as exc:  # pragma: no cover - defensive observability path
            self.logger.debug(f"Could not read LLM trace context: {exc}")
            return {}

    def _log_agent_response_length(self, model: str, turn: NativeTurn) -> None:
        agent_logger = self._get_trace_context().get("agent_logger")
        if agent_logger is None:
            return

        call_count = len(turn.tool_calls)
        if call_count:
            names = ", ".join(call.name or "unknown" for call in turn.tool_calls)
            if turn.text:
                summary = (
                    f"{len(turn.text)} text chars, {call_count} "
                    f"tool call{'s' if call_count != 1 else ''} [{names}]"
                )
            else:
                summary = (
                    f"tool-only, {call_count} "
                    f"tool call{'s' if call_count != 1 else ''} [{names}]"
                )
        else:
            summary = f"{len(turn.text)} text chars, no tool calls"
        agent_logger.info(f"LLM Response from {model}: {summary}")

    def _supports_function_calling(self, model: str) -> bool:
        try:
            return bool(litellm.supports_function_calling(model))
        except Exception as exc:  # pragma: no cover - defensive LiteLLM compatibility
            self.logger.debug(f"Could not check function calling support for {model}: {exc}")
            return False

    def _supports_parallel_function_calling(self, model: str) -> bool:
        try:
            return bool(litellm.supports_parallel_function_calling(model))
        except Exception as exc:  # pragma: no cover - defensive LiteLLM compatibility
            self.logger.debug(
                f"Could not check parallel function calling support for {model}: {exc}"
            )
            return False

    def _tool_call_format_for_model(self, model: str) -> str:
        model_lower = model.lower()
        if "anthropic/" in model_lower or "claude" in model_lower:
            return "anthropic"
        if (
            model_lower.startswith("openai/")
            or model_lower.startswith("azure/")
            or model_lower.startswith("deepseek/")
            or model_lower.startswith("ollama/")
            or model_lower.startswith("ollama_chat/")
            or model_lower.startswith("groq/")
            or "gpt" in model_lower
            or "o1" in model_lower
            or "o4" in model_lower
        ):
            return "openai"
        return "prompt"

    def _temperature_for(self, mode: ReactModelMode) -> float:
        model_type = self._model_type_for(mode)
        model_name = getattr(self.config, f"{model_type}_model").lower()
        if "o4" in model_name or "o1" in model_name:
            return 1.0
        return (
            self.config.thinking_temperature
            if mode == ReactModelMode.THINKING
            else self.config.action_temperature
        )

    def _max_tokens_for(self, mode: ReactModelMode) -> int:
        return (
            self.config.thinking_max_tokens
            if mode == ReactModelMode.THINKING
            else self.config.action_max_tokens
        )

    def _add_ollama_api_base(self, params: dict[str, Any], model: str) -> None:
        if model.startswith(("ollama/", "ollama_chat/")) and self.config.ollama_base_url:
            params["api_base"] = self.config.ollama_base_url

    def _get_tool_call_value(self, value: Any, key: str) -> Any:
        if isinstance(value, dict):
            return value.get(key)
        return getattr(value, key, None)

    def _log_llm_response(self, model: str, content: str, response: Any) -> None:
        verbose_logger = create_verbose_logger("react_llm")
        trace_context = self._get_trace_context()
        usage_info = {}
        if hasattr(response, "usage") and response.usage:
            usage_info = {
                "prompt_tokens": getattr(response.usage, "prompt_tokens", 0),
                "completion_tokens": getattr(response.usage, "completion_tokens", 0),
                "total_tokens": getattr(response.usage, "total_tokens", 0),
            }

        log_entry = {
            "event": "llm_response",
            "model": model,
            "iteration": trace_context.get("iteration"),
            "response_length": len(content),
            "full_response": content,
            "usage": usage_info,
            "timestamp": trace_context.get("timestamp"),
        }

        verbose_logger.info(f"LLM RESPONSE: {json.dumps(log_entry, indent=2)}")

    def _log_llm_error(self, error: Exception) -> None:
        verbose_logger = create_verbose_logger("react_llm")
        trace_context = self._get_trace_context()
        error_entry = {
            "event": "llm_error",
            "iteration": trace_context.get("iteration"),
            "error_type": type(error).__name__,
            "error_message": str(error),
            "timestamp": trace_context.get("timestamp"),
        }
        verbose_logger.error(f"LLM ERROR: {json.dumps(error_entry, indent=2)}")


def _non_strict(tool: dict[str, Any]) -> dict[str, Any]:
    function = tool.get("function")
    if tool.get("type") != "function" or not isinstance(function, dict):
        return tool
    return {**tool, "function": {**function, "strict": False}}
