# Configuration

Part of the [SAG documentation](../../README.md#documentation).

Settings come from environment variables and from `.env` in the directory `sag` is started in. A value that cannot be read (a word where a number belongs, a choice that is not offered) stops any `sag` command at startup with a Python error, not a formatted message; the error shows the setting at fault, as the variable or as its lower-case name without `SAG_` (for example `advisor_trigger_policy`). The settings a run actually used are stored, without keys or endpoints, in its `run-pin.json`.

| Setting | Default | Meaning |
|---|---|---|
| `SAG_ACTION_MODEL` | `gpt-4o` | The model that does the work. |
| `SAG_ACTION_PROVIDER` | `openai` | Its provider: `openai`, `anthropic`, `groq`, `azure`, `ollama` or `ollama_chat`, or another provider name LiteLLM knows (see [What you need](getting-started.md#what-you-need) for which ones get tools). |
| `SAG_ADVISOR_MODE` | `same-model` | `same-model` asks the same model in a fresh context, `off` disables the advisor, and any other value is used as a full LiteLLM model name including its provider prefix, such as `anthropic/<model>`. |
| `SAG_MAX_ITERATIONS` | `50` | Iterations (model responses) per run. |
| `SAG_MAX_LOGICAL_TOOL_CALLS` | `150` | Tool calls per run. |
| `SAG_MAX_WALL_CLOCK_SECONDS` | `7200` | Whole-run time limit, counted from the start of the command. `0` or less means no limit. |
| `SAG_DOCKER_BASE_IMAGE` | `ubuntu:24.04` | The image new containers are created from. |
| `SAG_WEB_SEARCH_ENABLED` | `true` | `false` removes web search and page reading from the model's tools and limits cloning to the run's own repository. |

API keys and endpoints, by provider:

| Provider | Variables |
|---|---|
| `openai` | `OPENAI_API_KEY`; `OPENAI_BASE_URL` for a proxy or an OpenAI-compatible endpoint. |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `groq` | `GROQ_API_KEY` |
| `azure` | `AZURE_API_KEY`, `AZURE_API_BASE`, `AZURE_API_VERSION` |
| `ollama`, `ollama_chat` | No key; `OLLAMA_BASE_URL` (default `http://localhost:11434`). |

An advisor on a different provider needs that provider's key as well.

> [!NOTE]
> Yes/no settings are not parsed alike. `SAG_WEB_SEARCH_ENABLED` and `SAG_ADOPT_EXISTING_CONTAINER` accept `true/1/yes/on` and `false/0/no/off` and reject anything else. `SAG_VERBOSE` is on for `true`, `1` or `yes`. The other switches below are on only for the word `true`; `1` or `yes` reads as off.

<details>
<summary><b>Model requests and reasoning effort</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_ACTION_TEMPERATURE` | `0.0` | Temperature of the action model's requests. |
| `SAG_MAX_ACTION_TOKENS` | `10000` | Output limit of the action model's requests. |
| `SAG_ACTION_TOOL_REASONING_EFFORT` | blank | `none`, `low`, `medium` or `high`. For a GPT-5 action model, the reasoning effort sent on requests that carry tools, in place of temperature and the output limit. An effort the model does not accept stops the run at setup. Blank leaves those requests as they are. |
| `SAG_GPT5_REASONING_EFFORT` | `medium` | Reasoning effort on the requests that carry no tools, when the model is a GPT-5 model. |
| `SAG_ADVISOR_REASONING_EFFORT` | blank | `none`, `low`, `medium`, `high`, `xhigh` or `max`, on advisor requests only. Blank keeps the provider's default. |

</details>

<details>
<summary><b>Advisor</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_ADVISOR_TRIGGER_POLICY` | `phase-entry` | When the harness consults the advisor on its own. `phase-entry`: once on each entry to build and to test. `problems`: in build and test, once per distinct unresolved problem. `adaptive`: only after repeated no-progress or conflicting evidence. Under the first two, when the same action has failed the same way at least twice, the next state-changing call is held back and the model is told to consult the advisor first. |
| `SAG_ADVISOR_ACTOR_ACCESS` | `true` | `false` keeps the automatic consultations but takes the `advisor` tool away from the model. |
| `SAG_ADVISOR_ACTOR_NOTE` | `true` | Pass the model's own question along with the consultation. |
| `SAG_ADVISOR_PHASE_CAP` | `4` | Consultations per phase. `0` or less means none. |
| `SAG_ADVISOR_MAX_TOKENS` | `2048` | Output limit of one piece of advice. |
| `SAG_ADVISOR_CONTEXT_SELECTION` | `all` | What the advisor is sent: `all`, `relevant` (a selected view), `brief` (the task and the observed facts) or `on-demand` (the brief, plus the ability to search and read the evidence already recorded). |
| `SAG_ADVISOR_MAX_READ_ROUNDS` / `SAG_ADVISOR_READ_MAX_CHARS` | `3` / `12000` | In `on-demand` mode: how many evidence reads the advisor may make before it answers, and how much each returns. |
| `SAG_ADVISOR_CONTEXT_WINDOW` | `65536` | The advisor deployment's context window in tokens. Set to an empty value to use the window LiteLLM's model catalog lists. |
| `SAG_ADVISOR_CONTEXT_COMPRESSION` | `extractive` | How over-long context is shortened: `extractive` (excerpts) or `semantic` (summaries written by the model). |
| `SAG_ADVISOR_SUMMARY_CONTEXT_WINDOW` | unset | Context window of the model that writes those summaries. |

</details>

<details>
<summary><b>Long commands</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_DISPATCH_SOFT_TIMEOUT_SECONDS` | `900` | How long a command may run before it is handed to the harness to wait on. This is not a kill timeout. |
| `SAG_DISPATCH_STALL_SECONDS` | `600` | How long a waiting command may show no progress before it is checked and, if stuck, ended. `0` turns this off. |
| `SAG_DISPATCH_POLL_INTERVAL_SECONDS` | `15` | How often a running command is checked before it is handed over. After the hand-over the harness checks every 30 seconds, and this setting does not change that. |

</details>

<details>
<summary><b>Container</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_DOCKER_MEMORY_LIMIT_BYTES` | unset | Memory limit of a new container. No extra swap is allowed beyond it. |
| `SAG_DOCKER_CPU_LIMIT` | unset | CPU limit of a new container, in cores. |
| `SAG_PROJECT_USER` | unset | An unprivileged account for the project's own commands (Maven, Gradle, pip, pytest, the `bash` tool); SAG's control work stays root. The account, its home directory and `/usr/bin/setpriv` must already exist in the image. [`docker/project-user/`](../../docker/project-user/README.md) describes such an image layer. |
| `SAG_ADOPT_EXISTING_CONTAINER` | `false` | `sag project` works inside the already running container named for the project instead of creating one, and never creates, starts, stops or removes a container. See [Running SAG inside another framework's container](pinned-tasks.md#running-sag-inside-another-frameworks-container). |

</details>

<details>
<summary><b>Pinned tasks</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_PROVISION_FROM_TASK` | `true` | With a pinned task, the harness checks out the pinned commit and installs the first JDK and the first Maven version the task names, before the first model turn. It closes provision itself when all of that succeeded, the task names a JDK, and the task's steps agree on versions. |
| `SAG_REUSE_VERIFIED_TEST_PHASE` | `true` | With a pinned task, the harness closes the test phase without a model turn when the gate already accepts it: the task is complete, the test receipts belong to the task's steps, failures and errors are zero, and no option outside the task switched tests off. |

</details>

<details>
<summary><b>Logging</b></summary>

| Setting | Default | Meaning |
|---|---|---|
| `SAG_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. The console shows warnings and above unless `--verbose` is given; with `ERROR` it shows errors only. The log files are written the same whatever this is set to. `DEBUG` also turns on LiteLLM's own debug output. |
| `SAG_VERBOSE` | `false` | Same as `--verbose`. |
| `SAG_LOG_FILE` | `logs/sag.log` | A combined log kept beside the session directories. |
| `SAG_LOG_ROTATION` / `SAG_LOG_RETENTION` | `50 MB` / `30 days` | Rotation and retention of that log. |
| `SAG_LOG_DIR` | unset | Read by the Workbench and `sag list`: where to find the session directories. |

</details>

<details>
<summary><b>Experimental, and settings that no longer do anything</b></summary>

`SAG_CODE_MODE` (default `false`) adds an experimental `code` tool that needs a [prepared runtime in the container](../../src/sag/code_runtime/README.md). `SAG_PHASE_CONTEXT_POLICY`, `SAG_PHASE_HANDOFF_CHAR_BUDGET`, `SAG_COMPACT_SETUP_PROMPT` and `SAG_EXPORT_RUNTIME_HANDOFF` are switches kept for experiments.

These are still read but have no effect on a run, so there is no point tuning them: `SAG_THINKING_MODEL`, `SAG_THINKING_PROVIDER`, `SAG_THINKING_TEMPERATURE`, `SAG_MAX_THINKING_TOKENS`, `SAG_REASONING_EFFORT`, `SAG_THINKING_BUDGET_TOKENS`, `SAG_VERBOSITY`, `SAG_REASONING_HEARTBEAT_ACTIONS`, `SAG_CONTEXT_SWITCH_THRESHOLD`. They date from the earlier design with a separate thinking model; no request is sent to that model any more.

</details>
