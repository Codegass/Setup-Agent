# The Workbench

Part of the [SAG documentation](../../README.md#documentation).

`sag ui` serves a local web application that shows the same [record](record.md#the-record) as the command line, per workspace, and can also start work.

- **Workspaces** are the Docker containers named `sag-*`, running or stopped. Docker must be running for the list to appear at all.
- **A run** is shown as a result band (this run's build and tests first, then the pinned task and the CI comparison when they were supplied, SAG's checks, how the run ended, and the Summary), followed by tabs: **Overview** (time, tokens, anything needing attention, per-module breakdown), **Flow** (every turn with its call, result and grading, under per-turn strips of tokens and duration), **Tests** and **Build**, and, when the run has something for them, **Official CI**, **Evidence**, **Logs** and **Report**.
- **Actions:** *Launch setups* starts one or several `sag project` runs, *New task* runs a follow-up task in a workspace, *Terminal* opens a shell in its container, and workspaces can be deleted.

Start `sag ui` from the directory that holds `logs/`, or set `SAG_LOG_DIR`, so the Workbench finds the session directories.

Two cautions:

- The Workbench API has no authentication, and it can start runs, run tasks and delete containers. Keep it on `127.0.0.1` (the default) unless you know who can reach it.
- `sag ui --demo` shows one sample workspace without reading Docker, but only the reading is a demo. The buttons still act on your machine, and the sample workspace has the same name as the container created in [Getting started](getting-started.md#run-your-own), `sag-commons-cli`.
