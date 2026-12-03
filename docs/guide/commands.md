# Commands

Part of the [SAG documentation](../../README.md#documentation).

Global options go before the command: `--verbose` (debug log on the console and in `debug_verbose.log`), `--log-level`, `--log-file`. Container arguments are the full container name, such as `sag-commons-cli`.

| Command | What it does |
|---|---|
| `sag project REPO_URL` | Set up a repository in a new container. Options are listed in [Getting started](getting-started.md#run-your-own). |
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
