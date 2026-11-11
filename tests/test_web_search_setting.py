"""`web_search_enabled` turns SAG's web search and page reading off for a run.

In the repo-only benchmark no agent has a web tool. SAG's only web tool is the
`web:` and `url:` targets of `search`, backed by `WebSearchTool` (DuckDuckGo
and a page reader). With the setting off, the model is not told about them
anywhere (tool description, parameter help, suggestions, system prompt,
unknown-tool feedback) and a call that names them anyway is refused without
an HTTP request. With the setting on, nothing changes.
"""

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from sag.agent.control_events import sanitize_config
from sag.agent.react_prompt_builder import ReActPromptBuilder
from sag.config.prompt_loader import load_react_engine_prompts
from sag.config.settings import Config
from sag.tools.search_tool import SearchTool

# What the model could read as "you can reach the web from here". The target
# prefixes are matched as written (the prompt's "Repository URL:" line names
# the repository being set up, not a way to read pages).
WEB_WORDING = re.compile(
    r"web:|url:|(?i:\bweb\b|web search|https URL|documentation/release page|read a page)"
)

# Pinned from the code before the setting existed: with the setting on the
# model must receive exactly these bytes.
SEARCH_DESCRIPTION_SHA256 = "63dea7027d57a4d60a234023bc4dab82b2fa5ba78f73672f93d4ca7d04e808e3"
SEARCH_PARAMETERS_SHA256 = "0fe2de54df21a77fc8c59081489cef527176b80b1caca8cf23fe9d75a18930bb"


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parameters_json(tool):
    return json.dumps(tool.get_parameter_schema(), sort_keys=True)


class ForbiddenWebBackend:
    """A web backend that fails the test if anything reaches it."""

    def __init__(self):
        self.calls = []

    def execute(self, **kwargs):
        self.calls.append(("execute", kwargs))
        raise AssertionError("the web backend was called with web access turned off")

    def read_url(self, url):
        self.calls.append(("read_url", url))
        raise AssertionError("the page reader was called with web access turned off")


@pytest.fixture
def no_http(monkeypatch):
    """Any HTTP request through `requests` fails the test."""

    import requests

    def refuse(*args, **kwargs):
        raise AssertionError(f"an HTTP request was made: {args!r}")

    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)


# --- the setting -----------------------------------------------------------


def test_web_search_is_on_by_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAG_WEB_SEARCH_ENABLED", raising=False)

    assert Config().web_search_enabled is True
    assert Config.from_env().web_search_enabled is True


@pytest.mark.parametrize("value", ["false", "False", "0", "no"])
def test_the_environment_turns_web_search_off(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAG_WEB_SEARCH_ENABLED", value)

    assert Config.from_env().web_search_enabled is False


@pytest.mark.parametrize("value", ["true", "1", "yes"])
def test_the_environment_can_state_web_search_on(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAG_WEB_SEARCH_ENABLED", value)

    assert Config.from_env().web_search_enabled is True


@pytest.mark.parametrize("enabled", [True, False])
def test_the_recorded_config_shows_the_setting(enabled):
    """The run pin's `sanitized_config` is `sanitize_config(config)`."""

    assert sanitize_config(Config(web_search_enabled=enabled))["web_search_enabled"] is enabled


# --- the search tool -------------------------------------------------------


def test_with_web_access_on_the_search_tool_is_byte_for_byte_unchanged():
    tool = SearchTool(None, web_search=ForbiddenWebBackend())

    assert _sha256(tool.description) == SEARCH_DESCRIPTION_SHA256
    assert _sha256(_parameters_json(tool)) == SEARCH_PARAMETERS_SHA256
    # The default of the new argument is "on": callers that never pass it
    # build the same tool as before.
    default = SearchTool(None)
    assert default.description == tool.description
    assert _parameters_json(default) == _parameters_json(tool)


def test_with_web_access_off_the_search_tool_says_nothing_about_the_web():
    tool = SearchTool(None, web_search=None, web_access=False)

    assert WEB_WORDING.findall(tool.description) == []
    assert WEB_WORDING.findall(_parameters_json(tool)) == []
    # The rest of the surface is still there.
    for target in ("file:", "name:", "job:", "ref id"):
        assert target in tool.description


def test_with_web_access_off_unknown_target_suggestions_do_not_point_at_the_web():
    tool = SearchTool(None, web_access=False)

    result = tool.execute(target="somewhere-else")

    assert not result.succeeded
    assert result.suggestions
    assert WEB_WORDING.findall(" ".join(result.suggestions)) == []
    assert WEB_WORDING.findall(result.output) == []


def test_with_web_access_on_unknown_target_suggestions_are_unchanged():
    tool = SearchTool(None, web_search=ForbiddenWebBackend())

    result = tool.execute(target="somewhere-else")

    assert result.suggestions[-1] == "Use 'web:<query>' for a web search"


@pytest.mark.parametrize(
    "target",
    ["web:maven surefire fork count", "url:https://maven.apache.org/surefire/"],
)
def test_with_web_access_off_web_and_url_calls_are_refused_without_a_request(no_http, target):
    backend = ForbiddenWebBackend()
    tool = SearchTool(None, web_search=backend, web_access=False)

    result = tool.execute(target=target)

    assert not result.succeeded
    assert result.error_code == "WEB_ACCESS_OFF"
    assert "web access is turned off for this run" in result.error.lower()
    assert backend.calls == []
    # No retry advice that leads back to the web.
    assert not any("web:" in s or "url:" in s for s in result.suggestions)


def test_with_web_access_off_the_refusal_comes_through_the_tool_entry_point(no_http):
    """`safe_execute` is what the engine calls; it must refuse the same way."""

    backend = ForbiddenWebBackend()
    tool = SearchTool(None, web_search=backend, web_access=False)

    result = tool.safe_execute(target="web:anything")

    assert result.error_code == "WEB_ACCESS_OFF"
    assert backend.calls == []


# --- what the agent registers ----------------------------------------------


def _registration_agent(web_search_enabled):
    from sag.agent.agent import SetupAgent
    from sag.agent.phase_machine import PhaseMachine

    agent = object.__new__(SetupAgent)
    agent.config = SimpleNamespace(
        workspace_path="/workspace",
        build_coverage_threshold=0.75,
        web_search_enabled=web_search_enabled,
    )
    agent.orchestrator = SimpleNamespace(
        project_name="demo",
        execute_command=lambda command, **kwargs: {"exit_code": 0, "output": ""},
    )
    agent.context_manager = SimpleNamespace(contexts_dir=Path("/workspace/.setup_agent/contexts"))
    agent.phase_machine = PhaseMachine()
    agent.context_journal = None
    agent.project_name = "demo"
    agent.control_event_sink = None
    return agent


def _search(tools):
    return next(tool for tool in tools if tool.name == "search")


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
def test_with_the_setting_off_the_agent_builds_search_without_a_web_backend(workflow):
    agent = _registration_agent(False)
    if workflow == "run_task":
        agent.phase_machine = None

    search = _search(agent._initialize_tools(workflow_mode=workflow))

    assert search.web_search is None
    assert search.web_access is False


def test_with_the_setting_on_the_agent_builds_search_with_the_web_backend():
    from sag.tools.internal.web_search import WebSearchTool

    search = _search(_registration_agent(True)._initialize_tools(workflow_mode="setup"))

    assert isinstance(search.web_search, WebSearchTool)
    assert search.web_access is True


def _model_tool_list(tools):
    """Names, descriptions and parameter schemas: what the model receives."""

    return json.dumps(
        [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.get_parameter_schema(),
            }
            for tool in tools
        ],
        sort_keys=True,
    )


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
def test_with_the_setting_off_the_whole_tool_list_has_no_web_wording(workflow):
    agent = _registration_agent(False)
    if workflow == "run_task":
        agent.phase_machine = None

    listing = _model_tool_list(agent._initialize_tools(workflow_mode=workflow))

    assert WEB_WORDING.findall(listing) == []


# --- the system prompt -----------------------------------------------------


class _ContextManager:
    def get_current_context_info(self):
        return {"context_type": "trunk", "context_id": "trunk"}

    def load_trunk_context(self):
        return None


def _prompt(tools, workflow_mode, compact=False):
    builder = ReActPromptBuilder(
        prompts=load_react_engine_prompts(),
        context_manager=_ContextManager(),
        tools=tools,
    )
    return builder.build_initial_system_prompt(
        repository_url="https://github.com/apache/commons-cli.git",
        repository_ref="abc123",
        workflow_mode=workflow_mode,
        compact_setup_prompt=compact,
    )


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
@pytest.mark.parametrize("compact", [False, True])
def test_with_web_access_off_the_system_prompt_has_no_web_wording(workflow, compact):
    tools = {"search": SearchTool(None, web_access=False)}

    prompt = _prompt(tools, workflow, compact)

    assert WEB_WORDING.findall(prompt) == []
    assert "search" in prompt


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
@pytest.mark.parametrize("compact", [False, True])
def test_with_web_access_on_the_system_prompt_is_unchanged(workflow, compact):
    with_search = _prompt({"search": SearchTool(None, web_search=ForbiddenWebBackend())}, workflow, compact)

    assert with_search == _prompt({}, workflow, compact)
    assert "target='web:<query>'" in with_search


def test_every_prompt_rewrite_still_finds_its_text():
    """A rewrite whose source text was edited away would silently stop working."""

    from sag.agent.react_prompt_builder import WEB_OFF_PROMPT_REWRITES

    yaml_text = json.dumps(load_react_engine_prompts().canonical_payload)
    for before, after in WEB_OFF_PROMPT_REWRITES:
        assert json.dumps(before)[1:-1] in yaml_text
        assert WEB_WORDING.findall(after) == []


# --- unknown-tool feedback -------------------------------------------------


def _unknown_tool_feedback(search_tool):
    from sag.agent.tool_orchestration import ToolOrchestrator

    orchestration = object.__new__(ToolOrchestrator)
    orchestration.tools = {"search": search_tool, "bash": SimpleNamespace(name="bash")}
    return orchestration._generate_unknown_tool_feedback("web_fetch")


def test_with_web_access_off_unknown_tool_feedback_does_not_offer_the_web():
    feedback = _unknown_tool_feedback(SearchTool(None, web_access=False))

    assert "search" in feedback
    assert WEB_WORDING.findall(feedback) == []


def test_with_web_access_on_unknown_tool_feedback_is_unchanged():
    feedback = _unknown_tool_feedback(SearchTool(None, web_search=ForbiddenWebBackend()))

    assert "search: Search stored outputs, container files, job logs, or the web" in feedback


# --- what the engine actually sends ----------------------------------------

# Pinned from main (af7ade5b) for the prompt the engine builds with these
# coordinates: with the setting on the model must receive exactly these bytes.
SYSTEM_PROMPT_SHA256 = {
    ("setup", False): "3477b142e2e8ab96b1869247cf3cc3998354c0368c6beee6d425a63709a50286",
    ("setup", True): "1c9512ba91cdace9669336a8b4e0448a0fd554e68a9d4889a157b4b663a1238d",
    ("run_task", False): "51c1f3f5b8d128cdb3f88e78326c035e267f1b02ab00e526793a51f727bad003",
    ("run_task", True): "51c1f3f5b8d128cdb3f88e78326c035e267f1b02ab00e526793a51f727bad003",
}


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
@pytest.mark.parametrize("compact", [False, True])
def test_with_web_access_on_the_system_prompt_is_main_byte_for_byte(workflow, compact):
    prompt = _prompt({"search": SearchTool(None, web_search=ForbiddenWebBackend())}, workflow, compact)

    assert _sha256(prompt) == SYSTEM_PROMPT_SHA256[(workflow, compact)]


class _EngineContextManager(_ContextManager):
    contexts_dir = "/workspace/.setup_agent/contexts"
    orchestrator = None


def _engine_for(monkeypatch, workflow, *, web_search_enabled, code_mode=True):
    """The engine a run builds: the agent's own tools from a real Config."""

    import sag.config as config_module
    from sag.agent.react_engine import ReActEngine
    from sag.agent.react_llm import ReactLLMClient

    config = Config(web_search_enabled=web_search_enabled, code_mode=code_mode)
    monkeypatch.setattr(config_module, "_config", config)
    monkeypatch.setattr(ReactLLMClient, "setup", lambda self: None)
    agent = _registration_agent(web_search_enabled)
    agent.config = config
    if workflow == "run_task":
        agent.phase_machine = None
    tools = agent._initialize_tools(workflow_mode=workflow)
    engine = ReActEngine(
        _EngineContextManager(),
        tools,
        repository_url="https://github.com/apache/commons-cli.git",
        repository_ref="abc123",
    )
    return agent, engine


@pytest.mark.parametrize("workflow", ["setup", "run_task"])
@pytest.mark.parametrize("tool_call_format", ["anthropic", "openai"])
def test_with_the_setting_off_the_engine_tool_schema_has_no_web_wording(
    monkeypatch, workflow, tool_call_format
):
    from sag.agent.react_types import ReactModelCapabilities, ReactModelMode

    _agent, engine = _engine_for(monkeypatch, workflow, web_search_enabled=False)
    monkeypatch.setattr(
        engine.llm_client,
        "capabilities_for",
        lambda mode: ReactModelCapabilities(
            mode=mode,
            model="test-model",
            supports_function_calling=True,
            supports_parallel_function_calling=False,
            tool_call_format=tool_call_format,
        ),
    )

    schema = engine.llm_client.build_tools_schema(ReactModelMode.ACTION)

    names = {entry.get("name") or entry["function"]["name"] for entry in schema}
    assert {"search", "project", "bash", "code"} <= names
    assert WEB_WORDING.findall(json.dumps(schema, sort_keys=True)) == []


def _setup_kickoff(agent, project_name, goal):
    """The kickoff text `_run_unified_setup` hands the engine, captured as it is sent."""

    from rich.console import Console
    import io

    sent = []
    engine = SimpleNamespace(
        run_setup_loop=lambda initial_prompt, max_iterations: sent.append(initial_prompt)
    )
    caller = SimpleNamespace(
        react_engine=engine, console=Console(file=io.StringIO()), max_iterations=1
    )
    from sag.agent.agent import SetupAgent

    try:
        SetupAgent._run_unified_setup(caller, "https://example.test/x.git", project_name, goal)
    except Exception:
        pass  # whatever follows the loop needs a real agent; the kickoff was sent
    assert len(sent) == 1
    return sent[0]


@pytest.mark.parametrize("compact", [False, True])
def test_with_the_setting_off_the_engine_system_message_has_no_web_wording(monkeypatch, compact):
    """The base prompt, the kickoff text and the phase additions the engine sends."""

    from sag.agent import project_execution_plan

    for workflow in ("setup", "run_task"):
        agent, engine = _engine_for(monkeypatch, workflow, web_search_enabled=False)
        base = engine.prompt_builder.build_initial_system_prompt(
            repository_url=engine.repository_url,
            repository_ref=engine.repository_ref,
            workflow_mode=workflow,
            compact_setup_prompt=compact,
        )
        if workflow == "setup":
            kickoff = _setup_kickoff(
                agent, "commons-cli", "Setup and configure the commons-cli project to be runnable"
            )
        else:
            kickoff = agent._build_run_task_prompt("commons-cli", "run the unit tests")
        system = base + "\n\n" + kickoff
        assert WEB_WORDING.findall(system) == [], workflow

    # The setup engine's per-phase additions: the sealed-evidence notice and
    # the wrapper around the model's own Analyze plan.
    _agent, engine = _engine_for(monkeypatch, "setup", web_search_enabled=False)
    engine.phase_machine = SimpleNamespace(current_phase="build")
    monkeypatch.setattr(engine, "_evidence_is_sealed", lambda: True)
    monkeypatch.setattr(engine, "_read_sealed_execution_plan", lambda: object())
    monkeypatch.setattr(project_execution_plan, "render_plan_system_prompt", lambda artifact: "PLAN")

    added = engine._system_prompt_for_current_phase("BASE")

    assert "PLAN" in added and "EVIDENCE SEALED" in added
    assert WEB_WORDING.findall(added) == []


def test_with_the_setting_off_the_engine_prompt_builder_sees_the_tool_without_the_web(monkeypatch):
    _agent, engine = _engine_for(monkeypatch, "setup", web_search_enabled=False)

    assert engine.prompt_builder._web_access() is False
    _agent, engine = _engine_for(monkeypatch, "setup", web_search_enabled=True)
    assert engine.prompt_builder._web_access() is True


def test_with_web_access_off_the_legacy_web_search_name_is_refused_without_a_request(no_http):
    """`web_search(query=...)` maps to `search(target='web:...')` and is refused."""

    from sag.agent.tool_orchestration import ToolCall, ToolOrchestrator

    backend = ForbiddenWebBackend()
    orchestration = ToolOrchestrator(
        tools={"search": SearchTool(None, web_search=backend, web_access=False)},
        context_manager=None,
        recent_tool_executions=[],
        successful_states={"working_directory": "/workspace", "cloned_repos": set()},
        repository_url=None,
        track_tool_execution=lambda signature, result: None,
        update_successful_states=lambda tool_name, params, result: None,
        add_system_guidance=lambda message, priority=5: None,
        get_timestamp=lambda: "ts",
        event_sink=lambda event: None,
    )

    execution = orchestration.execute(
        ToolCall(name="web_search", raw_params={"query": "maven surefire fork count"})
    )

    assert execution.result.error_code == "WEB_ACCESS_OFF"
    assert backend.calls == []


# --- clone is SAG's fetch of the run's repository only ---------------------

RUN_REPOSITORY = "https://github.com/apache/commons-cli.git"


class _CloneOrchestrator:
    def __init__(self):
        self.commands = []

    def execute_command(self, command, workdir=None, **kwargs):
        self.commands.append(command)
        if command == "which git":
            return {"success": True, "output": "/usr/bin/git\n", "exit_code": 0}
        return {"success": True, "output": "", "exit_code": 0}


def _clone_tool(orchestrator, *, web_access, run_repository_url=RUN_REPOSITORY):
    from sag.tools.internal.project_setup_tool import ProjectSetupTool
    from sag.tools.project_tool import ProjectTool

    setup = ProjectSetupTool(
        orchestrator, web_access=web_access, run_repository_url=run_repository_url
    )
    return ProjectTool(setup_tool=setup)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/apache/maven-surefire.git",
        "https://example.com/apache/commons-cli.git",
        "file:///etc",
    ],
)
def test_with_web_access_off_clone_of_another_url_is_refused_without_a_fetch(url):
    orchestrator = _CloneOrchestrator()

    result = _clone_tool(orchestrator, web_access=False).execute(action="clone", repo_url=url)

    assert not result.succeeded
    assert result.error_code == "CLONE_NOT_RUN_REPOSITORY"
    assert "web access is turned off for this run" in result.error.lower()
    assert RUN_REPOSITORY in result.error
    assert orchestrator.commands == []


@pytest.mark.parametrize(
    "url",
    [
        RUN_REPOSITORY,
        "https://github.com/apache/commons-cli",
        "https://github.com/Apache/commons-cli.git/",
        "git@github.com:apache/commons-cli.git",
    ],
)
def test_with_web_access_off_clone_of_the_run_repository_runs(url):
    orchestrator = _CloneOrchestrator()

    _clone_tool(orchestrator, web_access=False).execute(action="clone", repo_url=url)

    assert any(command.startswith("git clone ") for command in orchestrator.commands)


@pytest.mark.parametrize(
    "run_repository, url",
    [
        ("file:///srv/mirror/commons-cli.git", "file:///srv/mirror/commons-cli.git"),
        ("file:///srv/mirror/commons-cli.git", "file:///srv/mirror/commons-cli.git/"),
        ("/srv/mirror/commons-cli", "/srv/mirror/commons-cli"),
        ("host:org/repo.git", "host:org/repo.git"),
        ("host:org/repo.git", "git@host:org/repo"),
    ],
)
def test_with_web_access_off_clone_of_a_local_or_userless_run_repository_runs(
    run_repository, url
):
    orchestrator = _CloneOrchestrator()

    result = _clone_tool(
        orchestrator, web_access=False, run_repository_url=run_repository
    ).execute(action="clone", repo_url=url)

    assert result.error_code != "CLONE_NOT_RUN_REPOSITORY"
    assert any(command.startswith("git clone ") for command in orchestrator.commands)


@pytest.mark.parametrize(
    "run_repository, url",
    [
        ("file:///srv/mirror/commons-cli.git", "file:///etc"),
        ("/srv/mirror/commons-cli", "https://github.com/apache/commons-cli.git"),
        ("host:org/repo.git", "host:org/other.git"),
    ],
)
def test_with_web_access_off_a_local_run_repository_does_not_open_other_urls(
    run_repository, url
):
    orchestrator = _CloneOrchestrator()

    result = _clone_tool(
        orchestrator, web_access=False, run_repository_url=run_repository
    ).execute(action="clone", repo_url=url)

    assert result.error_code == "CLONE_NOT_RUN_REPOSITORY"
    assert run_repository in result.error
    assert "names no repository" not in result.error
    assert orchestrator.commands == []


def test_with_web_access_off_and_no_run_repository_clone_is_refused():
    orchestrator = _CloneOrchestrator()

    result = _clone_tool(orchestrator, web_access=False, run_repository_url=None).execute(
        action="clone", repo_url=RUN_REPOSITORY
    )

    assert result.error_code == "CLONE_NOT_RUN_REPOSITORY"
    assert orchestrator.commands == []


def test_with_web_access_on_clone_takes_any_url_as_before():
    orchestrator = _CloneOrchestrator()

    _clone_tool(orchestrator, web_access=True).execute(
        action="clone", repo_url="https://github.com/apache/maven-surefire.git"
    )

    assert "git clone https://github.com/apache/maven-surefire.git maven-surefire" in (
        orchestrator.commands
    )


@pytest.mark.parametrize("enabled", [True, False])
def test_the_agent_builds_clone_with_the_run_repository_when_the_web_is_off(enabled):
    agent = _registration_agent(enabled)
    agent.orchestrator.acceptance_task_repository = RUN_REPOSITORY

    project = next(
        tool for tool in agent._initialize_tools(workflow_mode="setup") if tool.name == "project"
    )

    assert project.setup_tool.web_access is enabled
    assert project.setup_tool.run_repository_url == RUN_REPOSITORY


# --- how the yes/no settings read ------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [("true", True), ("1", True), ("yes", True), ("on", True), ("ON", True),
     ("false", False), ("0", False), ("no", False), ("off", False)],
)
@pytest.mark.parametrize(
    "variable, field",
    [
        ("SAG_WEB_SEARCH_ENABLED", "web_search_enabled"),
        ("SAG_ADOPT_EXISTING_CONTAINER", "adopt_existing_container"),
    ],
)
def test_the_yes_no_settings_read_these_words(monkeypatch, tmp_path, value, expected, variable, field):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(variable, value)

    assert getattr(Config.from_env(), field) is expected


@pytest.mark.parametrize("variable", ["SAG_WEB_SEARCH_ENABLED", "SAG_ADOPT_EXISTING_CONTAINER"])
@pytest.mark.parametrize("value", ["enabled", "y", "ture"])
def test_an_unrecognised_yes_no_value_is_an_error_naming_the_setting(
    monkeypatch, tmp_path, variable, value
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValueError, match=variable):
        Config.from_env()
