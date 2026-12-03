# Reading a result

Part of the [SAG documentation](../../README.md#documentation).

`sag result` prints a run's result card: the run stated as seven rows in a fixed order. For example:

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

This is the card of the recorded run in [Getting started](getting-started.md#look-at-a-finished-run-first). Its `Record` line appears only for records made before the current result format.

| Row | What it answers |
|---|---|
| **CI command** | With a [pinned task](pinned-tasks.md#pinned-tasks-and-official-ci): did the pinned command run to completion and exit 0, at the pinned commit, on the pinned Java and Maven, with the sources unchanged? Reads `passed`, `failed`, `did not finish` or `unavailable`, with the steps that passed and the first one that did not. Without a pinned task it reads `not supplied`. |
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

## The report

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
