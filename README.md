<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/hero-dark.webp">
    <img src="assets/readme/hero-light.webp" width="100%" alt="Setup Agent. Automating the first step: an LLM agent that sets up a repository in a Docker container, builds it and runs its tests. Every phase it claims is checked against the evidence the run left behind. Beside the headline, the picture from the project website: an astronaut's boot making the first step on the Moon.">
  </picture>
</p>

# SAG (Setup-Agent)

[![Tests and package](https://github.com/Codegass/Setup-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Codegass/Setup-Agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Paper: ICSE-NIER '26](https://img.shields.io/badge/paper-ICSE--NIER%20'26-2563eb.svg)](https://doi.org/10.1145/3786582.3786818)

SAG takes a repository URL and does the first thing every new contributor has to do: get the project to build and its tests to run. It clones the repository into a fresh Docker container, installs the toolchain the project needs, builds it, runs the tests, and writes down what happened. It works with Maven, Gradle and Python (pytest) projects.

Three things define how it works:

- **The model does not grade itself.** A run goes through five fixed phases. The model says when it thinks a phase is done, and SAG checks that claim against what is physically in the container (the checkout, the build artifacts, the test reports, one receipt per build or test command) before the run moves on.
- **One record, read by every surface.** The terminal output, the written report and the local web Workbench are rendered from the same record of the run, so they cannot describe the same run differently.
- **A result says what was measured and what was not.** The result separates what the project did (its build, its tests) from what SAG could not confirm, and it never prints a zero where nothing was measured.

[Website](https://www.setupagent.work) · [Paper](https://doi.org/10.1145/3786582.3786818) · [Changelog](CHANGELOG.md)

**Contents:** [Quick start](#quick-start) · [How a run works](#how-a-run-works) · [The record](#the-record) · [Reading a result](#reading-a-result) · [Commands](#commands) · [The Workbench](#the-workbench) · [Configuration](#configuration) · [Pinned tasks and official CI](#pinned-tasks-and-official-ci) · [Repository layout](#repository-layout) · [Development](#development) · [Status and limits](#status-and-limits) · [Cite this work](#cite-this-work)

## Quick start

### What you need

- Python 3.11 or newer (SAG is tested on 3.12), and [`uv`](https://docs.astral.sh/uv/).
- Docker: a running daemon and the `docker` command on your `PATH`.
- An API key for a model with native tool calling that SAG recognises. SAG sends the model its tools only when the provider is `anthropic`, `azure`, `deepseek`, `groq`, `ollama` or `ollama_chat`, or the model name contains `claude`, `gpt`, `o1` or `o4`, and when LiteLLM lists that model as supporting function calling. Any other model is not refused at startup, but it gets no tools and cannot act: the run is aborted after its second reply without a tool call.

### Install

```bash
git clone https://github.com/Codegass/Setup-Agent.git
cd Setup-Agent
uv sync
uv run sag version
```

Run every `sag` command from the repository root. SAG reads `.env` from the directory it is started in and writes its `logs/` directory there.

### Look at a finished run first

The repository ships the record of one run on `apache/commons-cli`, made in September 2026: its ledger, its sealed result and its report, without the full text of the tool outputs. You can read it before you have an API key:

```bash
uv run sag trajectory tests/fixtures/report_document/commons-cli
```

```text
commons-cli · 20260917_182955_763421_56a9bbfe481c_71905-7-0f1681c52e35 · verdict success · 19 turns
▸ provision
  #1   project   clone apache/commons-cli    e171117 → /workspace/commons-cli               4.8s
  #2   advisor   consult                     advice delivered                               4.9s
  #3   project   provision openjdk 8         java 1.8.0_502                                40.0s
  #4   project   provision maven 3.9.9       ok                                             6.9s
  #5   phase     done success                workspace_present · workspace /workspace/com…  0.4s
✓ provision advanced
▸ analyze
  #6   bash      grep -n -E "<artifactId>|<version>|<pa…  ok                                2.1s
  #7   bash      sed -n '1,220p' README.md   ok                                             2.0s
  #8   bash      sed -n '1,220p' .github/workflows/mave…  ok                                2.0s
  #9   bash      grep -n -E "maven.compiler.source|mave…  ok                                2.0s
  #10  phase     done success                analysis_green · project analysis validator…   0.7s
✓ analyze advanced
▸ build
  #11  advisor   consult                     advice delivered                               4.1s
  #12  build     verify mvn -B clean verify  exit 0 · 994 tests · 0 F · 0 E · 61 S · 6 a…  2m06s
  #13  phase     done success                build_green · JVM compilation evidence obse…  13.7s
✓ build advanced
▸ test
  #14  advisor   consult                     advice delivered                               7.0s
  #15  file_io   read /workspace/.setup_agent/invocatio…  ok                                2.3s
  #16  search    file:/workspace/commons-cli/target/sur…  matched                           3.5s
  #17  phase     done success                test_execution_observed · executed 994 of 47…  6.7s
✓ test finished
▸ report
  #18  report    generate                    ok                                             2.7s
  #19  phase     done success                report_present · report artifact exists        0.4s
✓ run ended
```

This is the same stream a live run prints: one band per phase, one line per turn (what was called, what came back, how long it took), and a closing line when a phase ends. `uv run sag result tests/fixtures/report_document/commons-cli` prints the run's result card, which is explained under [Reading a result](#reading-a-result).

The record is from September 2026, and a run today differs from it in places. For example, SAG now picks the JDK from the project's own CI (see [Toolchain choices](#toolchain-choices)). The advisor line in provision (#2) was the model's own call. The harness itself consults the advisor by default only when the run enters build (#11) and test (#14), in this record and today.

### Run your own

```bash
cp .env.example .env
```

Edit `.env`: set `SAG_ACTION_MODEL`, `SAG_ACTION_PROVIDER` and the matching API key (see [Configuration](#configuration)). Then start with a small project:

```bash
uv run sag project https://github.com/apache/commons-cli.git --record
```

What this does on your machine:

1. Pulls `ubuntu:24.04` if it is not there, creates the container `sag-commons-cli`, and installs basic packages in it with `apt` (git, curl, Python, ripgrep and similar). The container needs network access. No directory of your machine is mounted into it.
2. Runs the five phases, printing one line per turn as shown above.
3. Prints the result card and writes the report `setup-report-<timestamp>.md` into the session directory `logs/session_<timestamp>_<id>_<pid>/`. The card's `Evidence` line names that directory.
4. Exits `0` when the Summary is `success`, otherwise `1`.

The container keeps running after the run, with the project built inside it. `--record` also copies the container's evidence files into the session directory, so the result can be read after the container is gone.

| Option of `sag project` | Meaning |
|---|---|
| `--ref <ref>` | Branch, tag, or short or full commit to check out. Use a full commit SHA for anything you want to compare later. |
| `--name <name>` | Container name (`sag-<name>`). The checkout directory stays `/workspace/<repository name>`. |
| `--goal "<text>"` | Replace the default goal ("Setup and configure the … project to be runnable"). |
| `--record` | Copy the container's `/workspace/.setup_agent/` tree into the session directory. |
| `--coverage` | Also run a separate, best-effort JaCoCo pass (Maven and Gradle only) before the result is sealed. |
| `--acceptance-task-file`, `--ci-target-file`, `--acceptance-command`, `--requirements-file` | Fix the commands in advance and compare with official CI. See [Pinned tasks and official CI](#pinned-tasks-and-official-ci). |

If the container already exists, `sag project` does not run again: it points you to `sag run` and exits `0`. Continue in the container with `uv run sag run sag-commons-cli --task "…"`, or remove it with `uv run sag remove sag-commons-cli` and start over.

### Open the Workbench

```bash
uv run sag ui --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The frontend is bundled with the package, so Node.js is not needed. See [The Workbench](#the-workbench).

## How a run works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/run-dark.svg">
    <img src="assets/readme/run-light.svg" width="100%" alt="How a run works. On the host, one model, the harness and an optional advisor. The run goes through five phases (provision, analyze, build, test, report), each closed by a gate that checks evidence. Project commands run inside a Docker container, which returns receipts, artifacts and test reports.">
  </picture>
</p>

One model does the work, through native tool calls. Around it, SAG's own controller code (called the *harness* below) owns the order of the phases, grades the model's claims, and does part of the work itself. An optional *advisor* gives a second opinion and nothing else.

### Five phases, each closed by a check

This section describes a `sag project` run. Its order is fixed: `provision → analyze → build → test → report`. (`sag run --task` has no phases and no gates; it ends when the model reports the task complete.) The model cannot reorder or skip phases. Inside a phase it chooses its own tool calls, and it ends the phase by calling the `phase` tool with a claim: `done` or `blocked`, an outcome, and references to evidence. That call is a claim, not a transition. A *gate* then compares the claim with the evidence:

| Phase | What happens | What the gate looks at |
|---|---|---|
| provision | Clone the repository; install the JDK and Maven that the project needs. (For a Python project, the interpreter and the virtual environment are set up in the build phase.) | The checkout exists at `/workspace/<project>` and its commit is on record. |
| analyze | The harness surveys the repository itself (build system, modules, Java requirements, the project's GitHub Actions workflows). The model reads whatever else it needs. | The survey is on record. |
| build | The model builds the project. | Build artifacts, the modules that were built, and the receipts of the build commands. |
| test | The model runs the tests. | A test runner ran to completion and its report files are tied to its receipt. |
| report | The report is written. | The report matches the sealed result. |

A claim that says no more than the evidence shows is accepted. A claim stronger than the evidence is rejected, and the model stays in the same phase with the facts the gate found. A phase whose prerequisite failed is recorded as skipped and the run goes to the report. A run only moves forward.

Two points are easy to misread:

- **A test phase closed as `success` means the tests ran to completion, not that they passed.** The gate checks that the runner completed and that the reports belong to it. Passed, failed, errored and skipped counts are stated as facts and carried into the result. When the runner did not finish, or its reports cannot be tied to it, the test phase still closes, as `failed`, `partial` or `unknown`.
- **The report cannot change the result.** When the test phase ends, the evidence is sealed and the result is written once to `verdict.json`. After that, only `phase` and `report` calls are accepted.

### What the harness does without asking the model

- Runs the repository survey and hands the model the facts it found.
- With a [pinned task](#pinned-tasks-and-official-ci), checks out the pinned commit and installs the pinned JDK and Maven before the first model turn.
- With a pinned task, closes the test phase itself when the task's commands have already run to completion and no test failed or errored.
- Writes the report on a clean run with no model turn at all. The model is asked only when the run left the clean path, and then only for notes the record cannot hold.
- Keeps iterations in reserve for later phases, so one phase cannot use up the iterations the report needs. If provision, build or test would use up that reserve, the harness closes the phase with a claim derived from the evidence. Analyze is not closed this way: the model is told to close it, and a run that never does is aborted at the iteration limit. The tool-call limit and the time limit can also abort a run before the report phase; the host then still writes the report file from the record.
- Waits on long-running commands (see [Long commands and limits](#long-commands-and-limits)).

### Tools the model has

| Tool | Role |
|---|---|
| `project` | Clone the repository, install one JDK, Maven distribution or set of system packages per call, and switch between installed toolchains. |
| `build` | Run a Maven, Gradle or pytest command. The usual form is `build(command="mvn -B clean verify", working_directory=…)`; the backend is taken from the command's first word, or from the build files in the directory. Other runners are refused. |
| `bash` | Run a shell command in the container. A plain `mvn` or `gradle` command typed here is routed through the build runner and gets the same receipt. |
| `file_io` | Read (by line range), write and list files. |
| `search` | Look up stored tool output, search file contents and names, read a background job's log, and search the web or read a page. |
| `advisor` | Ask for a second opinion, with an optional question. |
| `phase` | Claim that a phase is done or blocked, or leave a working note. |
| `report` | Deliver the report in the container, with the model's own summary, once the evidence is sealed. When the run ends the host replaces that file with its own rendering of the record (see [The report](#the-report)). |

Every Maven, Gradle and pytest command that goes through the build runner writes one *receipt* in the container (a pytest command typed into `bash`, or a build started from a shell script, does not): the command, its working directory, its exit code, the test report files it wrote or changed, each with a hash of its content, the commit, and the toolchain it ran on. A receipt is written once and never edited. Large tool output is stored in full and can be read back through `search`, so the model is not limited to the excerpt it was shown.

The advisor starts from a fresh context and returns text. It cannot run commands, change the project, or decide a result. By default the harness consults it once each time the run enters build and test, and the model may call it at any time. If the advisor is off, over its per-phase cap, or its provider fails, the run simply continues.

### Toolchain choices

**Java for Maven projects.** The survey picks one JDK, in this order: the newest LTS release (8, 11, 17, 21, 25) that the project's own CI builds and tests on; otherwise the version a version file names (`.java-version`, `.sdkmanrc`, `.tool-versions`); otherwise the newest LTS release inside the range the build declares. Only GitHub Actions workflows are read. Jenkins, Travis, Azure Pipelines, CircleCI and GitLab CI files are not.

The survey runs after provision, so its choice can differ from the JDK the model installed there. The survey's JDK is then *held*: before each build SAG installs it if it is missing and makes it the active JDK again, whatever the model installed or activated in between, until a build on it has failed. This is the usual reason a build runs on a different JDK than the one the model had just installed or activated. After such a build, `java -version` shows the held JDK. The build result says so (`[pre-flight] This build runs on Java N: …`), and the state is kept in `/workspace/.setup_agent/java_hold.json`. A pinned task's JDK takes precedence over the survey's choice. Builds started through a shell script or with an inline `JAVA_HOME=` are not held.

**Gradle projects** run on the Java version their build file names.

**Maven itself** is installed by SAG when it is missing, from the Apache archive. SAG installs only these releases: 3.3.9, 3.5.4, 3.6.3, 3.8.8, 3.9.9, 3.9.11 and 3.9.16. The default is 3.9.9. When the project's wrapper or its required-version rule asks for another version, SAG picks the release from that list that fits, which is not always the exact version asked for (a wrapper that names 3.9.6 gets 3.9.9).

**Python projects** get a virtual environment at `./.venv`, dependencies installed with the project's own installer, and pytest results as JUnit XML. SAG can provision Python 3.8 to 3.13.

### Long commands and limits

A build or test command that is still running after 15 minutes is not killed. It is handed to the harness, which waits for it: no model or advisor turn runs until the command has ended and its receipt is written. A command that shows no progress for 10 minutes (no new output, no new files in the build tree) is checked and, if it really is stuck, ended by the harness. A `bash` command SAG recognises as long-running (`make`, `apt-get install`, `git clone` and the like) is handed over the same way when its own timeout runs out, or after 15 minutes if that comes first. Any other `bash` command is killed at its timeout, 60 seconds unless the model asks for more.

A run stops at 50 iterations, 150 tool calls or 2 hours, whichever comes first. An iteration is one model response; it can ask for several tool calls, and each call is one turn in the trajectory. The 2 hours count from the start of the `sag` command. All of these are [settings](#configuration).

### What runs where

| On the host | In the container |
|---|---|
| The loop, the model and advisor requests, web search and page reads, the record, and the final report. | Every project command, through `docker exec`. The checkout, the toolchain, the build output and the receipts. |

By default every command in the container runs as root. Some test suites behave differently as root (file-permission tests, for example), so `SAG_PROJECT_USER` can name an unprivileged account for the project's own commands while SAG's control work stays root.

## The record

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/record-dark.svg">
    <img src="assets/readme/record-light.svg" width="100%" alt="One record, three views. The ledger control_events.jsonl and the sealed verdict.json are read by two derivations, the trajectory and the result card, which feed the terminal, the written report and the Workbench.">
  </picture>
</p>

A run's record has two parts:

- The **ledger**, `control_events.jsonl`. The harness appends to it on the host as the run goes: every tool call the model asked for, every result, every phase claim and its grading, and each turn's own time and token counts.
- The **sealed result**, `verdict.json`, written once in the container when the evidence is sealed. It holds the result word and the counts behind it.

Files inside the container can be written by the project and by the model, so a file there counts as evidence only if the ledger recorded its exact bytes. Console logs are never read: they show what the loop was doing, not what it recorded.

Every `sag project` and `sag run` creates a session directory, `logs/session_<YYYYMMDD_HHMMSS_micros>_<id>_<pid>/`:

| Path | What it is |
|---|---|
| `control_events.jsonl` | The ledger. |
| `run-pin.json` | What the run was: commit, image, models, and the configuration with keys and endpoints removed. |
| `setup-report-<timestamp>.md` | **`sag project` only:** the report, rendered on the host when the run ends. |
| `token_usage.csv` | One row per model response, written when the loop exits. |
| `model-requests/` | One begin and one end file per model request. |
| `contexts/full_outputs.jsonl` | The full text of what each turn sent to the model and of each tool result as the model saw it. A tool's complete output is kept in the container (`.setup_agent/contexts/`) and reaches the host only with `--record`. |
| `main.log`, `agent_execution.log`, `errors.log` | Logs, for debugging only. |
| `.setup_agent/` | **Only with `--record`:** a copy of the container's evidence tree, including `verdict.json`, `invocation_receipts/`, `env_overlay.json` (the active toolchain) and `java_hold.json`. |

Two read-only derivations sit on top of the record, and every surface uses them:

- The **trajectory** folds the ledger into turns: the call, its result, the gate's grading, the time it took and its tokens. `sag trajectory` prints it as one line per turn; `--format json` prints all of it, including each turn's tokens.
- The **result card** states the run as seven rows in a fixed order. `sag result` prints it. The block at the end of a run, the Result section of the report and the Workbench's result band are three renderings of that one card.

## Reading a result

```text
── commons-cli ─────────────────────────────────────────────────────────────────────────────────
 Record        reconstructed from an older run record
 CI command            not supplied    no pinned CI command; the build and tests below are what
                                       the run did
 Official CI           not compared    official CI numbers not available: this run record does
                                       not carry them
                                       this run: 1/1 modules built · 994 executed · 933 passed ·
                                       0 failed · 0 errors · 61 skipped · 119 class files
 Not confirmed by SAG  none            SAG confirmed each of the above from its own records.
 Run                   ended normally  5/5 phases · 19 turns · 19 tool calls · 6m 08s
 Summary               success         derived from the lines above
 Coverage              not collected   coverage pass not run
 Report                delivered       setup-report-20260917-183804.md
────────────────────────────────────────────────────────────────────────────────────────────────
 Evidence      tests/fixtures/report_document/commons-cli
 Next          uv run sag ui · uv run sag trajectory tests/fixtures/report_document/commons-cli
```

This is the card of the archived run from the quick start. Its `Record` line appears only for records made before the current result format.

| Row | What it answers |
|---|---|
| **CI command** | With a pinned task: did the pinned command run to completion and exit 0, at the pinned commit, on the pinned Java and Maven, with the sources unchanged? Reads `passed`, `failed`, `did not finish` or `unavailable`, with the steps that passed and the first one that did not. Without a pinned task it reads `not supplied`. |
| **Official CI** | This run beside the official CI job it was handed: modules built out of CI's modules, tests run out of CI's tests, and this run's failures and errors. Reads `compared` or `not compared`; when no CI data was supplied it says why and shows this run's own counts. |
| **Not confirmed by SAG** | One sentence for each check SAG could not confirm from its own records, or `none`. The checks: the Java requirement was decided, the built modules were confirmed, the test outcome was graded, the test reports are tied to the command. A fifth line, *tests not switched off by the command*, appears when an option of the run's own test command switched off the tests of a module that has tests. These lines describe SAG's evidence, not the project. |
| **Run** | How the run ended: `ended normally`, stopped at the time limit with commands still running, stopped after a command could not be stopped cleanly, or `aborted`. With phases completed, turns, tool calls and wall-clock time. |
| **Summary** | One word: `success`, `partial`, `failed` or `unknown`. See below. |
| **Coverage** | Line coverage, collected only with `--coverage`. |
| **Report** | Where the report was written. |

A row the run did not measure says so in words. `unavailable` means the evidence is missing or cannot support the comparison; it is not zero.

**The Summary word.** With a pinned task it follows the CI command row and nothing else: passed is `success`, failed is `failed`, did not finish is `partial`, and no step results is `unknown`. Without a pinned task it is `failed` when a phase was aborted as failed, when the tests could not be run at all, or when the last build or test command run in the project root exited non-zero; `success` when that command exited 0 and the test run finished with an outcome recorded for every test; and `partial` otherwise. Failing tests do not lower the word on their own: they normally make the test command exit non-zero, which gives `failed`, but a command told to ignore test failures can still end in `success`, with the failures listed under *Needs attention*. Without a pinned task, a conflict the counts do not already account for also caps the word at `partial`, such as a check listed under *Not confirmed by SAG*, an interrupted test run, or tests switched off by the run's own test command. Counted test failures and notes about how much of the project was built are recorded as conflicts too, but do not cap it.

A local `success` is not the same as matching CI. The Official CI row carries that comparison, and only for the CI job the run was handed.

**Tokens and time.** The model's tokens and the advisor's tokens are recorded and shown apart, each as input and output (`sag result --json` has them under `stats`). Input is the provider's prompt tokens and output is its completion tokens, with reasoning tokens counted once inside output. Cached input is not separated, and provider-side retries are not visible to SAG. A run's wall-clock time is the span from the first to the last ledger event; a turn's time is the harness's own start and end for that turn.

### The report

The host renders `setup-report-<timestamp>.md` from the record at the end of every `sag project` run, writes it into the session directory, and copies it into the container. Its sections, in order:

1. **Header**: repository and commit, run id, SAG version.
2. **Result**: the seven rows, then the details behind them, then *Needs attention* (failing tests, unfinished task steps, a blocked phase, CI findings, build warnings) and *Data notes*.
3. **What the agent reported**: the model's own summary, when it gave one.
4. **What was set up**: the toolchain the run installed, with versions and paths.
5. **The run**: one row per turn, grouped by phase, with who closed each phase and how the claim was graded.
6. **Tokens**: the model and the advisor, apart.
7. **Evidence**: what the run cited, and the commands that open it.
8. **Evidence accounting**: how every test result was accounted for.

A section with nothing to say is left out.

## Commands

Global options go before the command: `--verbose` (debug log on the console and in `debug_verbose.log`), `--log-level`, `--log-file`. Container arguments are the full container name, such as `sag-commons-cli`.

| Command | What it does |
|---|---|
| `sag project REPO_URL` | Set up a repository in a new container. Options are listed in the [quick start](#run-your-own). |
| `sag run CONTAINER --task "…"` | Continue with a free-form task in an existing container (it is started if stopped). Prints whether the task completed and exits `0` if it did, `1` if it did not finish or failed; a name that does not start with `sag-` or matches no container prints an error and still exits `0`. It produces no result card and no report. Takes `--max-iterations`, `--record`, `--coverage`. |
| `sag list` | Table of every `sag-*` container, running or stopped, with its latest result. |
| `sag shell CONTAINER` | Open a shell in the container. `--shell` chooses the shell. |
| `sag trajectory SESSION_DIR` | Print the trajectory, one line per turn. `--follow` tails a running session; `--format json` prints the whole trajectory, and with it `--detail full` adds the text behind each turn's references (what the model was sent and what came back), as far as the session directory holds it. Call parameters are not included; `sag inspect CONTAINER --session DIR --turn N` shows them. |
| `sag result SESSION_DIR` | Print the result card; `--json` for the data. Exits `0` whenever a result could be read, whatever the result was. |
| `sag inspect CONTAINER` | Look inside a run: `--phase build` for one phase, `--iter N` for one iteration, or `--session DIR --turn N` for one turn with its parameters and output. |
| `sag remove CONTAINER` | Stop and remove the container, and the workspace with it. Asks first unless `--force`. Session directories under `logs/` are kept. |
| `sag ui` | Start the Workbench. `--host` (default `127.0.0.1`), `--port` (default: a free port), `--demo`. |
| `sag version` | Print the version. |

What each reading command needs:

- `sag trajectory` and `sag inspect CONTAINER --session DIR --turn N` work on any session directory.
- `sag result DIR` and the phase and iteration views of `sag inspect CONTAINER --session DIR` need the `.setup_agent/` copy, so the run must have used `--record`.
- `sag inspect` always takes a container name as its first argument. With `--session` the name is not used, so any word will do there. Without `--session` it needs the container to be running.
- `sag result CONTAINER` does not print a card at present: run on its own it cannot confirm the container's result, so it reports that no result could be read and exits `1` (and it starts the container if it was stopped). For a container, use `sag list` or the Workbench.

## The Workbench

`sag ui` serves a local web application that shows the same record per workspace and can also start work.

- **Workspaces** are the Docker containers named `sag-*`, running or stopped. Docker must be running for the list to appear at all.
- **A run** is shown as a result band (this run's build and tests first, then the pinned task and the CI comparison when they were supplied, SAG's checks, how the run ended, and the Summary), followed by tabs: **Overview** (time, tokens, anything needing attention, per-module breakdown), **Flow** (every turn with its call, result and grading, under per-turn strips of tokens and duration), **Tests** and **Build**, and, when the run has something for them, **Official CI**, **Evidence**, **Logs** and **Report**.
- **Actions:** *Launch setups* starts one or several `sag project` runs, *New task* runs a follow-up task in a workspace, *Terminal* opens a shell in its container, and workspaces can be deleted.

Start `sag ui` from the directory that holds `logs/`, or set `SAG_LOG_DIR`, so the Workbench finds the session directories.

Two cautions:

- The Workbench API has no authentication, and it can start runs, run tasks and delete containers. Keep it on `127.0.0.1` (the default) unless you know who can reach it.
- `sag ui --demo` shows one sample workspace without reading Docker, but only the reading is a demo. The buttons still act on your machine, and the sample workspace has the same name as the quick start's container, `sag-commons-cli`.

## Configuration

Settings come from environment variables and from `.env` in the directory `sag` is started in. A value that cannot be read (a word where a number belongs, a choice that is not offered) stops any `sag` command at startup with a Python error, not a formatted message; the error shows the setting at fault, as the variable or as its lower-case name without `SAG_` (for example `advisor_trigger_policy`). The settings a run actually used are stored, without keys or endpoints, in its `run-pin.json`.

| Setting | Default | Meaning |
|---|---|---|
| `SAG_ACTION_MODEL` | `gpt-4o` | The model that does the work. |
| `SAG_ACTION_PROVIDER` | `openai` | Its provider: `openai`, `anthropic`, `groq`, `azure`, `ollama` or `ollama_chat`, or another provider name LiteLLM knows (see [What you need](#what-you-need) for which ones get tools). |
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
| `SAG_PROJECT_USER` | unset | An unprivileged account for the project's own commands (Maven, Gradle, pip, pytest, the `bash` tool); SAG's control work stays root. The account, its home directory and `/usr/bin/setpriv` must already exist in the image. [`docker/project-user/`](docker/project-user/README.md) describes such an image layer. |
| `SAG_ADOPT_EXISTING_CONTAINER` | `false` | `sag project` works inside the already running container named for the project instead of creating one, and never creates, starts, stops or removes a container. See [Running SAG inside another framework's container](#running-sag-inside-another-frameworks-container). |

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

`SAG_CODE_MODE` (default `false`) adds an experimental `code` tool that needs a [prepared runtime in the container](src/sag/code_runtime/README.md). `SAG_PHASE_CONTEXT_POLICY`, `SAG_PHASE_HANDOFF_CHAR_BUDGET`, `SAG_COMPACT_SETUP_PROMPT` and `SAG_EXPORT_RUNTIME_HANDOFF` are switches kept for experiments.

These are still read but have no effect on a run, so there is no point tuning them: `SAG_THINKING_MODEL`, `SAG_THINKING_PROVIDER`, `SAG_THINKING_TEMPERATURE`, `SAG_MAX_THINKING_TOKENS`, `SAG_REASONING_EFFORT`, `SAG_THINKING_BUDGET_TOKENS`, `SAG_VERBOSITY`, `SAG_REASONING_HEARTBEAT_ACTIONS`, `SAG_CONTEXT_SWITCH_THRESHOLD`. They date from the earlier design with a separate thinking model; no request is sent to that model any more.

</details>

## Pinned tasks and official CI

By default SAG decides for itself what to build and test, using what it finds in the repository. During the survey it also reads the project's GitHub Actions workflows: the JDKs CI builds and tests on feed the [JDK choice](#toolchain-choices), and the commands CI runs its tested builds with are shown to the model as observed facts, not as instructions.

For a controlled comparison you can fix the work in advance. Both inputs are supplied before the run; SAG does not fetch CI data or choose a different CI job after it has seen the result.

**A pinned task** fixes the repository, the commit and the ordered commands, independently of what the model would have chosen:

```json
{
  "schema_version": 1,
  "repo": "apache/commons-cli",
  "sha": "e17111798da51037659b3594d9c0b3b525040081",
  "steps": [
    {
      "id": "verify",
      "runner": "maven",
      "argv": ["mvn", "-B", "clean", "verify"],
      "cwd": ".",
      "java_major": 8,
      "maven_version": "3.9.9"
    }
  ]
}
```

A task has 1 to 32 steps. `runner` is `maven`, `gradle`, `native` (an executable inside the repository, called as `./…`) or `shell` (any other command). SAG cannot yet confirm that a `shell` step completed, so a task that contains one never reads `passed` and its Summary word is `partial` at best. `java_major` (for `maven` and `gradle` steps) and `maven_version` (for `maven` steps) are optional. Unknown fields are rejected. With a task, the steps are added to the model's goal as required work, the pinned commit is checked out (a `--ref`, if given, must equal it), the pinned JDK and Maven are enforced on the matching builds, and the Summary word follows the pinned command alone. An option the task's own command carries, such as `-DskipITs`, is part of the task: tests it switches off do not lower the result.

Saved as `task.json`, the task above is run with:

```bash
uv run sag project https://github.com/apache/commons-cli.git \
  --acceptance-task-file task.json \
  --record
```

**A CI target** is a record of what the official CI job did at that commit: the job, its command, the modules it built and the tests it ran. It is what the Official CI row compares against. It is not proof that SAG ran anything. [`TargetRecord`](src/sag/metrics/target_record.py) defines the format. [`benchmarks/small-ci-10-v1/targets/`](benchmarks/small-ci-10-v1/targets/) holds ten examples, none of them for `commons-cli`: `commons-dbutils`, `commons-jcs`, `commons-net`, `creadur-rat`, `creadur-tentacles`, `creadur-whisker`, `httpcomponents-client`, `httpcomponents-core`, `sling-commons-mime` and `sling-commons-osgi`. A target goes with a task for the same repository and commit. For `commons-dbutils`, the commit, command, JDK and Maven in [`manifest.json`](benchmarks/small-ci-10-v1/manifest.json) give this task, saved here as `dbutils-task.json`:

```json
{
  "schema_version": 1,
  "repo": "apache/commons-dbutils",
  "sha": "e1e2d9edfab8f237aab9e733c6d61e23b35d2079",
  "steps": [
    {"id": "test", "runner": "maven", "cwd": ".", "java_major": 17, "maven_version": "3.9.16",
     "argv": ["mvn", "-B", "-f", "pom.xml", "-V", "clean", "test", "--batch-mode"]}
  ]
}
```

```bash
uv run sag project https://github.com/apache/commons-dbutils.git \
  --acceptance-task-file dbutils-task.json \
  --ci-target-file benchmarks/small-ci-10-v1/targets/commons-dbutils.json \
  --record
```

`--ci-target-file` is optional with a task file; without it the Official CI row reads `not compared`.

For a single command, `--acceptance-command "mvn -B clean verify"` is narrower than a task file. It only tells the CI comparison which command to score: a run of exactly that command from the repository root. The model is not told the command, no commit, JDK or Maven is pinned, and the CI command row and the Summary word stay as they are without a task. To have the command run, put it in `--goal` or use a task file. It takes one literal Maven or Gradle command (a pytest command passes the option's check but produces no CI comparison) and requires `--ci-target-file`; it is scored only when that record names the same repository and commit as the checkout.

When no CI record is supplied, none of its jobs is matched, or the matched job states no module list or test count, the Official CI row says so. A record for a different repository or commit is not refused when the run starts: no comparison score is given for it, but with a pinned task the row still shows this run's module and test counts beside that record's, so check that the target names the task's commit.

### Running SAG inside another framework's container

A benchmark framework usually wants to create the container and the checkout itself and give every agent the same conditions. Two settings exist for that. They are separate switches, usually set together, and neither depends on the other or on whether a task file is given:

```bash
SAG_ADOPT_EXISTING_CONTAINER=true   # work in the running container named sag-<name>; never create, start, stop or remove one
SAG_WEB_SEARCH_ENABLED=false        # no web search or page reading; clone only the run's own repository
```

In this mode SAG refuses a container that is missing or not running, or one built from a different image when `SAG_DOCKER_BASE_IMAGE` is a `sha256:` image id. It checks before the first model turn that the commands it relies on are present in it, uses a checkout that is already there as it is, creates nothing from its image setting and applies no memory or CPU limit. `SAG_ACTION_TOOL_REASONING_EFFORT` and `SAG_PROJECT_USER` are the two other settings such a framework typically fixes.

### Earlier experiment tooling

Most of [`scripts/`](scripts/) is tooling from the experiments run on SAG during 2026: collecting CI evidence, building datasets, and driving comparison runs. [`benchmarks/small-ci-10-v1/`](benchmarks/small-ci-10-v1/) is a frozen set of ten small Apache projects with their official Jenkins CI results, collected in September 2026, and [`scripts/small_ci_bench.py`](scripts/small_ci_bench.py) drives that set. [`docs/benchmark-requirements-v2.md`](docs/benchmark-requirements-v2.md) describes the recording protocol of that period. The `--requirements-file` option of `sag project` belongs to that protocol: it adds the protocol's requirement annotations to a run and needs a task file, a CI target and an explicit `--ref` equal to the task's commit. [`docs/benchmark-dataset.md`](docs/benchmark-dataset.md) describes a separate, larger dataset of that period (98 projects, 113 tasks). The files and run outputs these refer to are not part of the repository.

## Repository layout

| Path | What is there |
|---|---|
| [`src/sag/`](src/sag/) | The Python package. |
| [`webui/`](webui/) | Source of the Workbench frontend (React, Vite, TypeScript). Its build output is committed under `src/sag/web/static/`. |
| [`tests/`](tests/) | The pytest suite, with recorded runs under `tests/fixtures/`. |
| [`website/`](website/) | The landing page at [www.setupagent.work](https://www.setupagent.work), published from the `ui` branch. |
| [`scripts/`](scripts/), [`benchmarks/`](benchmarks/), [`docs/`](docs/) | Development check scripts, experiment tooling, a frozen dataset, and design and protocol documents. |
| [`docker/project-user/`](docker/project-user/README.md) | Description of the image layer that adds an unprivileged project account. |

Where to start reading the code:

| Area | Source |
|---|---|
| Command line and run-end sequence | [`main.py`](src/sag/main.py) |
| The loop, the phases and their gates | [`react_engine.py`](src/sag/agent/react_engine.py), [`phase_gates.py`](src/sag/agent/phase_gates.py), [`phase_transitions.py`](src/sag/agent/phase_transitions.py) |
| Containers and command dispatch | [`docker_orch/`](src/sag/docker_orch/) |
| Tools | [`tools/`](src/sag/tools/) |
| JDK choice and hold, CI facts | [`java_versions.py`](src/sag/tools/internal/java_versions.py), [`java_hold.py`](src/sag/tools/internal/java_hold.py), [`ci_java_versions.py`](src/sag/tools/internal/ci_java_versions.py), [`ci_test_commands.py`](src/sag/tools/internal/ci_test_commands.py) |
| The ledger, receipts and the sealed result | [`control_events.py`](src/sag/agent/control_events.py), [`invocation_receipts.py`](src/sag/agent/invocation_receipts.py), [`verdict_finalizer.py`](src/sag/agent/verdict_finalizer.py) |
| Trajectory, result card, report | [`trajectory/`](src/sag/trajectory/), [`result_card/`](src/sag/result_card/), [`report_document/`](src/sag/report_document/) |
| Pinned tasks and CI comparison | [`acceptance_task.py`](src/sag/agent/acceptance_task.py), [`task_provisioning.py`](src/sag/agent/task_provisioning.py), [`ci_comparison.py`](src/sag/agent/ci_comparison.py), [`metrics/`](src/sag/metrics/) |
| Advisor | [`advisor.py`](src/sag/agent/advisor.py), [`advisor_context.py`](src/sag/agent/advisor_context.py) |
| Workbench server | [`web/`](src/sag/web/) |

## Development

```bash
# Python tests, as CI runs them
uv sync --extra dev
npm ci --ignore-scripts --prefix src/sag/code_runtime
uv run python -m pytest -q

# Workbench frontend: tests, then the bundle
npm ci --prefix webui
npm test --prefix webui
npm run build --prefix webui
```

- Use `python -m pytest`, not bare `pytest`: part of the suite imports from `scripts/` and needs the repository root on the import path.
- One Python test file (`tests/test_code_mode.py`) starts the experimental code runtime with Node.js, which is why CI installs it first (Node 22.19 or newer). Node is not needed to run SAG or to serve the Workbench.
- `npm run build --prefix webui` type-checks and then rewrites `src/sag/web/static/`. That bundle is committed; rebuild it in the same commit as the source change. The Vite dev server has no API behind it, so check frontend changes by building and reloading `sag ui`.
- Recorded runs under `tests/fixtures/trajectory/` and `tests/fixtures/report_document/` are replayed end to end by the tests, so a change to any surface is checked against what real runs recorded.
- Formatting is `black` and `isort` at line length 100.
- `docs/` and files named `Dockerfile` are matched by `.gitignore`; a new file there needs `git add -f`.

CI runs the Python suite, a type check of six of the `src/sag/metrics` modules, and the frontend tests and build, on every push and pull request.

Bug reports and pull requests are easiest to act on with the commit, the command, and the session directory of the run (or its `control_events.jsonl`).

## Status and limits

- The package version is 0.3.0 (June 2026). Everything since then is listed under *Unreleased* in the [changelog](CHANGELOG.md) and has not been tagged as a release.
- Build backends are Maven, Gradle and Python with pytest. Other build systems are not supported.
- CI facts (JDKs, test commands) are read from GitHub Actions workflows only.
- Dependencies are not locked in the repository (`uv.lock` is not committed), so two installs on different days can resolve different versions. `litellm` is the exception and is pinned exactly.
- Token counts are what SAG observed in provider responses. They are not a bill: cached input is not separated and provider-side retries are not visible.
- The Workbench is a local tool without authentication.

## License

[MIT](LICENSE).

## Cite this work

```bibtex
@inproceedings{Wei2026SAG,
  author    = {Wei, Chenhao and Zhao, Gengwu and Ye, Billy and Xiao, Lu and Li, Xinyi},
  title     = {Setup AGent (SAG): A Dual-Model LLM Agent for Autonomous End-to-End Java Project Configuration},
  booktitle = {Proceedings of the 48th International Conference on Software Engineering: New Ideas and Emerging Results (ICSE-NIER '26)},
  year      = {2026},
  address   = {Rio de Janeiro, Brazil},
  publisher = {ACM},
  isbn      = {979-8-4007-2425-1},
  month     = apr,
  doi       = {10.1145/3786582.3786818}
}
```

The paper describes the earlier design, which used a separate thinking model. The code in this repository now runs one model with an optional advisor, and also handles Python projects.
