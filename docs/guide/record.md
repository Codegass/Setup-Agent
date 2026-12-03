# The record

Part of the [SAG documentation](../../README.md#documentation).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/record-dark.svg">
    <img src="../../assets/readme/record-light.svg" width="100%" alt="One record, three views. The ledger control_events.jsonl and the sealed verdict.json are read by two derivations, the trajectory and the result card, which feed the terminal, the written report and the Workbench.">
  </picture>
</p>

A run's record has two parts:

- The **ledger**, `control_events.jsonl`. The [harness](how-a-run-works.md#how-a-run-works) appends to it on the host as the run goes: every tool call the model asked for, every result, every phase claim and its grading, and each turn's own time and token counts.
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
