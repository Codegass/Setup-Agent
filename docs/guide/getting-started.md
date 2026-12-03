# Getting started

Part of the [SAG documentation](../../README.md#documentation).

## What you need

- Python 3.11 or newer (SAG is tested on 3.12), and [`uv`](https://docs.astral.sh/uv/).
- Docker: a running daemon and the `docker` command on your `PATH`.
- An API key for a model with native tool calling that SAG recognises. SAG sends the model its tools only when the provider is `anthropic`, `azure`, `deepseek`, `groq`, `ollama` or `ollama_chat`, or the model name contains `claude`, `gpt`, `o1` or `o4`, and when LiteLLM lists that model as supporting function calling. Any other model is not refused at startup, but it gets no tools and cannot act: the run is aborted after its second reply without a tool call.

## Install

```bash
git clone https://github.com/Codegass/Setup-Agent.git
cd Setup-Agent
uv sync
uv run sag version
```

Run every `sag` command from the repository root. SAG reads `.env` from the directory it is started in and writes its `logs/` directory there.

## Look at a finished run first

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

This is the same stream a live run prints: one band per phase, one line per turn (what was called, what came back, how long it took), and a closing line when a phase ends. `uv run sag result tests/fixtures/report_document/commons-cli` prints the run's result card, which is explained under [Reading a result](results.md#reading-a-result).

The record is from September 2026, and a run today differs from it in places. For example, SAG now picks the JDK from the project's own CI (see [Toolchain choices](how-a-run-works.md#toolchain-choices)). The advisor line in provision (#2) was the model's own call. The harness itself consults the advisor by default only when the run enters build (#11) and test (#14), in this record and today.

## Run your own

```bash
cp .env.example .env
```

Edit `.env`: set `SAG_ACTION_MODEL`, `SAG_ACTION_PROVIDER` and the matching API key (see [Configuration](configuration.md#configuration)). Then start with a small project:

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
| `--acceptance-task-file`, `--ci-target-file`, `--acceptance-command`, `--requirements-file` | Fix the commands in advance and compare with official CI. See [Pinned tasks and official CI](pinned-tasks.md#pinned-tasks-and-official-ci). |

If the container already exists, `sag project` does not run again: it points you to `sag run` and exits `0`. Continue in the container with `uv run sag run sag-commons-cli --task "…"`, or remove it with `uv run sag remove sag-commons-cli` and start over.

## Open the Workbench

```bash
uv run sag ui --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The frontend is bundled with the package, so Node.js is not needed. See [The Workbench](workbench.md#the-workbench).
