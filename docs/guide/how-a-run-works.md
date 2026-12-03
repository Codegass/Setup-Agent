# How a run works

Part of the [SAG documentation](../../README.md#documentation).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/run-dark.svg">
    <img src="../../assets/readme/run-light.svg" width="100%" alt="How a run works. On the host, one model, the harness and an optional advisor. The run goes through five phases (provision, analyze, build, test, report), each closed by a gate that checks evidence. Project commands run inside a Docker container, which returns receipts, artifacts and test reports.">
  </picture>
</p>

One model does the work, through native tool calls. Around it, SAG's own controller code (called the *harness* below) owns the order of the phases, grades the model's claims, and does part of the work itself. An optional *advisor* gives a second opinion and nothing else.

## Five phases, each closed by a check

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

## What the harness does without asking the model

- Runs the repository survey and hands the model the facts it found.
- With a [pinned task](pinned-tasks.md#pinned-tasks-and-official-ci), checks out the pinned commit and installs the pinned JDK and Maven before the first model turn.
- With a pinned task, closes the test phase itself when the task's commands have already run to completion and no test failed or errored.
- Writes the report on a clean run with no model turn at all. The model is asked only when the run left the clean path, and then only for notes the record cannot hold.
- Keeps iterations in reserve for later phases, so one phase cannot use up the iterations the report needs. If provision, build or test would use up that reserve, the harness closes the phase with a claim derived from the evidence. Analyze is not closed this way: the model is told to close it, and a run that never does is aborted at the iteration limit. The tool-call limit and the time limit can also abort a run before the report phase; the host then still writes the report file from the record.
- Waits on long-running commands (see [Long commands and limits](#long-commands-and-limits)).

## Tools the model has

| Tool | Role |
|---|---|
| `project` | Clone the repository, install one JDK, Maven distribution or set of system packages per call, and switch between installed toolchains. |
| `build` | Run a Maven, Gradle or pytest command. The usual form is `build(command="mvn -B clean verify", working_directory=…)`; the backend is taken from the command's first word, or from the build files in the directory. Other runners are refused. |
| `bash` | Run a shell command in the container. A plain `mvn` or `gradle` command typed here is routed through the build runner and gets the same receipt. |
| `file_io` | Read (by line range), write and list files. |
| `search` | Look up stored tool output, search file contents and names, read a background job's log, and search the web or read a page. |
| `advisor` | Ask for a second opinion, with an optional question. |
| `phase` | Claim that a phase is done or blocked, or leave a working note. |
| `report` | Deliver the report in the container, with the model's own summary, once the evidence is sealed. When the run ends the host replaces that file with its own rendering of the record (see [The report](results.md#the-report)). |

Every Maven, Gradle and pytest command that goes through the build runner writes one *receipt* in the container (a pytest command typed into `bash`, or a build started from a shell script, does not): the command, its working directory, its exit code, the test report files it wrote or changed, each with a hash of its content, the commit, and the toolchain it ran on. A receipt is written once and never edited. Large tool output is stored in full and can be read back through `search`, so the model is not limited to the excerpt it was shown.

The advisor starts from a fresh context and returns text. It cannot run commands, change the project, or decide a result. By default the harness consults it once each time the run enters build and test, and the model may call it at any time. If the advisor is off, over its per-phase cap, or its provider fails, the run simply continues.

## Toolchain choices

**Java for Maven projects.** The survey picks one JDK, in this order: the newest LTS release (8, 11, 17, 21, 25) that the project's own CI builds and tests on; otherwise the version a version file names (`.java-version`, `.sdkmanrc`, `.tool-versions`); otherwise the newest LTS release inside the range the build declares. Only GitHub Actions workflows are read. Jenkins, Travis, Azure Pipelines, CircleCI and GitLab CI files are not.

The survey runs after provision, so its choice can differ from the JDK the model installed there. The survey's JDK is then *held*: before each build SAG installs it if it is missing and makes it the active JDK again, whatever the model installed or activated in between, until a build on it has failed. This is the usual reason a build runs on a different JDK than the one the model had just installed or activated. After such a build, `java -version` shows the held JDK. The build result says so (`[pre-flight] This build runs on Java N: …`), and the state is kept in `/workspace/.setup_agent/java_hold.json`. A pinned task's JDK takes precedence over the survey's choice. Builds started through a shell script or with an inline `JAVA_HOME=` are not held.

**Gradle projects** run on the Java version their build file names.

**Maven itself** is installed by SAG when it is missing, from the Apache archive. SAG installs only these releases: 3.3.9, 3.5.4, 3.6.3, 3.8.8, 3.9.9, 3.9.11 and 3.9.16. The default is 3.9.9. When the project's wrapper or its required-version rule asks for another version, SAG picks the release from that list that fits, which is not always the exact version asked for (a wrapper that names 3.9.6 gets 3.9.9).

**Python projects** get a virtual environment at `./.venv`, dependencies installed with the project's own installer, and pytest results as JUnit XML. SAG can provision Python 3.8 to 3.13.

## Long commands and limits

A build or test command that is still running after 15 minutes is not killed. It is handed to the harness, which waits for it: no model or advisor turn runs until the command has ended and its receipt is written. A command that shows no progress for 10 minutes (no new output, no new files in the build tree) is checked and, if it really is stuck, ended by the harness. A `bash` command SAG recognises as long-running (`make`, `apt-get install`, `git clone` and the like) is handed over the same way when its own timeout runs out, or after 15 minutes if that comes first. Any other `bash` command is killed at its timeout, 60 seconds unless the model asks for more.

A run stops at 50 iterations, 150 tool calls or 2 hours, whichever comes first. An iteration is one model response; it can ask for several tool calls, and each call is one turn in the trajectory. The 2 hours count from the start of the `sag` command. All of these are [settings](configuration.md#configuration).

## What runs where

| On the host | In the container |
|---|---|
| The loop, the model and advisor requests, web search and page reads, the record, and the final report. | Every project command, through `docker exec`. The checkout, the toolchain, the build output and the receipts. |

By default every command in the container runs as root. Some test suites behave differently as root (file-permission tests, for example), so `SAG_PROJECT_USER` can name an unprivileged account for the project's own commands while SAG's control work stays root.
