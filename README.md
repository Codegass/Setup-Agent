<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/moonstep/digital/readme-dark.png">
  <img src="assets/brand/moonstep/digital/readme-light.png" alt="SAG — Setup Agent. Automating the first step." width="100%">
</picture>

<p align="center">
  <img src="assets/readme/logo.png" width="200" alt="The Setup Agent logo: the first step on the Moon, drawn in characters. An astronaut's boot comes down on the lunar surface beside a fresh boot print, with the Earth above the horizon.">
</p>

<h1 align="center">Setup Agent (SAG)</h1>

<p align="center"><b>Automating the first step: getting a repository to build and its tests to run.</b></p>

<p align="center">
  <a href="https://www.setupagent.work">Website</a> ·
  <a href="https://doi.org/10.1145/3786582.3786818">Paper (ICSE-NIER '26)</a>
</p>

Give Setup Agent (SAG) a repository URL and it clones the project into a fresh Docker container, installs the toolchain it needs (JDK, Maven, Gradle, or Python), builds it, runs its tests, and writes a report of what happened. It supports Maven, Gradle, and Python (`pytest`) projects. Unlike a general coding agent that decides for itself when it is done, SAG checks every "done" claim against actual evidence in the container before moving on.

## Why SAG

- **Evidence-checked progress, not self-reported success.** SAG enforces five phases (provision, analyze, build, test, report) and checks build artifacts, test report files, and command exit codes in the container before closing each phase. Unsupported claims are rejected and the model must keep working.
- **Honest test results.** A run cannot claim "tests passed" when the tests never ran. Every result distinguishes what was measured from what was not, and reports counts of passed, failed, errored, and skipped tests.
- **One sealed record behind every view.** The terminal output, written report, and web UI are all drawn from the same sealed record of the run, so they cannot disagree.
- **A built container ready to use.** The project stays built inside its Docker container afterwards, so you can open a shell straight into it.

## Quick start

You need Python 3.11+ with `uv`, a running Docker daemon, and an API key for any model with native tool calling ([supported models](docs/guide/getting-started.md#what-you-need)).

```bash
git clone https://github.com/Codegass/Setup-Agent.git
cd Setup-Agent
uv sync
cp .env.example .env
```

Edit `.env` to set `SAG_ACTION_MODEL`, `SAG_ACTION_PROVIDER`, and the matching API key, then set up a project:

```bash
uv run sag project https://github.com/apache/commons-cli.git --record
```

This creates the `sag-commons-cli` container, installs the toolchain, builds and tests the project while printing each step, prints a summary of the result, and writes a report under `logs/`. It exits `0` when the result's `Summary` is `success`, otherwise `1`. The built project stays in the container afterwards; remove it with `uv run sag remove sag-commons-cli` (see [Getting started](docs/guide/getting-started.md) for all options).

No API key yet? Inspect the finished run shipped in this repository:

```bash
uv run sag trajectory tests/fixtures/report_document/commons-cli
uv run sag result tests/fixtures/report_document/commons-cli
```

## See it in the browser

```bash
uv run sag ui --port 8765
```

![SAG Workbench showing the apache/commons-cli workspace with build and test results, SAG checks, navigation tabs for Overview, Flow, Tests, Build, Evidence, Logs, and Report, and buttons to launch setups or open a terminal.](assets/readme/workbench.png)

*Open `http://127.0.0.1:8765` to browse containers (workspaces), view build and test results alongside every step, log, and report, launch new setups, or open a terminal; it has no authentication, so keep it on localhost ([The Workbench](docs/guide/workbench.md)).*

## Results

A comparison of SAG with Claude Code and OpenCode across 53 Java projects, all using the same model, is currently running. Results will be published here once it finishes.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/run-dark.svg">
    <img src="assets/readme/run-light.svg" width="100%" alt="How a run works: on the host, one model and an optional advisor run through five phases (provision, analyze, build, test, report). Before closing each phase, SAG checks evidence inside the Docker container, including build artifacts, command exit codes, and test reports.">
  </picture>
</p>

One model does the work through tool calls; SAG's own code runs the five phases in order and checks each "done" claim against the container before moving on. Every project command runs inside the container, while SAG itself runs on your machine. An optional second-opinion model (the advisor) reviews progress from a fresh context; it is on by default and can be switched off. See [How a run works](docs/guide/how-a-run-works.md) for the full walkthrough.

## Documentation

| Guide | What is in it |
|---|---|
| [Getting started](docs/guide/getting-started.md) | Requirements, installation, inspecting the sample run, your first setup, and `sag project` options. |
| [How a run works](docs/guide/how-a-run-works.md) | The five phases and checks, tool calls, Java and Python toolchain selection, and limits. |
| [The record](docs/guide/record.md) | The sealed record and the files written to each session directory. |
| [Reading a result](docs/guide/results.md) | How the result table, `Summary` status, token counts, timing, and written report work. |
| [Commands](docs/guide/commands.md) | Every `sag` command and what each one needs. |
| [The Workbench](docs/guide/workbench.md) | What the local web UI shows, what it can start, and localhost cautions. |
| [Configuration](docs/guide/configuration.md) | Models, API keys, the optional advisor, limits, containers, and logging defaults. |
| [Pinned tasks and official CI](docs/guide/pinned-tasks.md) | Pinning commits and commands, comparing with official CI, and running inside external containers. |
| [Development](docs/guide/development.md) | Running the tests, building the Workbench frontend, and where to start reading the code. |
| [Status and limits](docs/guide/status-and-limits.md) | The current version and what SAG does not do. |

What changed, release by release, is in the [changelog](CHANGELOG.md).

## Citation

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

SAG is released under the [MIT license](LICENSE).
