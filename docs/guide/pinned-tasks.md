# Pinned tasks and official CI

Part of the [SAG documentation](../../README.md#documentation).

By default SAG decides for itself what to build and test, using what it finds in the repository. During the survey it also reads the project's GitHub Actions workflows: the JDKs CI builds and tests on feed the [JDK choice](how-a-run-works.md#toolchain-choices), and the commands CI runs its tested builds with are shown to the model as observed facts, not as instructions.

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

A task has 1 to 32 steps. `runner` is `maven`, `gradle`, `native` (an executable inside the repository, called as `./…`) or `shell` (any other command). SAG cannot yet confirm that a `shell` step completed, so a task that contains one never reads `passed` and its [Summary word](results.md#reading-a-result) is `partial` at best. `java_major` (for `maven` and `gradle` steps) and `maven_version` (for `maven` steps) are optional. Unknown fields are rejected. With a task, the steps are added to the model's goal as required work, the pinned commit is checked out (a `--ref`, if given, must equal it), the pinned JDK and Maven are enforced on the matching builds, and the Summary word follows the pinned command alone. An option the task's own command carries, such as `-DskipITs`, is part of the task: tests it switches off do not lower the result.

Saved as `task.json`, the task above is run with:

```bash
uv run sag project https://github.com/apache/commons-cli.git \
  --acceptance-task-file task.json \
  --record
```

**A CI target** is a record of what the official CI job did at that commit: the job, its command, the modules it built and the tests it ran. It is what the [Official CI row](results.md#reading-a-result) of the result card compares against. It is not proof that SAG ran anything. [`TargetRecord`](../../src/sag/metrics/target_record.py) defines the format. [`benchmarks/small-ci-10-v1/targets/`](../../benchmarks/small-ci-10-v1/targets/) holds ten examples, none of them for `commons-cli`: `commons-dbutils`, `commons-jcs`, `commons-net`, `creadur-rat`, `creadur-tentacles`, `creadur-whisker`, `httpcomponents-client`, `httpcomponents-core`, `sling-commons-mime` and `sling-commons-osgi`. A target goes with a task for the same repository and commit. For `commons-dbutils`, the commit, command, JDK and Maven in [`manifest.json`](../../benchmarks/small-ci-10-v1/manifest.json) give this task, saved here as `dbutils-task.json`:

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

## Running SAG inside another framework's container

A benchmark framework usually wants to create the container and the checkout itself and give every agent the same conditions. Two settings exist for that. They are separate switches, usually set together, and neither depends on the other or on whether a task file is given:

```bash
SAG_ADOPT_EXISTING_CONTAINER=true   # work in the running container named sag-<name>; never create, start, stop or remove one
SAG_WEB_SEARCH_ENABLED=false        # no web search or page reading; clone only the run's own repository
```

In this mode SAG refuses a container that is missing or not running, or one built from a different image when `SAG_DOCKER_BASE_IMAGE` is a `sha256:` image id. It checks before the first model turn that the commands it relies on are present in it, uses a checkout that is already there as it is, creates nothing from its image setting and applies no memory or CPU limit. `SAG_ACTION_TOOL_REASONING_EFFORT` and `SAG_PROJECT_USER` are the two other settings such a framework typically fixes.

## Earlier experiment tooling

Most of [`scripts/`](../../scripts/) is tooling from the experiments run on SAG during 2026: collecting CI evidence, building datasets, and driving comparison runs. [`benchmarks/small-ci-10-v1/`](../../benchmarks/small-ci-10-v1/) is a frozen set of ten small Apache projects with their official Jenkins CI results, collected in September 2026, and [`scripts/small_ci_bench.py`](../../scripts/small_ci_bench.py) drives that set. [`docs/benchmark-requirements-v2.md`](../benchmark-requirements-v2.md) describes the recording protocol of that period. The `--requirements-file` option of `sag project` belongs to that protocol: it adds the protocol's requirement annotations to a run and needs a task file, a CI target and an explicit `--ref` equal to the task's commit. [`docs/benchmark-dataset.md`](../benchmark-dataset.md) describes a separate, larger dataset of that period (98 projects, 113 tasks). The files and run outputs these refer to are not part of the repository.
