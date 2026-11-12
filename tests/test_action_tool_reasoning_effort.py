"""`action_tool_reasoning_effort` sends a reasoning effort on tool-carrying action calls.

Unset, every action request is exactly what it was. Set, a GPT-5 action call that
carries tools sends the effort (litellm takes such a call to the provider's
Responses API) and drops `temperature` and `max_tokens`. The last tests run the
real `litellm.completion` against a local server that answers in the Responses
API shape, so the bridge's request and reply are checked, not assumed.
"""

from __future__ import annotations

import http.server
import json
import threading

import pytest
from pydantic import ValidationError

from sag.agent.control_events import sanitize_config
from sag.agent.model_request_ledger import ModelRequestLedger
from sag.agent.react_llm import ReactLLMClient
from sag.agent.react_types import ReactModelMode
from sag.agent.token_tracker import TokenTracker
from sag.config.models import LogLevel
from sag.config.settings import Config
from sag.tools.base import BaseTool, ToolResult


class EchoTool(BaseTool):
    def __init__(self):
        super().__init__("echo", "Echo a word.")

    def execute(self, word: str) -> ToolResult:
        return ToolResult.completed_success(output=word)


ECHO_SCHEMA = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "Echo a word.",
        "parameters": EchoTool().get_parameter_schema(),
    },
}
MESSAGES = [{"role": "user", "content": "Call echo with ok."}]


def make_config(**overrides):
    values = {
        "thinking_model": "gpt-5.4-mini",
        "thinking_provider": "openai",
        "action_model": "gpt-5.4-mini",
        "action_provider": "openai",
        "log_level": LogLevel.INFO,
    }
    values.update(overrides)
    return Config(**values)


def make_client(config, *, token_tracker=None, request_ledger=None):
    return ReactLLMClient(
        config=config,
        tools={"echo": EchoTool()},
        token_tracker=token_tracker,
        request_ledger=request_ledger,
    )


@pytest.fixture
def function_calling(monkeypatch):
    monkeypatch.setattr("litellm.supports_function_calling", lambda model: True)
    monkeypatch.setattr("litellm.supports_parallel_function_calling", lambda model: True)


def request_params(client, *, include_tools=True):
    capabilities = client.capabilities_for(ReactModelMode.ACTION)
    return client._build_native_request_params(list(MESSAGES), capabilities, include_tools)


# --- the setting -----------------------------------------------------------


def test_the_setting_is_unset_by_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAG_ACTION_TOOL_REASONING_EFFORT", raising=False)

    assert Config().action_tool_reasoning_effort is None
    assert Config.from_env().action_tool_reasoning_effort is None


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high"])
def test_the_environment_sets_the_effort(monkeypatch, tmp_path, effort):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAG_ACTION_TOOL_REASONING_EFFORT", effort)

    assert Config.from_env().action_tool_reasoning_effort == effort


def test_an_empty_environment_value_leaves_it_unset(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAG_ACTION_TOOL_REASONING_EFFORT", "")

    assert Config.from_env().action_tool_reasoning_effort is None


@pytest.mark.parametrize("effort", ["xhigh", "max", "MEDIUM", "fast"])
def test_an_effort_outside_the_four_is_refused(effort):
    with pytest.raises(ValidationError):
        Config(action_tool_reasoning_effort=effort)


@pytest.mark.parametrize("effort", [None, "medium"])
def test_the_recorded_config_shows_the_setting(effort):
    """The run pin's `sanitized_config` is `sanitize_config(config)`."""

    recorded = sanitize_config(Config(action_tool_reasoning_effort=effort))
    assert "action_tool_reasoning_effort" in recorded
    assert recorded["action_tool_reasoning_effort"] == effort


# --- request parameters ----------------------------------------------------


def test_unset_keeps_todays_tool_carrying_gpt5_request_exactly(function_calling):
    client = make_client(make_config())

    params = request_params(client)

    assert list(params.items()) == [
        ("model", "gpt-5.4-mini"),
        ("messages", MESSAGES),
        ("temperature", 0.0),
        ("max_tokens", 2000),
        ("drop_params", True),
        ("tools", [ECHO_SCHEMA]),
        ("tool_choice", "auto"),
    ]


def test_unset_keeps_todays_toolless_gpt5_request_exactly(function_calling):
    client = make_client(make_config())

    params = request_params(client, include_tools=False)

    assert list(params.items()) == [
        ("model", "gpt-5.4-mini"),
        ("messages", MESSAGES),
        ("reasoning_effort", "medium"),
        ("drop_params", True),
    ]


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high"])
def test_set_sends_the_effort_on_a_tool_carrying_gpt5_call(function_calling, effort):
    client = make_client(make_config(action_tool_reasoning_effort=effort))

    params = request_params(client)

    assert params == {
        "model": "gpt-5.4-mini",
        "messages": MESSAGES,
        "reasoning_effort": effort,
        "drop_params": True,
        "tools": [ECHO_SCHEMA],
        "tool_choice": "auto",
    }
    assert "temperature" not in params
    assert "max_tokens" not in params


def test_set_leaves_a_toolless_gpt5_call_unchanged(function_calling):
    unset = request_params(make_client(make_config()), include_tools=False)
    set_ = request_params(
        make_client(make_config(action_tool_reasoning_effort="high", gpt5_reasoning_effort="low")),
        include_tools=False,
    )

    assert set_["reasoning_effort"] == "low"  # the tool-less effort, not the new setting
    assert list(set_.items()) == list({**unset, "reasoning_effort": "low"}.items())


@pytest.mark.parametrize(
    "provider, model",
    [("openai", "gpt-4o-mini"), ("anthropic", "claude-sonnet-4-6"), ("ollama", "qwen3")],
)
def test_set_changes_nothing_for_a_model_that_is_not_gpt5(function_calling, provider, model):
    base = {"action_provider": provider, "action_model": model}

    for include_tools in (True, False):
        unset = request_params(make_client(make_config(**base)), include_tools=include_tools)
        set_ = request_params(
            make_client(make_config(**base, action_tool_reasoning_effort="medium")),
            include_tools=include_tools,
        )
        assert list(set_.items()) == list(unset.items())
        assert "reasoning_effort" not in set_


def test_the_setting_does_not_reach_the_advisor_or_the_summary(monkeypatch, function_calling):
    """The advisor keeps its own effort; the summary call carries no tools."""

    sent = []

    class Reply:
        id = "r"
        model = "gpt-5.4-mini"
        usage = None
        choices = [type("C", (), {"finish_reason": "stop",
                                  "message": type("M", (), {"content": "ok", "tool_calls": None})()})()]

    monkeypatch.setattr("litellm.completion", lambda **params: sent.append(params) or Reply())
    for effort in (None, "medium"):
        client = make_client(make_config(action_tool_reasoning_effort=effort,
                                         advisor_reasoning_effort="high"))
        client.get_advisor_turn(MESSAGES, model="gpt-5.4-mini", max_tokens=2048, tools=[ECHO_SCHEMA])
        client.summarize_advisor_context(MESSAGES, max_tokens=512)

    unset_advisor, unset_summary, set_advisor, set_summary = sent
    assert set_advisor == unset_advisor and set_advisor["reasoning_effort"] == "high"
    assert set_summary == unset_summary


# --- through the real litellm, against a local Responses API server --------


FIRST_REPLY = {
    "id": "resp_turn_1",
    "object": "response",
    "created_at": 1762900000,
    "status": "completed",
    "model": "gpt-5.4-mini-2026-03-17",
    "output": [
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [],
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_echo_1",
            "name": "echo",
            "arguments": "{\"word\": \"ok\"}",
            "status": "completed",
        },
    ],
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
    "reasoning": {"effort": "medium", "summary": None},
    "usage": {
        "input_tokens": 1200,
        "input_tokens_details": {"cached_tokens": 1024},
        "output_tokens": 300,
        "output_tokens_details": {"reasoning_tokens": 256},
        "total_tokens": 1500,
    },
}

SECOND_REPLY = {
    "id": "resp_turn_2",
    "object": "response",
    "created_at": 1762900010,
    "status": "completed",
    "model": "gpt-5.4-mini-2026-03-17",
    "output": [
        {
            "type": "message",
            "id": "msg_2",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "The tool said ok.", "annotations": []}],
        },
    ],
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
    "reasoning": {"effort": "medium", "summary": None},
    "usage": {
        "input_tokens": 1400,
        "input_tokens_details": {"cached_tokens": 1280},
        "output_tokens": 90,
        "output_tokens_details": {"reasoning_tokens": 64},
        "total_tokens": 1490,
    },
}


@pytest.fixture
def responses_server(monkeypatch):
    recorded = []
    replies = [FIRST_REPLY, SECOND_REPLY]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            recorded.append((self.path, json.loads(self.rfile.read(length) or b"{}")))
            if not self.path.endswith("/responses") or not replies:
                self.send_response(500)
                body = b'{"error": {"message": "unexpected request"}}'
            else:
                self.send_response(200)
                body = json.dumps(replies.pop(0)).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    # SAG points litellm at its endpoint through the environment (Config.from_env
    # exports OPENAI_API_BASE; the benchmark harness sets both).
    monkeypatch.setenv("OPENAI_API_BASE", base)
    monkeypatch.setenv("OPENAI_BASE_URL", base)
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    try:
        yield recorded
    finally:
        server.shutdown()
        server.server_close()


def test_a_tool_turn_and_its_follow_up_go_through_the_responses_bridge(
    tmp_path, function_calling, responses_server
):
    tracker = TokenTracker()
    ledger = ModelRequestLedger(tmp_path, "run-responses-bridge")
    client = make_client(
        make_config(action_tool_reasoning_effort="medium"),
        token_tracker=tracker,
        request_ledger=ledger,
    )

    # Turn 1: the model asks for a tool.
    first = client.get_native_turn(list(MESSAGES))

    path, body = responses_server[0]
    assert path == "/v1/responses"
    assert body["reasoning"]["effort"] == "medium"
    assert body["model"] == "gpt-5.4-mini"
    assert [tool["type"] for tool in body["tools"]] == ["function"]
    assert body["tools"][0]["name"] == "echo"
    assert "temperature" not in body
    assert "max_output_tokens" not in body
    assert body.get("stream") in (None, False)

    assert first.text == ""
    assert [(c.id, c.name, c.arguments, c.raw_arguments) for c in first.tool_calls] == [
        ("call_echo_1", "echo", {"word": "ok"}, "{\"word\": \"ok\"}")
    ]

    # Turn 2: the tool result goes back, the model answers in prose.
    second_messages = list(MESSAGES) + [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_echo_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": "{\"word\": \"ok\"}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_echo_1", "content": "ok"},
    ]
    second = client.get_native_turn(second_messages)

    assert len(responses_server) == 2
    path, body = responses_server[1]
    assert path == "/v1/responses"
    assert body["reasoning"]["effort"] == "medium"
    items = body["input"]
    calls = [item for item in items if item.get("type") == "function_call"]
    outputs = [item for item in items if item.get("type") == "function_call_output"]
    assert [(c["call_id"], c["name"], json.loads(c["arguments"])) for c in calls] == [
        ("call_echo_1", "echo", {"word": "ok"})
    ]
    # litellm 1.106.2 sends the tool text as an `input_text` content list.
    def output_text(output):
        if isinstance(output, str):
            return output
        return "".join(part["text"] for part in output if part.get("type") == "input_text")

    assert [(o["call_id"], output_text(o["output"])) for o in outputs] == [("call_echo_1", "ok")]

    assert second.text == "The tool said ok."
    assert second.tool_calls == ()

    # Token accounting: SAG's tracker and request ledger see the canned numbers.
    records = [
        (r["type"], r["prompt_tokens"], r["completion_tokens"], r["total_tokens"],
         r["reasoning_tokens"], r["actual_output_tokens"])
        for r in tracker.token_records
    ]
    assert records == [
        ("executor", 1200, 300, 1500, 256, 44),
        ("executor", 1400, 90, 1490, 64, 26),
    ]
    ledger.close()
    ends = sorted(
        (json.loads(p.read_text()) for p in ledger.directory.glob("*.end.json")),
        key=lambda record: record["response_id"],
    )
    assert [(e["response_id"], e["status"], e["usage"]) for e in ends] == [
        ("resp_turn_1", "returned", {"status": "observed", "input_tokens": 1200,
                                     "output_tokens": 300, "reasoning_tokens": 256,
                                     "source": "litellm_normalized_usage"}),
        ("resp_turn_2", "returned", {"status": "observed", "input_tokens": 1400,
                                     "output_tokens": 90, "reasoning_tokens": 64,
                                     "source": "litellm_normalized_usage"}),
    ]


def test_the_bridged_reply_keeps_cached_tokens_and_a_tool_finish_reason(
    function_calling, responses_server
):
    """SAG's own readers take prompt, completion and reasoning tokens; cached tokens
    and the finish reason stay on the normalized reply for anything that dumps it."""

    replies = []

    class Keep:
        def track_token_usage(self, response, model, step_type):
            replies.append(response)

    client = make_client(make_config(action_tool_reasoning_effort="medium"), token_tracker=Keep())
    client.get_native_turn(list(MESSAGES))

    (response,) = replies
    usage = response.usage
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (1200, 300, 1500)
    assert usage.prompt_tokens_details.cached_tokens == 1024
    assert usage.completion_tokens_details.reasoning_tokens == 256
    assert response.choices[0].finish_reason == "tool_calls"
    assert response.id == "resp_turn_1"
