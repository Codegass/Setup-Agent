<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/logo-dark.png">
    <img src="assets/readme/logo-light.png" width="180" alt="The Setup Agent logo: an astronaut's boot taking a step, drawn in characters.">
  </picture>
</p>

<h1 align="center">Setup Agent (SAG)</h1>

<p align="center"><b>Automating the first step: getting a repository to build and its tests to run.</b></p>

<p align="center">
  <a href="https://www.setupagent.work">Website</a> ·
  <a href="https://doi.org/10.1145/3786582.3786818">Paper (ICSE-NIER '26)</a>
</p>

## The problem

Before anyone can work on a repository, someone has to get it to build and its tests to run: find the JDK or Python it needs, install the build tool it expects, work through the build until it passes, and run the tests. This first step is manual, and it is different for every project.

An LLM agent can do this work. But an agent left to itself also decides when it is finished, and it can report a working setup when the build produced nothing or the tests never ran.

SAG does the first step and does not take the model's word for it. It takes a repository URL, clones the repository into a fresh Docker container, installs the toolchain the project needs, builds it, runs the tests, and writes down what happened. The run is split into five phases, and each time the model says a phase is done, SAG checks that claim against what is physically in the container before the run moves on. It works with Maven, Gradle and Python (pytest) projects.

## Quick start

You need Python 3.11 or newer with [`uv`](https://docs.astral.sh/uv/), a running Docker daemon, and an API key for a model with native tool calling ([which models work](docs/guide/getting-started.md#what-you-need)).

```bash
git clone https://github.com/Codegass/Setup-Agent.git
cd Setup-Agent
uv sync
cp .env.example .env
```

Edit `.env`: set `SAG_ACTION_MODEL`, `SAG_ACTION_PROVIDER` and the matching API key. Then set up a small project:

```bash
uv run sag project https://github.com/apache/commons-cli.git --record
```

This creates the container `sag-commons-cli` from `ubuntu:24.04`, runs the setup while printing one line per tool call, and ends by printing a table of the result (the *result card*) and writing a report into a session directory under `logs/`. The command exits `0` when the card's `Summary` row reads `success`, otherwise `1`. The container keeps running afterwards, with the project built inside it; `uv run sag remove sag-commons-cli` removes it.

No API key yet? The repository ships the record of one finished run, which you can read right away:

```bash
uv run sag trajectory tests/fixtures/report_document/commons-cli
uv run sag result tests/fixtures/report_document/commons-cli
```

To look at runs in the browser, start the local Workbench and open [http://127.0.0.1:8765](http://127.0.0.1:8765):

```bash
uv run sag ui --port 8765
```

[Getting started](docs/guide/getting-started.md) walks through each of these steps and the options of `sag project`.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/run-dark.svg">
    <img src="assets/readme/run-light.svg" width="100%" alt="How a run works. On the host, one model, the harness and an optional advisor. The run goes through five phases (provision, analyze, build, test, report), each closed by a gate that checks evidence. Project commands run inside a Docker container, which returns receipts, artifacts and test reports.">
  </picture>
</p>

One model does the work, through native tool calls. Around it, SAG's own controller code (the *harness*) owns the order of the phases, grades the model's claims, and does part of the work itself. An *advisor*, a separate model request that starts from a fresh context, gives a second opinion and nothing else; it is on by default and can be switched off. Every project command runs inside the container; SAG itself runs on the host.

A run goes through five phases in a fixed order: provision, analyze, build, test and report. The model chooses its own tool calls inside a phase and ends it by claiming that the phase is done or blocked. The claim alone does not move the run on: a *gate*, a check in SAG's code, first compares it with the evidence, such as the checkout, the build artifacts and the test report files.

A claim that says no more than the evidence shows is accepted. A claim stronger than the evidence is rejected, and the model stays in the same phase with the facts the gate found.

Three things follow from this design:

- **The model does not grade itself.** Every Maven, Gradle and pytest command that goes through SAG's build runner leaves a *receipt* in the container: the command, its exit code and the test report files it wrote, each with a hash of its content. The gates read receipts, artifacts and reports, not the model's description of them.
- **One record behind every view.** The harness keeps a ledger of every call, result and grading, and the result is sealed, written once, before the report is written. The terminal output, the written report and the Workbench are rendered from that one record, so they cannot describe the same run differently, and the report cannot change the result.
- **A result says what was measured and what was not.** The result separates what the project did (its build, its tests) from what SAG could not confirm, and it never prints a zero where nothing was measured. A test phase closed as `success` means the tests ran to completion, not that they all passed; the counts of passed, failed, errored and skipped tests are carried into the result as facts.

[How a run works](docs/guide/how-a-run-works.md) has the full description.

## Documentation

| Guide | What is in it |
|---|---|
| [Getting started](docs/guide/getting-started.md) | Requirements, installation, a recorded run to read first, your own first run, the options of `sag project`. |
| [How a run works](docs/guide/how-a-run-works.md) | The phases and their gates, what the harness does on its own, the model's tools, how the JDK and Maven are chosen, how Python projects are set up, long commands and limits. |
| [The record](docs/guide/record.md) | The ledger and the sealed result, and the files in a session directory. |
| [Reading a result](docs/guide/results.md) | The result card row by row, how the Summary word is decided, tokens and time, the report. |
| [Commands](docs/guide/commands.md) | Every `sag` command and what each one needs. |
| [The Workbench](docs/guide/workbench.md) | The local web application: what it shows, what it can start, and two cautions. |
| [Configuration](docs/guide/configuration.md) | Settings and their defaults: models and keys, the advisor, limits, containers, logging. |
| [Pinned tasks and official CI](docs/guide/pinned-tasks.md) | Fixing the commit and the commands in advance, comparing with an official CI job, and running SAG inside another framework's container. |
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
