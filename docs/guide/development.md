# Development

Part of the [SAG documentation](../../README.md#documentation).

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

## Repository layout

| Path | What is there |
|---|---|
| [`src/sag/`](../../src/sag/) | The Python package. |
| [`webui/`](../../webui/) | Source of the Workbench frontend (React, Vite, TypeScript). Its build output is committed under `src/sag/web/static/`. |
| [`tests/`](../../tests/) | The pytest suite, with recorded runs under `tests/fixtures/`. |
| [`website/`](../../website/) | The landing page at [www.setupagent.work](https://www.setupagent.work), published from the `ui` branch. |
| [`scripts/`](../../scripts/), [`benchmarks/`](../../benchmarks/), [`docs/`](../) | Development check scripts, experiment tooling, a frozen dataset, these guides (`docs/guide/`), and design and protocol documents. |
| [`docker/project-user/`](../../docker/project-user/README.md) | Description of the image layer that adds an unprivileged project account. |

Where to start reading the code:

| Area | Source |
|---|---|
| Command line and run-end sequence | [`main.py`](../../src/sag/main.py) |
| The loop, the phases and their gates | [`react_engine.py`](../../src/sag/agent/react_engine.py), [`phase_gates.py`](../../src/sag/agent/phase_gates.py), [`phase_transitions.py`](../../src/sag/agent/phase_transitions.py) |
| Containers and command dispatch | [`docker_orch/`](../../src/sag/docker_orch/) |
| Tools | [`tools/`](../../src/sag/tools/) |
| JDK choice and hold, CI facts | [`java_versions.py`](../../src/sag/tools/internal/java_versions.py), [`java_hold.py`](../../src/sag/tools/internal/java_hold.py), [`ci_java_versions.py`](../../src/sag/tools/internal/ci_java_versions.py), [`ci_test_commands.py`](../../src/sag/tools/internal/ci_test_commands.py) |
| The ledger, receipts and the sealed result | [`control_events.py`](../../src/sag/agent/control_events.py), [`invocation_receipts.py`](../../src/sag/agent/invocation_receipts.py), [`verdict_finalizer.py`](../../src/sag/agent/verdict_finalizer.py) |
| Trajectory, result card, report | [`trajectory/`](../../src/sag/trajectory/), [`result_card/`](../../src/sag/result_card/), [`report_document/`](../../src/sag/report_document/) |
| Pinned tasks and CI comparison | [`acceptance_task.py`](../../src/sag/agent/acceptance_task.py), [`task_provisioning.py`](../../src/sag/agent/task_provisioning.py), [`ci_comparison.py`](../../src/sag/agent/ci_comparison.py), [`metrics/`](../../src/sag/metrics/) |
| Advisor | [`advisor.py`](../../src/sag/agent/advisor.py), [`advisor_context.py`](../../src/sag/agent/advisor_context.py) |
| Workbench server | [`web/`](../../src/sag/web/) |
