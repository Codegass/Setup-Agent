# Changelog

All notable changes to Setup-Agent (SAG) are documented here.

## [Unreleased]

This iteration rebuilds every surface a run has — the terminal, the written
report, and the Workbench — on two shared derivations of one record, so the
three cannot describe the same run differently.

### The README is rewritten from the code, and the test suite runs clean on CI again (2026-12-02)

- **The README describes the system as it is now.** The old one still
  described a separate thinking model, options that no longer exist and a
  report the model wrote. The new one was written from the code and then
  checked against it sentence by sentence; 49 statements were corrected in
  that check. Where the program itself behaves poorly, the README says so:
  `sag result CONTAINER` cannot print a card on its own, `sag run` exits 0
  after two kinds of error, and an unreadable setting ends in a Python error
  rather than a message.
- **The README is short, and the reference is in guides.** The README
  holds the problem SAG solves, a quick start and how a run works. The
  rest (commands, configuration, the record, reading a result, pinned
  tasks, development) is in ten guides under `docs/guide/`, which the
  README lists.
- **A logo and two figures, drawn in the website's language.** The logo
  is the website's first step on the Moon, drawn in characters: a boot
  coming down beside a boot print, the Earth above the horizon. The
  figures are "One run, five phases" and "One record, three views", each
  in a light and a dark variant. Their sources and the script
  that builds them are in `assets/readme/src/`. GitHub shows a README
  image without loading web fonts, so the diagrams are built with every
  glyph as an outline.
- **`.env.example` lists the settings that exist.** The thinking-model
  section and the settings with no effect are gone.
- **Python 3.11 is the oldest supported version.** `pyproject.toml` said
  3.10, but a turn's timestamps end in `Z` and are read back with
  `datetime.fromisoformat`, which accepts that only from 3.11: on 3.10 no
  turn record would have been sealed.
- **Three kinds of test no longer depend on the machine they run on.** CI
  had failed on every push since late October, 28 tests at the last count.
  The trajectory command's tests passed `mix_stderr` to click's test
  runner, which click 8.2 removed; they now read `stdout` and `stderr` by
  name on every release. One report test asserted an hour without naming a
  time zone. Two tests ran `rg` through a real shell, which the CI machine
  did not have; CI now installs it, and a machine without it skips that
  reading.
- **Three failures that only Linux showed.** With the above fixed, three
  tests still failed on CI and passed on macOS. Two were real defects.
  The validator sent its container probes in batches cut by count alone,
  so a batch of long commands could exceed the 128 KiB that Linux allows
  for one argument and the whole batch failed to start; a batch now also
  ends before its script passes 64 KiB. The Workbench terminal closed its
  exec socket through a worker thread, and when the connection's task was
  already cancelled the close never ran and the socket stayed open; it is
  now closed directly. The third was a test double that always rewrote
  `base64 -w 0` to the macOS form, which on Linux wraps its output; it now
  rewrites only where the host's `base64` needs it.

### Fewer container commands, after review (2026-11-21)

- **The survey's batched reads stop where the byte budget stops.** The
  document map fetched a prefix of every file it might index before it
  looked at the 8,000,000-byte total budget, so a checkout of large text
  files could pull about 205 MB, in more commands than before, for the same
  map. It now asks one batch at a time and only while two files' worth of
  budget is left; every file a batch opens is one the one-by-one read would
  have read, under the same bound, and the last stretch of the budget is
  read file by file as before.
- **A container where the overlay check cannot run stops trying.** The
  check that a reused overlay reading is still current uses
  `/usr/bin/sha256sum`. Where it is missing, every reused command stopped,
  read the file again and ran: three commands where there had been two. Now
  the first such stop that finds the file unchanged ends reuse on that
  container for the rest of the run: one command more per run, not per
  command.
- **The overlay check is silent, and its stop is told from its own output.**
  If the file vanished between the check's two steps, the shell's complaint
  reached stderr and the command, which had not run, was returned as failed
  with the stop's text as its output. The check's stderr now goes nowhere,
  and the stop is recognised by its status and stdout alone.
- **The other per-module probes are asked together too.** The reactor walk's
  `realpath -e` (369 in struts-examples, 381 in the large iotdb attempt) is
  now asked one level at a time, each child's directory and `pom.xml` in one
  command; the expected-artifact checks (class counts, `test -f`, jar
  listings) and the "does this module have any test report" `find` are one
  command each. A probe the shell answers with an error, such as an unquoted
  module name with a space, still runs on its own, as it did.
- **A probe answer is taken once, even across nested batches**, and an answer
  asked for but never taken is not served after its batch ends.

### SAG's own time per run, second round: the same facts from far fewer container commands (2026-11-20)

- **The environment overlay is read once per stretch.** Every project command
  read `env_overlay.json` from the container before it ran: 8,245 of the six
  recorded attempts' commands, 418 s. The phase-close validations, the survey,
  the module-graph walk, the report and one toolchain resolution now each run
  as a stretch: its first command reads the file, the later ones reuse that
  reading. The host check of the bytes still runs for every command. A
  reused reading is never trusted blindly: each such command first checks, in
  the same container process, that the file still holds exactly those bytes,
  and if not (a process the model left running wrote it, or the check cannot
  run) nothing of it runs and it reads the file again and runs as before. The
  reading also ends when the model's tool call starts or ends, when a job
  starts or is looked at, on SAG's own overlay write, on an error, and when
  the held bytes no longer pass the host check. A command that drops to the
  project user never reuses a reading, and a read that decides something
  other than a command's environment always reads the file itself.
- **Test report files are read together, and an unchanged one is not read
  again.** The module scan read each surefire, failsafe or Gradle report with
  its own `cat` (plus its overlay read), at the build close and again at the
  test close: 560 in one attempt. All modules' reports are now read in a few
  commands of at most 512,000 bytes of content each, and each file's text is
  exactly what its own `cat` returned, including the orchestrator's cut of a
  long output. At a later close the files read before are asked their size
  and digest in one command; an unchanged one is not read again. A file over
  the bound, one that cannot be read, a name the `cat` would quote another
  way, or a batch whose answer does not verify is read with `cat` as before.
- **The survey reads its files in batches.** The document map and the claim
  rereads read one bounded prefix per process (1,323 commands, 165 s). They
  now read as many files per command as fit in 512,000 bytes of content, with
  the same per-file bound, the same extra byte, digest and base64 framing;
  the map, its fingerprint and the claims are the same bytes. A file the batch
  cannot answer is read on its own, where an unreadable file stays unreadable.
- **A phase close's per-module probes are asked once per kind.** The class
  and jar counts, the report-directory and test-source checks of the module
  scan, and the `pom.properties`, `src/main/java` and source-count probes of
  the expected-artifact walk were one command each per module (768 in the
  recorded struts-examples attempt). Each kind is now one command that runs
  every module's probe with its own shell and keeps its output and exit
  status apart; each answer is the one its own command gave. A probe that
  wrote to stderr or exited other than 0 or 1 runs on its own.
- **One toolchain resolution asks each executable once.** Finding Maven
  under `/opt` and again on `PATH` ran `mvn -version` (about 0.9 s) and
  `test -x` twice for the same file. Within one resolution each is asked
  once; a new resolution asks again. The other `mvn -version` before a launch
  (the launch's own check in the project directory) asks another question
  and is unchanged.

### The CI's test commands as facts, closing what the review check left open (2026-11-20)

- **A quoted `<(` cannot reach a shell.** The command check let a quoted
  mark through when the command holding it was a text reader, whatever read
  that command's output: `echo 'cat <(…)' | bash` ran the mark as code. Now
  every command of the line must be a text reader or a text filter (`head`,
  `tail`, `wc`, `cut`, `tr`, `uniq`, `nl`, `cat`), and output may go only to
  another file descriptor or to `/dev/null`, never to a file. A line
  continuation inside a mark (`<\` then a line break then `(`) is read as
  bash reads it and refused.
- **No axis sentence for steps that pick an environment.** When the axis
  whose values select a job's steps is also what the job's `runs-on`, its
  `container`, a step's `shell` or a setup action's `with:` is taken from,
  each run of the job takes one of those steps, so the sentence "in CI every
  value runs, so this job's test run is all of its steps together" is not
  said, and the steps are listed with their guards.
- **One job stays within the bounds.** A job keeps the values of at most 4
  axes, those of its recorded steps, and the compact copy keeps only those
  of the steps it shows. Past 8,000 bytes with one job left, that job keeps
  4 values per axis, then one step, then one command, with every total kept;
  a compact copy handed back is bounded again. The test entry says why an
  axis's values were not read only for the steps it shows.
- **The directory a command runs in is never a placeholder or a guess.** A
  `cd` to a `${{ }}` expression is shown as written; a `cd` inside a subshell
  `( )` ends with it; after `cd -`, `pushd` or `popd` a command runs "in a
  directory SAG did not follow" until a `cd` to an absolute path; a relative
  `cd` is appended to a `working-directory` that holds an expression.
- **The analyze line's counts come before the job it names.** The commands
  or steps that could not be read, the workflows that could not be read and
  the calls not followed are said before the matrix-axis job, so the brief's
  300-character cap never removes them.

### The CI's test commands as facts, after review (2026-11-20)

- **A workflow that runs no build is no longer "could not be read".** A
  command counted as a `${{ }}` expression when a word after an assignment
  was one (`response=$(timeout ${{ vars.T }} curl …)`), and a line of a
  quoted argument could start a command. Scripts are now split only at
  separators outside quotes and command substitutions, a comment is dropped,
  a here-document's body is not a command, and a command is an expression
  only when its command word is one. A script for another shell (the step's
  `shell`, the defaults', or PowerShell on a runner named as a Windows one)
  is not read as a POSIX one. A command cut at a quoted `|` or `;`, or with
  its quoting left open, is now whole or marked as cut.
- **What was not read is said.** A job whose command is an expression is
  counted and named beside the recorded jobs ("N commands or steps could not
  be read"); every `uses: ./…` SAG does not read is named as not followed;
  the analyze line says how many calls were not followed instead of "none
  found" alone; and when no command is on record anywhere, the actions a
  job calls from elsewhere (other than GitHub's own) are named too.
- **The sentence about a matrix axis is said only when it is true.** It needs
  every listed step of the job guarded by one equality between the same axis
  of the job's literal matrix and a literal, comparing at least two of its
  values. Steps that are alternatives (`!matrix.flag` / `matrix.flag`, `== 25`
  / `!= 25`), an unguarded step beside guarded ones, guards that name a
  second axis or another condition, and an axis the job has no literal
  matrix for get their guards listed and nothing more. The analyze line names
  such a job only when it ranks first, with its trigger. Values past the 16
  shown are counted ("and 4 more").
- **Bounded work and size.** The reader stops at 500 jobs per workflow, 500
  steps per job and 20,000 steps in all, as the JDK reader does, and a
  workflow it stopped in could not be read in full (what was read is kept).
  The compact copy keeps 4 steps of a job and 3 commands of a step, holds an
  axis's values once per job, and stays under 8,000 bytes by dropping its
  last jobs; the fact sheet leaves the key out rather than every fact.
- **Each command says where it runs** (`working-directory`, the defaults, a
  `cd` before it) and any `continue-on-error`; a job id is one line, at most
  60 characters, so a workflow file cannot write lines of its own; a long
  guard is cut in the middle, so the value that tells steps apart stays in
  sight; the "more jobs" count no longer includes hidden steps of shown jobs.
- **A re-survey after a build no longer keeps the profiles open.** A survey
  that finds the same POMs and `.mvn/` files on the same commit carries the
  whole-project fingerprints of the earlier surveys it agrees with
  (`survey.same_maven_inputs_config_fingerprints`), and the receipt check
  before the Maven reading accepts a last build dispatched under one of
  them. The digest reads file names NUL-separated, so a POM whose path holds
  a space is in it.
- **The command check lets through only what it reads exactly.** A `<(` or
  `>(` passes only inside quotes of a command with no comment, `${`, escape,
  line break, grouping, command substitution, here-document, ANSI-C string,
  changed `PATH` or alias, and only as an argument of a text reader (`grep`,
  `egrep`, `fgrep`, `rg` without `--pre`, `echo`, `printf`). A comment, a
  quoted `${x#'"'}` pattern, a string handed to `bash -c`, `eval`, `xargs`
  or `find -exec`, and a quoted mark beside an unquoted one are refused, as
  they were before the first version of this change.
- **Two sentences made true.** A relative `<file>` path with a property in
  it (`conf/${env.name}.properties`) keeps the "each module's own directory"
  reason. The run-clock line says when a run start was handed over and not
  used (later than now, or not a time), says "no wall-clock cap is applied"
  for a cap of 0, below 0 or none, and can never stop a run.

### The CI's test commands as surveyed facts, and "unchanged since the survey" for Maven (2026-11-20)

- **The survey records the commands the CI runs its tests with.** For every
  GitHub Actions workflow it already reads for the CI's JDKs, the survey now
  records how it is triggered and, for each job that runs a tested build, the
  commands of each step that launches Maven or Gradle with a goal that
  reaches the tests (as written, cut at 200 characters with a mark), the
  step's own `if:`, and, when that `if:` or the job's names a matrix axis,
  the axis and its values (the list, plus `include`, minus `exclude`, or why
  they could not be read). A step whose command carries an option that
  switches tests off is listed as written beside the others: a POM can read
  such an option its own way. Each workflow is in one of three states —
  commands recorded, read with none found, could not be read (not parsed,
  too large, or a command that is a `${{ }}` expression) — and "could not be
  read" never reads as "none". Reusable workflows and local actions SAG does
  not follow are named. The record is the fact sheet's `ci_test_commands`
  (survey facts version 19, so an older record is surveyed again). It makes
  no claim about which command is "the" CI command.
- **The test entry lists them.** The worker's test-entry message and the
  advisor's "RECORDED FACTS AT TEST ENTRY" carry the same lines: the
  commands on record with their job and guard, workflows run on a push or a
  pull request first, at most two jobs and four steps, how many more there
  are, and which workflows could not be read. When a job's steps are
  selected by values of one matrix axis, one sentence says that in CI every
  value of the axis runs, so that job's test run is all of those steps
  together, not any one of them. In one attempt the worker had read such a
  job, ran one of its two steps as "the" test command, and no longer had the
  guards in view when it did. The analyze brief has one line about them,
  with its own 300 characters beside the other survey lines. With a pinned
  task none of these show the CI's commands: the task stays the only
  authority.
- **A build's own output no longer counts as a changed build configuration
  for the Java requirement.** The reading of the Java requirement's open
  Maven profiles from the last build compared the whole-project survey
  fingerprint first, so a git-ignored `pyproject.toml` a build generated
  kept the profiles open, and the outcome depended on whether a re-survey
  happened to run before the last build. The survey now records a digest of
  what that reading depends on — the POMs and the configuration files
  directly in `.mvn/` (not `.mvn/wrapper/` or a build extension's state
  there) — and the reading compares that. A changed POM or `.mvn/` file
  still keeps the profiles open with the same reason; an older record
  without the digest behaves as before.
- **Four small repairs.** A `<file>` activation whose path is not under the
  module's directory (an absolute path, `${user.home}/…`) in a build with
  modules now says "whether '…' existed for the build's user when the build
  started is not known" instead of naming each module's own directory. The
  command check no longer refuses a quoted pattern that begins with `<(`
  (`grep -n -E '<(a|b)' pom.xml`); an unquoted `<(` or `>(`, one after an
  escaped quote or between quoted parts, and any with a command
  substitution, a here-document or an ANSI-C string in the command are
  refused as before. The engine logs one INFO line with the run start it
  uses, where it came from, the wall-clock cap and the hold deadline. The
  test gate's clause reads "the tests of 1 module that declares tests were
  switched off".

### A test command that switches off a module's tests, in a pinned run (2026-11-20)

- **The pinned task's own option is the task's scope, not a shortfall.** In
  a run bound to a pinned task, an option that the task's own Maven command
  carries (`mvn verify -DskipITs`, say) switches off what the task does not
  run. The modules it switches off are now listed apart in the record
  (`by_pinned_task`, with `pinned_options`) and become one data note in the
  report ("the pinned task's own option `-DskipITs=true` switched off the
  tests of 1 module that declares tests: …; the task does not run them, so
  SAG does not count them as left unrun"). They bring no refusal, no
  conflict, no unconfirmed check and no `partly` band. Before, the model was
  refused once and told to run `build(action='verify', …)`, a command off
  the pinned task, and the sealed record said the run left those tests
  unrun.
- **Both ways a pinned run closes Test agree.** An option the pinned task
  does not carry is judged as in any other run. The model's own close is
  refused once for it, and the harness no longer closes Test on the model's
  behalf over such a run (before, that close never said it), so the model
  gets its one turn to hear it.

### A test command that switches off a module's tests, after review (2026-11-20)

- **The module is in the commit.** The code that reads Maven's skipped test
  goals was named `test_scope.py`, a name the repository's `.gitignore`
  ignores, so the commit did not carry it and every checkout of it failed to
  close a test phase or seal a verdict. It is now
  `sag/agent/skipped_test_goals.py`, and a test fails whenever a module under
  `src/` has a name an ignore rule matches.
- **`-fn`, `-ff` and `-fae` are flags.** Maven's fail-never, fail-fast and
  fail-at-end were read as `-f` naming a POM, which moved every module's
  directory (`n/core`): a module that ran was reported as switched off, and a
  project property lost its cause. Only `-f`/`--file` moves the reactor root
  now, read with SAG's one Maven argument parser.
- **The cause is the setting that governs the skipped execution.** A skip is
  tied to an option only when the plugin's configuration, or the
  configuration of the execution Maven named, comes out `true` through that
  option, with the nearer POM's setting and property definition winning and
  nothing inside a `<profile>` counted. A setting that is `true` by itself
  (`<skip>true</skip>`, a property the module sets to `true`) means the
  project skips the goal: cause not known, whatever the command says. Maven's
  own switch still names itself when the POMs cannot be read or nothing
  outside a profile explains the skip. POMs are read in batches, a wave of
  modules per command, so a large reactor is no longer cut off after 40.
- **Only the test command counts, and modules are compared by directory.** A
  run whose command switched every test off with one of Maven's own switches
  (`mvn clean verify -DskipTests`) and that left no test result is a build,
  not the test command, and is not read. A later run from a module's own
  directory clears it. A single-module project's root is matched against the
  tests the catalog counts outside any named module; before, it was always
  "the survey's test catalog could not be read". When a record lists fewer
  skipped goals than Maven printed, the answer is "not known".
- **What "not known" says is true.** A scan above SAG's bound is "the log's
  goal lines were more than SAG reads" (it read as "could not be read"); a
  quiet build (`-q`) and one that wrote its log elsewhere (`-l`) say so; a
  builder other than the sequential one (`-b smart`) is a parallel build.
- **The refusal names an action that reaches the tests.** When a failsafe
  goal was switched off, the refusal offers `build(action='verify', …)`, not
  `test`, which never reaches it, and the directory is that of the run that
  switched them off. The model's observation carries the sentence once and
  none of the decision's fields. A regrade of the refusal's record refuses
  it again whatever outcome was claimed, and the decision fits the depth the
  control record keeps, so replay reproduces both.
- **The advisor counts a single-module project as one module**, not zero
  modules beside hundreds of declared tests.
- **A later run that failed does not keep the self-cleaned build.** Only a
  later pre-package run that finished with exit 0 is passed over; a later
  run that failed or was stopped leaves the file checks as they were. A run
  that builds nothing (`dependency:resolve`, `mvn -v`) is passed over in any
  order.
- **The Workbench knows the fifth check and the `partly` band.** The check
  reads "Tests switched off", and the served bundle is rebuilt with it and
  with the conflict's gloss.

### A test command that switches off a module's tests (2026-11-20)

- **Maven's own word on each test goal is recorded.** When SAG makes the
  receipt of a Maven run, it reads the job's log in the container with one
  bounded command and records, per surefire or failsafe goal execution,
  whether Maven printed `Tests are skipped.` for it: the module (its
  artifactId and the directory Maven names on its `from` line), the plugin,
  the goal and the execution. `No tests to run.` is not a skip. The record
  has three states, kept apart everywhere: goals skipped, none skipped (the
  log was read to Maven's BUILD line), and not known (the log could not be
  read, ends before that line, or the build ran modules in parallel). Not
  known never reads as none. Before, a run whose command switched a module's
  tests off left no trace of it: the reactor said every module succeeded and
  the test reports simply had nothing from that module.
- **Which modules, and by what.** A module counts when its test goal was
  recorded as skipped in a test receipt of the run, the survey's test
  catalog counts declared tests in it, and no test receipt has results or
  reports from it (a later run that ran them clears it). The cause is an
  option of the command when the argv carries one of Maven's own switches
  (`skipTests`, `maven.test.skip`, `maven.test.skip.exec`, and `skipITs` for
  failsafe), or a `-D` property that a skip setting of the plugin in the
  module's POM or an ancestor POM inside the project reads, directly or
  through property definitions. Anything else is "cause not known". No
  property, profile or module is known by name. A module that cannot be
  matched to the catalog is listed as unmatched, never counted either way.
- **The model is told once.** At a test close the gate would accept, when an
  option of the command switched off a module's tests, the close is refused
  once per run with `TEST_SCOPE_SWITCHED_OFF`. The sentence names the option,
  the modules with their declared tests, and the two ways on: run those
  modules' tests (the harness's own `build(action='test', …)` adds no such
  option), or close again and say why they cannot run here. It opens no
  repair mode, changes no tool schema and forces no action; the next claim is
  graded as before. A close driven by the budget or the deadline is never
  refused, and a skip whose cause is not known never refuses.
- **The verdict and the report say it.** The test gate's accepted reason
  keeps its counts and adds how many test-bearing modules had their tests
  switched off, or that this is not known. When the run is sealed with
  modules still switched off by an option of the command, the verdict
  carries the conflict `test_modules_switched_off_by_command`, SAG's checks
  gain a line that is not confirmed ("the test command's option
  `-D<name>=true` switched off the tests of 1 module that declares tests:
  …"), and, in a run with no pinned task, the word is `partial` (a pinned
  task's word stays its CI command's). The test cases keep their fraction, but
  their band reads `partly`, not `fully`. A skip whose cause is not known,
  and a record that could not be read, are data notes in the report; the
  word does not change.
- **The worker reads the facts the advisor reads.** The test phase's entry
  message now carries the survey's documented test command, and, while the
  harness still requires a test attempt, that it does, the action it will
  run and that the worker may issue that action now. The advisor's
  "RECORDED FACTS AT TEST ENTRY" says that this requirement is the least the
  harness accepts, not the extent of the project's tests, and carries the
  catalog's totals (about 40 more tokens).
- **A later test run does not take a self-cleaned build back.** A bare `mvn`
  whose default goal cleaned after building stays the build's authority past
  later root runs that stop before `package` (the harness's forced `test`).
  Before, the forced run compiled the classes again without a jar, the file
  check judged the build against it, and a green run sealed
  `build_modules_incomplete` beside "1 of 1 modules"; that conflict then made
  the model, not the controller, write the report.

### Maven profiles: what the review check left open (2026-11-19)

- **Receipts that cannot be read are not "no build".** When the run's build
  receipts, or the scope that binds them to this run and checkout, cannot
  be read, an open profile now says "the run's build receipts could not be
  read". Before, it said no Maven build of the run was recorded, which is
  untrue for a run that recorded two.
- **A reader that fails still gives a reason.** If the run's reader raises,
  the report keeps the survey's reading and says "the run's reader of the
  last Maven build failed", with the kind of error, instead of naming the
  profile with nothing after it.
- **An environment overlay that cannot be loaded is not empty.** When the
  run's environment overlay cannot be loaded, or loads with warnings, what
  the build's settings files and environment add is "could not be read",
  and the profile stays open. Before, such an overlay was read as setting
  nothing.
- **The value of another option is not a settings file.** `-pl -slow-tests`
  excludes a module; it no longer reads as `-s` naming the settings file
  'low-tests'. The value word of `-pl`, `-rf`, `-f`, `-T`, `-l`, `-t`,
  `-gt`, `-b`, `-D` and `-P` (and their long forms) is skipped before
  looking for a settings option, so a profile that was decidable is
  decided again.

### Maven profiles, the wrapper pin and the test-entry advisor, after review (2026-11-19)

- **A profile is decided from the command only when the command is known in
  full.** The reader now keeps a profile "not confirmed" when the last Maven
  build did not build the root pom.xml from the project root (a module
  directory, or `-f` to a module), names a settings file (`-s`, `-gs`), has
  words before Maven (`MAVEN_ARGS=...`, `env`), or when a settings file in
  the container selects or defines profiles, or `MAVEN_ARGS`, `MAVEN_OPTS`,
  `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS` or `JDK_JAVA_OPTIONS` can add
  profiles or properties. Before, each of these was read as "nothing
  selected", and a profile the build may have used was dropped.
- **`.mvn` config files count only as the pinned commit has them.**
  `.mvn/maven.config` and `.mvn/jvm.config` are read only when they hold
  the pinned commit's bytes, and from the build's own launcher directory; a
  `.mvn` above the project root is not read. In `jvm.config` a bare `-Dname`
  is the empty string, as the JVM sets it, not "true".
- **Maven's own forms.** `-P+name` selects the profile; `-P?name` is not read.
  A `<jdk>` range with a space in it is not read. A `<file>` condition of a
  build with modules stays open, since Maven tests it in each module's
  directory, and so does a path written with `${project.basedir}`. An
  `activeByDefault` profile stays open while the command is not known in
  full.
- **Every open profile says why.** When the reader stops before evaluating
  (no Maven build recorded, a build that had not finished, another
  configuration or commit, a changed configuration, a selection it cannot
  read), the report now names that, for example "the project's build
  configuration has changed since the survey". iotdb's '.java-17-and-above'
  is a JDK-only activation that the reader already decided; its run stopped
  at one of these checks, which the records do not name, so iotdb is not
  shown fixed by this change. Of the six recorded cases only mug changes
  outcome.
- **The wrapper sentence names what excluded the pin.** When the pin's
  line has releases not below the pin but the POM's range excludes them,
  the sentence names them and the range. When the range cannot be read,
  it names the release that was installed instead of "the default".
- **The advisor's fact is the forced test attempt, not the gate.** The
  test-entry fact is now `forced_test_attempt`: what the harness still
  forces, or why it forces nothing (for example "a terminal test receipt of
  this test phase discharges it"); it is left out when the question is not
  asked. About 77 tokens for an imaging-shaped consult, 35 when nothing is
  forced.
- **A record too long to check is kept again.** As before the change, a
  verified proof whose reuse check would be too long to send keeps its
  record; the log line says the record cannot be reused.

### Maven profiles, the wrapper's Maven pin, the test-entry advisor (2026-11-19)

- **A Maven profile is evaluated as Maven evaluates it.** Six green dev3
  runs ended "partial" because a profile's activation "could not be
  evaluated". The run's reader of the Java requirement now decides each
  profile of the root POM from what the build knew: the command's `-P`
  and `-D`, what `.mvn/maven.config` adds, the system properties
  `.mvn/jvm.config` sets, and the JDK its dispatch probe named. It reads
  `<jdk>` as a prefix, a negation or a range, `activeByDefault` as active
  only when no other profile of the POM is, `<property>` by name, negated
  name, value and negated value, and `<file>` for a file the pinned commit
  tracks. A profile without activation is active only when the command
  selects it (mug's 'playground' is now decided: not active). A profile
  whose activation still cannot be evaluated stays "not confirmed", and the
  report now says which fact was missing, for example "whether
  '${user.home}/.m2/toolchains.xml' exists is not known" (the
  httpcomponents 'use-toolchains' profile). The survey's own facts are
  unchanged.
- **A wrapper pin gets a Maven not below it.** When the tool installs Maven
  itself and the wrapper pins a version with no exact distribution here,
  it installs the lowest release of the same line that is not below the
  pin and that the POM's range admits (3.9.12 and 3.9.14 get 3.9.16, not
  3.9.9). When there is none it installs the default and says the pin had
  no release to match. The sentence names the version that was installed:
  a 3.9.5 pin now reads "the project's Maven wrapper names 3.9.5, which
  this harness does not install, so the nearest 3.9 release not below it
  was installed".
- **The test-entry advisor is told what is already established.** The
  advisor consulted on entering the test phase already had the build's last
  receipt; it now also gets the survey's documented test command and what
  the test phase's gate still requires to close, as facts (about 80 tokens).
  The build-entry request is unchanged.
- **The run log says how each module-graph question was answered.** One
  line per question: a full walk (asked fresh, after a reuse check found the
  tree changed or could not answer, or with no record), or a reuse; the
  recorded probes, the seconds, and the running totals. A verified walk that
  keeps no record says why, and one whose record's reuse check would be too
  long to send says that its record cannot be reused.

### SAG's own time per run, after the review check (2026-11-19)

- **A build that did not run is still owed.** The no-op close and the
  no-tool correction each force the required test action once per attempt.
  That once is now spent on the action that actually ran: when the fresh
  proof refused the build and nothing ran, the guard is left unspent, and
  when the survey refresh ran instead, only the refresh spends it. So when
  the tree proves again and the build is still required, the next
  convergence or correction runs the build instead of closing the phase as
  no progress or stopping. The model is told the action that ran: the no-op
  close names the survey refresh rather than the build, and the no-tool
  correction names the action it attempted.

### SAG's own time per run, after review (2026-11-19)

- **A forced test action its fresh proof refuses is never reported as run.**
  When the full walk made right before the controller's test action no
  longer passes its candidate, the requirement is decided again from that
  walk, as the deciding question would have decided it had it seen the same
  tree: usually the survey refresh, `project(action='analyze')`, which then
  runs instead. When the fresh walk leaves nothing to run, nothing runs, and
  every place that used to say "The harness executed the required action"
  (the phase floor, a terminal phase claim, the repeated-failure close and the
  no-tool correction) now says the action did not run and why. The no-op
  close keeps the phase open for that turn instead of closing it on a promise
  it did not keep. Every engine, in tests too, now proves a forced build fresh.
- **The claim batch writes on the control lane.** Given the project lane's
  executor, the batch now writes the claim files through the clean control
  executor, as the claim-at-a-time write does; an executor without one
  batches nothing.
- **Two claims with one id keep their survey order.** When a claim is too
  large for a batch, a later claim with the same id is no longer written by
  the batch first; both are left to the claim-at-a-time path, in order.
- **Tests now cover the wiring and the failures.** An engine built the
  ordinary way hands its record set to the phase tool, and a test close reuses
  the engine's proof; a fresh question walks in full through the survey
  resolution; a reactor whose children inherit the root (the shape of iotdb)
  is reused; a walk that got two answers for one probe keeps nothing; a batch
  whose answer is lost, cut, missing its end or a line, a claim file that
  appears during the batch, a mirror append over one command, a failing
  mirror and a failed host append each leave what the claim-at-a-time path
  leaves; the run command, the assembled engine and the barrier's
  `remaining_seconds` carry the run's start.

### SAG's own time per run: the module-graph proof, the survey's claims, the run clock (2026-11-19)

- **The module-graph proof is made once per checkout state.** Before every
  model turn, in every phase, the controller walked every `pom.xml` of the
  test coordinate through one container command per probe (about 500 on
  iotdb), to answer a question whose answer it then threw away outside the
  test phase. iotdb walked 30 times (about 1,000 s), struts-examples 22 times
  (655 s, 43% of SAG's time). The question is now asked only in the test
  phase of a build that opened a test entry, and the per-turn floor check
  asks only when it is two turns from the floor. Where it is asked, the last
  full proof is reused when ONE container command shows that every file the
  walk read has the same text, every path it found absent is still absent,
  every directory marker is as it was and every `realpath` gives the same
  answer, for the same coordinate, project root and build system. Any change,
  a check that fails or cannot run, or an unavailable proof means a full walk.
  The records live in the engine's memory only; a new process proves again.
  The proof's own rules did not change.
- **The forced test action still proves its candidate fresh.** Right before
  the controller runs its mandatory test action it walks the graph in full,
  whatever record exists, and does not run the action if the candidate no
  longer passes.
- **The survey's claims are published together.** Each policy claim cost
  eleven container commands and one host write (iotdb: 648 claims, 534 s
  before the model's first turn). The claims are now staged in as few
  commands as the command-size bound allows, and the publication events of a
  run of claims are appended to the host ledger in one write and mirrored in
  one append. Every claim is decided exactly as before, in the same order;
  the claim files, the lock files and the control-event lines are the same
  bytes the claim-at-a-time path leaves (a test compares both directories).
  A claim the batch cannot settle takes the claim-at-a-time path.
- **SAG's clock starts when the run starts.** The wall-clock cap counted from
  the engine loop, which begins after the survey: on iotdb SAG's hold deadline
  fell 41 s after the harness's limit. The cap now counts from the start of
  the `project` or `run` command, so the survey is inside it, and the hold
  deadline, the cap check and the time the barrier reports as remaining all
  move earlier by the time the survey took. A command started any other way
  counts from its own start, as a continuation does. The report reserve did
  not change.

### The test gate and its own test evidence, what the second check left open (2026-11-19)

- **A Maven call that only prints information is not a build.** `mvn -v`,
  `mvn --version`, `mvn -h` and `mvn --help` exit 0 and build nothing, but the
  build check credited them with the root POM's default goal, so a project
  whose default goal cleans passed with no class files. A call carrying one of
  these flags now keeps the build red, as it did before the self-cleaned path.
- **A `.mvn/maven.config` that could not be read is not "no options".** The
  check took a failed read for a missing file, and `git diff` does not see an
  untracked file. It now reads the file in the way that tells the two apart,
  and a failed read keeps the build red.
- **The comparison with CI is pinned for a bare `mvn`.** A host-pinned `mvn`
  (or `mvn -Dmaven.test.failure.ignore=true`) build step is matched to its own
  receipt, and its test step still needs report files the comparison can
  verify. A test now states this.
- **The red forced test run is stated end to end.** Its test also checks the
  sealed test judgment, and says which tests pin the report parser that the
  test's own gate input stands in for.

### The test gate and its own test evidence, after review (2026-11-19)

- **The default goal is read from the whole POM.** The build check read the
  root POM through the presentation output, which replaces the middle of an
  XML file over 150 lines and 10,000 characters. commons-dbutils' POM is 405
  lines, so its `<defaultGoal>` was cut away and the build stayed red. The POM
  is now read in full.
- **A self-cleaned build must have built the whole root project.** A command
  that picks modules (`-pl`, `--projects`), another POM (`-f`), a profile
  (`-P`), or that keeps going past a failure (`-fn`), no longer stands for a
  root build when it ends in `clean`. Neither does a root whose `pom.xml` or
  `.mvn` files differ from the commit, or whose `.mvn/maven.config` adds
  options. After the last `clean`, only plugin goals named by prefix are
  allowed, and not the compiler's or a test runner's: a phase such as `site`
  or a goal named by its full coordinates keeps the build red.
- **A trailing `clean` typed on the command line is still red.** Such a
  command is frozen as its phase (`verify`, `install`), whose contract expects
  new reports or artifacts; the run's own clean leaves none, and the assessor
  says so. Only a bare `mvn` whose default goal cleans takes the new path.
- **The sealed build agrees with the receipt.** The finalizer treats the
  self-cleaned receipt as it treats a terminal reactor receipt: the module
  count it seals is the receipt's (1 of 1), not the empty scan's (0 of 1), and
  `build_modules_incomplete` is no longer raised beside a green build.
- **A bare `mvn` with only the failure-ignore flag binds too.** An argv that
  is nothing but `-Dmaven.test.failure.ignore=true` is the same default goal
  as a bare `mvn`, and was still left unresolved.
- **A restarted run reopens the same repair context.** The context opened for
  a refusal was remembered only in memory. A restarted engine now reuses the
  context it recovered from the control stream, or the one already published
  for that refusal, instead of rebuilding it from the current directory.
- **Not changed.** A run whose own clean removed its test reports still needs
  a later run that leaves them: the log's test totals are not in the receipt.
  A red test in the forced run closes the test phase as observed, with the
  failure kept in the counts, as for a model-issued run: the test phase
  grades execution, not pass rate.

### The test gate accepts the test evidence SAG itself produced (2026-11-19)

- **A bare `mvn` that ran the tests counts as a test run.** A bare `mvn` runs
  the project's default goal, and its contract records the expected argv as
  the empty string, which the contract rules admit only for a command with
  no arguments. The test completion reader took that empty argv for "no
  binding", so the receipt stayed unresolved however its tests ended. The
  test phase then refused to close (`TEST_ATTEMPT_REQUIRED`), the controller
  ran the same tests again with `-Dmaven.test.failure.ignore=true test`, and
  every later close was refused `test_execution_unavailable`: the unbound
  receipt sat beside the new one, whoever had issued it. Seven commons
  projects in the dev3 run ended partial or failed this way with every test
  green. The empty argv now binds like any other, so the build's receipt
  closes the test phase and no forced rerun is issued. An argv that differs
  from the contract, or one that cannot be read, still binds nothing, and a
  run that did not finish or carried no test results still cannot close the
  phase. Red tests in a run with the failure-ignore flag stay red in the
  counts: the exit status is never read as the outcome.
- **The same refusal reopens the same repair context.** A repair context is
  named after the refusal it answers, but its domain was read from the last
  command's working directory. When the model ran a command elsewhere and the
  same refusal came back, the context was rebuilt with a different domain
  under the same name, its publication conflicted, and the run aborted
  (commons-validator, `publication_conflict`). The context already opened for
  a refusal is now published again unchanged.
- **A Maven build that cleaned up after itself is not red.** When the build
  phase finds no class files, it now asks the newest Maven run in the project
  root first: if that run was a bound exact call that finished with exit 0,
  its expectation was assessed met, every reactor module succeeded, and its
  goals (the command line's, or for a bare `mvn` the root POM's single
  `<defaultGoal>`) ran `clean` after a build phase with nothing after it that
  compiles or runs tests, the build is graded on that receipt. A run without
  such a clean, a failed run, or a later Maven run in the root leaves the
  class-file check as it was. The test phase's report check is unchanged: a
  run whose clean removed its test reports still needs a run that leaves
  them.

### The tool's own Maven install, what the review check left open (2026-11-16)

- **A Maven range is read in every spelling Maven allows, or said to be
  unread.** The version matcher read only one set with two bounds, so Maven's
  exact pin `[3.9.9]` and a range of several sets (`[3.8.1,3.9.0),(3.9.0,)`)
  refused every version, 3.9.9 too. With no Maven installed, the build call
  then failed saying no distribution the harness installs satisfies the
  range, and listed 3.9.9 among those tried. The matcher now reads both
  spellings: a pin admits that one version, and a version inside any of the
  sets is inside the range. This holds wherever the matcher is used (the
  tool's own install, the provision route's check, resolution, the reading of
  a Maven version refusal). A range it still cannot read, with a `${...}`
  property for a bound, is no longer taken to mean nothing fits: the default
  is installed, the route is not asked to check it, the answer says the range
  was not read, and `maven_install.unread_requirement` records it. The
  no-fit failure is now stated only of a range the matcher could read.

### The tool's own Maven install and the JDK hold, after review (2026-11-16)

- **A POM range the default Maven misses gets the newest Maven inside it.**
  The tool took the line nearest the range's lower bound, so `[3.2.5,3.9)`
  installed Maven 3.3.9 (which current plugins refuse by their own
  prerequisite, a failure that ends the JDK hold), and `(,3.9)` refused the
  build although Maven 3.8.8 fits. It now installs the version the wrapper
  names when the range admits it, else the default, else the newest
  distribution the route installs that lies inside the range. When none does,
  the call fails naming the range and every distribution tried. A bare
  `<version>3.9.10</version>` is read as the minimum the enforcer reads it
  as, and a wrapper pin the route cannot install gets the default with a
  sentence saying so. A failed route's facts (the distribution it could
  install, the requirement) are in the error.
- **Every answer of a build call that installed Maven says so.** The build's
  result carries `auto_installed` and `maven_install` (the floor, the reason,
  the distribution's URL and version) on success too, and the `[toolchain]`
  line now also reaches a build handed off at the window (logging-flume's
  first build), one that timed out, and one whose installed Maven the
  resolver could not find.
- **Only a build Maven's version contract ended keeps the hold.** The tool
  names `MAVEN_VERSION_ERROR` whenever the enforcer's Maven line is in the
  log, also when the rule did not stop the build and it went on to fail on
  the held JDK. One reading of the log (`maven_version_contract_ended_build`)
  now decides it at all three places that record a failed build (the Maven
  tool, the build facade through the tool's `maven_version_refused`, and a
  detached build's exit, which reads the job log): the detected Maven lies
  outside the stated range, every goal that failed is the enforcer's, no
  compiler error or failed test follows, and nothing the handler names
  instead (Java, no compiler, memory, network) is in the log. A log that
  cannot be read ends the hold, as before. When the hold stands, the build's
  answer says "This build was refused for its Maven version, not its JDK, so
  builds are still held on Java N."
- **The analyze answer is vouched for by the host.** The kept survey answer
  lives in the container, where the bash tool can write. The host now keeps
  the sha256 of the bytes it wrote, and only those exact bytes answer: a
  record changed in the container, or one a `continue` run finds from an
  earlier process, is surveyed again. Build output counts as a change to the
  tree (`git status --ignored` prints `target/`), so the saving is for an
  analyze made before the first build, the smoke's case.
- **Pinned by tests:** the POM ranges above, the range the route is handed,
  a wrapper pin outside the range, a bare version, an unknown pin, a
  present-but-not-executable wrapper, the route failing or raising, the
  production resolver running the build on the installed Maven, the install
  run as root under a project user; the facade over the real Maven tool with
  commons-pool's log; a non-fatal Maven line followed by a compile failure or
  failed tests; each failure the handler names instead; a detached exit; and
  for the analyze answer each of its guards, a tree that changed during the
  survey, the status check against a real git repository, and the cached
  text through the project facade, held and released.

### The Maven the tool installs, and what the smoke found (2026-11-16)

- **The Maven the build tool installs by itself is the provision route's.**
  When no Maven is installed, a build call no longer runs `apt-get install -y
  maven` (Maven 3.8.7 in this image, which about half the development
  projects refuse at once). It installs through the same code as
  `project(action='provision', maven_version=...)`: the default Apache
  distribution (3.9.9), or the version the project states (the version its
  Maven wrapper names, also when the call runs `mvn`; a `requireMavenVersion`
  range in its pom.xml, which the distribution is checked against), made
  active in the env overlay as a provision makes it. The answer says which
  Maven was installed and why. When that install fails, the call fails with
  the route's own output, and the distribution's package is not installed
  instead.
- **A build Maven's own version contract refused keeps the JDK hold.** A
  build that failed with `MAVEN_VERSION_ERROR` (commons-pool: "Detected Maven
  Version: 3.8.7 is not in the allowed range [3.9,)") stopped for the Maven
  that ran it, before any compiler ran. The Maven tool and the build facade no
  longer record it as a build without success on the held JDK, and the
  answer no longer says builds are no longer held. Every other dispatched
  build that ended without success still ends the hold, an enforcer rule on
  the Java version among them.
- **The analyze answer says what builds run on.** The real analyzer answers
  with the JSON fact sheet, and the text the model reads is rendered from its
  facts, so the hold sentence the facade appended to the output never
  reached the model. The facade now hands the sentence to the rendering, and
  the java line of the analyze answer says that builds run on the choice, or
  that the hold has ended and why.
- **A documented `Java 1.8` is Java 8.** The README's Java requirement read
  `1.8` as major 1, and the java line said "documented requirement: Java 1".
  A documented `1.N` is now major N. The survey facts are at version 18, so a
  trunk surveyed before is surveyed again once.
- **A `project analyze` call does not survey the same checkout twice.** The
  survey runs at PROVISION entry, and the model's analyze call ran it again
  (29 s for commons-pool, 101 s for logging-flume): the analyze action never
  looked at the survey already made. It now answers from that survey when
  the checkout is certainly the one it read: the same HEAD, a working tree
  that held exactly that commit when the survey ran and still does (`git
  status --porcelain --ignored` prints nothing), the same digest of the files
  the survey reads, and the manifest and trunk still that survey's. Anything
  that cannot be read means a new survey. The answer is the text a fresh
  survey gives.
- **Pinned by tests:** a build with no Maven installs 3.9.9 through the route
  and runs no `apt-get`; the wrapper's pin and the POM's range are honoured;
  a failed install fails the call with the route's output; a
  `MAVEN_VERSION_ERROR` build leaves no hold record and no release sentence
  at either site, and other failures still release; the analyze answer's
  java line through the real rendering, held, released and with no choice;
  `1.8` reads as 8 and `17+` as 17; a second analyze on an unchanged checkout
  runs no survey, and a changed file, a changed tree, a new HEAD or anything
  unreadable surveys again.

### The barrier's probes and kills, after the review check (2026-11-16)

- **One carriage return no longer loses a log's whole module list.** The
  scope lines kept from a log read in part were split wherever Python sees a
  line end, so one `\r` (Maven's download progress without `-B`), form feed
  or Unicode line separator inside a project header made the pass look
  malformed and the module list was withheld. Lines are now split on `\n`
  only, as `grep` split them.
- **The whole-log pass runs only for the readers that parse module lists.**
  Settlement's receipt and the collected result of a finished job ask for
  it; the output hash, the benchmark export and the settled-output reader
  keep only the head and tail text and no longer read the whole log again.
- **The Maven analysis reads the same scope as the receipt.** The in-line
  receipt already listed every module of a log read in part, while the same
  call's analysis, which feeds the test summary and the report's module
  metrics, still ran its scope check on the head and tail text and reported
  `project_headers_span_builds`. It now reads the scope lines and the tail,
  and says `job_log_truncated` when there are none.
- **A Maven build whose ignored test failures could not be checked says
  so.** Such a call is still not called a success. Its error is now
  `TEST_OUTCOME_UNDECIDED`: Maven exited 0 with test failures ignored, and
  with no test report counted and the log read in part, the tool could not
  decide whether any test failed. It no longer reads "Maven build failed with
  exit code 0".
- **At the report reserve, one unanswered `kill -0` does not end the run.**
  The group question is asked once more when it gets no answer. A job whose
  log grew since the last sample and whose group still did not answer is
  disclosed live, as before the group was asked; a job with no such growth
  and no answer is still an integrity failure.
- **Pinned by tests:** the collected result carries the scope when the pass
  answers; the Maven and Gradle receipts take their modules from it; a
  summary cut by the tail's start records no module list
  (`maven_reactor_summary_boundaries_unavailable`); and the in-run test-scope
  proof is refused for a log read in part.

### The barrier's probes and kills, after review (2026-11-16)

- **A log read in part keeps its module list, or says why not.** The head and
  tail of a log above 16 MB lost the project headers and task rows in its
  middle, so a multi-module Maven build's receipt recorded no modules (under a
  reason that blamed the summary) and a Gradle receipt written in-line named
  only the modules in the head and tail. One more bounded pass now keeps, from
  the whole log, only the lines those lists are read from (Maven's project
  headers, scans, results and summary headers, CI step markers, Gradle's task
  rows), and both lists are parsed from those lines and the tail, at
  settlement and in-line alike. When that pass fails, no list and no cached
  report root is recorded, and the receipt states `job_log_truncated` for
  Maven and Gradle alike, whether or not any row was read.
- **No count from a log read in part is presented as the build's.** Maven's
  failure and error counts are withheld with the console total they come
  from; a build whose test failures Maven was told to ignore is then not
  called a success, since that decision needs the counts. The result the
  model reads says the log was read in part.
- **A log read in part is never exported as complete.** The benchmark export
  marks it `log_complete: false` with an adapter error naming its size, the
  in-run test-scope proof is not given for it, a test-failure exit is not
  established from it (that check rests on the absence of other faults), and
  the output store records the full log's real size and marks its copy
  truncated instead of calling the copy the full log.
- **A `kill -0` that did not answer is not "gone".** Inside both kill waits,
  only exit status 1 read from the command means no process is in the group;
  a command that raised, timed out or never reached the container counts the
  group as alive for that poll and keeps the members last listed. One lost
  answer among the many polls no longer clears a live member.
- **A poll that ends past the report reserve closes the barrier, not the
  run.** The barrier's wait between polls is never negative, so a poll whose
  work ended after the deadline goes straight to the deadline check instead
  of raising and aborting the run.
- **At the report reserve, log growth alone does not show a job is alive.**
  When the deadline sample did not read the process list, the group is asked
  (`kill -0`, then the member listing) before the job is disclosed live.
- **The line to the model states only what the barrier observed.** For a job
  the dispatch hold handed over as stalled, it says the hold reported no
  observable progress and that the controller's own two samples, 30 s apart,
  then showed no change, instead of a duration nobody measured.
- **Still fatal, as before.** A read of the stall seal or diagnostic that
  fails before cleanup (`durable_seal_unavailable`,
  `durable_diagnostic_unavailable`), a TERM that was not delivered
  (`term_failed`), evidence that does not match the seal
  (`unsealed_or_mismatched_evidence`), and an existing record that could not
  be read (`diagnostic_existing_unreadable`, `seal_existing_unreadable`,
  counted toward the two tries) are left as they were.

### A probe that could not measure is a wait, and a killed job is given time to be gone (2026-11-16)

- **A sample keeps what it measured.** The barrier's progress probe threw a
  whole sample away when any one of its three listings failed, and two such
  samples in a row ended the run. iotdb's build-output `find` exited non-zero
  in three of seven samples while its log grew 15 MB every 30 s, and the run
  stopped with an hour left. A sample now keeps the log size, the process
  state and each listing on its own, and names the parts it missed. A partial
  sample proves progress when what it measured moved; it never proves the
  opposite: the stall clock and both confirmation samples need complete ones.
  The barrier compares each part with its last known value, so a blind sample
  cannot hide a change across it, and a part blind since before the stall
  clock started cannot count as unchanged for that window.
- **A measurement that could not be made ends nothing.** A probe or a
  diagnostic that failed, came back too large or could not be read
  (`progress_probe_incomplete`, `_failed`, `_oversized`, `_malformed`,
  `diagnostic_probe_failed`, `_oversized`, `_malformed`) leaves the job behind
  the barrier, probed again at the next poll. At the report reserve such a job
  is disclosed live when its group still has a live member, and the phase
  closes blocked with the report delivered. A record that was changed or
  belongs to another job still ends the run, as before. A `job_barrier_wait`
  row is written whenever the probe's code changes and carries it
  (`probe_code`).
- **The probe says why a part is missing.** It prints each listing's exit
  status and the last line of its stderr. The group's pid list is now checked:
  a `ps` that failed makes the process state `unknown`, never `terminal` (a
  dead `ps` used to read as a finished job and end the run 30 s later). Each
  `ps` is tried once more on any non-zero status while time remains inside the
  probe's limit, and the identity re-check asks a command that failed up to
  three times: only an answer that was read and differs is a mismatch.
- **After KILL the controller waits, and counts only what is alive.** amoro's
  group was checked once, under 50 ms after KILL, with `kill -0`, which also
  answers for zombies; three of its four members had been zombies for
  minutes, and the group was gone 3.2 s later. Both kill paths now poll up to
  30 times a second apart, counted as polls (the barrier's wall clock no
  longer bounds either wait), and list the group's members with their state
  from the proc entries. After KILL a zombie is not alive; before it, only a
  zombie whose task directory holds one entry is not. A group holding only
  zombies after TERM no longer holds the full grace. A group still alive after
  the bound keeps its code (`job_live_at_close`) and still ends the run.
  `cleanup.json` records the members left and the polls waited.
- **The cancel path kills a group whose leader exited.** The leader-exit rule
  of 2026-10-22 applied only to the stall cleanup; at abort a surviving
  member was left running and only logged.
- **The model hears what the controller did.** When a job the controller
  ended settles, the next guidance says so in one line: what did not change
  and for how long, the signals sent, where the diagnostic is, and that its
  exit status is the signal's, not the build's.
- **Settling a killed big build stays cheap.** A job log above 16 MB is read
  as its first 1 MB and last 15 MB around a line that states its size and what
  was not read, at settlement and when a finished job's result is collected
  (iotdb's 533 MB log took four 120 s reads). Module lists from such a log
  are read as the review entry above says, and a console test total summed
  over it is not presented as the count. The compile-recency
  check hands its class files to `stat` in batches, one process for most trees
  (iotdb's one process per file took 252 s).

### The held JDK choice, after the review check (2026-11-16)

- **No site promises a hold the pre-flight does not apply.** A CI or
  version-file choice that the resolved declarations exclude, with another
  declaration unresolved, is not held, but the java line, the phase intros,
  the clone and analyze answers and the provision and env notes still said
  "Builds run on Java N". The survey now records whether its choice is held
  (`java_choice_held` in the survey facts, decided by the same rule the
  pre-flight uses), and every site leaves the sentence out when it is not. A
  pinned task's JDK is still held and still named. `SURVEY_FACTS_VERSION` is
  17, so a v16 trunk, which has no such fact, is surveyed again once.
- **A patch-level floor admits its major.** Past unresolved declarations the
  choice was compared with the resolved range as `N.0.0`, so a floor such as
  `[17.0.5,)` dropped the hold on 17 although an install takes 17's newest
  patch. The check now uses the same rule that filters the choice.
- **The CI reader reads two more shapes of JAVA_HOME.** A variable that only
  ends in JAVA_HOME (`TOOLCHAIN_JAVA_HOME=...`) written to `$GITHUB_ENV` no
  longer clears the launcher. A build command that sets JAVA_HOME behind a
  wrapper (`sudo`, `time`, `nice`, `nohup`, `xvfb-run`, `env`, with their
  options) is again read as setting it, so the step attributes no JDK.

### The held JDK choice, after review (2026-11-16)

- **What ended the hold belongs to the container.** `continue` and `run` each
  start their own evidence run id in the same container, so a hold tied to the
  run id started again in every later command and switched its first build
  back to a JDK that had already failed. `java_hold.json` (schema 2) now keeps
  no run id: every command in a container shares what ended the hold there,
  as it shares the runner floors stored there, and a fresh container starts
  held. A pinned task's JDK no longer confirms a stored runner floor's record
  that names another JDK.
- **A task on several JDKs holds nothing.** A pinned task whose steps name
  different JDKs held the first step's JDK at every build, so a later step
  could not run on its own; now nothing is held for it (neither the task's nor
  the survey's), and the java line says so.
- **Only a build that ran ends the hold, and only one on the held major.** The
  build facade and the Maven tool record a failed build only when the runner
  was started (`runner_dispatched` is true): a refusal before any Maven ran (a
  Maven version not installed, no pom.xml) no longer ends the hold. A build
  that finished inside the soft window (`completed_detached`) now counts. After
  a failed install the build runs on another JDK; its failure is no longer
  reported as "This build on Java N did not succeed", and the java line says
  `Java N could not be installed` instead of naming a failed
  build.
- **No choice is a match again.** With nothing declared and nothing named, an
  active JDK is judged inside the range as before, with no "no proved
  installable JDK candidate" line in every build (sling-commons-mime and
  sling-commons-osgi in the development set). A CI or version-file choice the
  resolved declarations exclude (an enforcer floor above every JDK the CI
  launches on, with another declaration unresolved) is not held: the active
  JDK is preserved as before. After the hold has ended, a JDK outside the
  declared range is replaced under a line that names the range as the reason
  (`Java 11 is outside the declared range (17 or newer); installing Java 21:
  ...`), and the release sentences say which JDK is kept: `a JDK you provision
  inside the declared range (17 or newer) is kept`.
- **The analyze and env answers say what builds run on.** The fact sheet's
  java line states the survey's facts only; the `project` facade adds the
  sentence from the hold's state, so the analyze answer names a pinned task's
  JDK and shows a release like every other site. A `project env` activation of
  another Java major than the held one, and the tool description, now say that
  Maven builds run on the chosen JDK until a build on it has failed.
  `install_dependencies` succeeds when the hold made the choice active.
- **The CI reader reads only an assignment as setting `JAVA_HOME`.** `echo
  JAVA_HOME=$JAVA_HOME` no longer drops a build step; `env JAVA_HOME=...`,
  assignments after other assignments or after `&&`, `then` and `do` still
  count as setting it. A step that writes `JAVA_HOME` to `$GITHUB_ENV` leaves
  the launcher unknown until the next unconditional setup step, and a
  job-level or workflow-level `env: JAVA_HOME` makes its build steps count
  nothing. The 32-project table is unchanged.
- **The survey version is 16**, so a manifest written by the earlier CI reader
  (with toolchain-only JDKs among its CI majors) is surveyed again instead of
  having its choice held.

### The chosen JDK is the one the build runs on, until a build on it has failed (2026-11-16)

- **The build pre-flight holds the choice.** For a Maven project the JDK SAG
  chose (the survey's `choose_java_major` on the persisted requirements, with
  no say for the active JDK) is the required major at every dispatch that goes
  through the pre-flight: the build facade, the Maven and Gradle tools, their
  retries and the controller-forced test attempt. The active JDK matches only
  when it is that major; otherwise the choice is installed and activated
  through the provision route before the build runs, and the build result
  says so in one line, for example `[pre-flight] This build runs on Java 17:
  the project's CI builds and tests on it (.github/workflows/maven.yml). Java
  11 was active; Java 17 is now active. After a build on Java 17 has failed, a
  JDK you provision is kept.` It no longer claims a build-file source for a CI
  choice. Unresolved declarations no longer stop a choice made from the CI or a
  version file; with no such choice the old gate stays ("preserving the active
  JVM"). In the development run of 2026-11-13, 20 of the 30 SAG attempts with a
  choice launched their builds on another major; until now an active JDK
  inside the declared range was always kept.
- **One order of authority.** A pinned task's launcher JDK comes first, a
  floor the build tool printed (the repair path, unchanged) next, the hold on
  the choice last. Gradle manifests keep their exact-major path.
- **The hold ends after a build on the chosen major has failed.** A build or
  test of the run on that major that ended without success (failed, a detached
  build that exited non-zero, or one the stall controller ended), or a failed
  install of it, ends the hold for the rest of the run; from then on an active
  JDK inside the declared range is kept, so a JDK the model provisions is
  honoured. The facts are kept in `/workspace/.setup_agent/java_hold.json`,
  tied to the run: a new engine in the same run reads them, a new run starts
  held. An install that fails never blocks the build: it runs on what is
  active. Not held, by design: a build launched through a shell expression or
  a script, or with an inline `JAVA_HOME=` (a script inherits the active JDK,
  so after a held build it runs on the choice).
- **The CI reader names the JDK the build step is launched on.** The job's
  steps are read in order: a setup step without `if:` replaces the JDKs the
  next build step can run on (setup-java puts its last JDK on `JAVA_HOME` and
  `PATH`), one with `if:` (or inside a local action called under `if:`) adds
  to them, an unconditional one that cannot be read leaves them unknown, and a
  build step that sets `JAVA_HOME` itself counts nothing. JDKs a job installs
  only as Maven toolchains now go to `other_majors`. Over the 32 development
  checkouts this changes two projects: httpcomponents-client (8, 11, 17, 21
  becomes 17; choice 21 becomes 17) and httpcomponents-core (8, 11, 17, 21, 25
  becomes 17; choice 25 becomes 17). The "CI builds on ..." line changes with
  it.
- **The model sees the choice before it acts, in every phase.** The java line
  now says what will happen: `... Builds run on Java 17 until a build on it has
  failed.` (after a failed build on it: `... so a JDK you provision is kept.`),
  and the survey block's closing line excepts it. When a checkout at the run's
  ref is already in the container, the survey runs at PROVISION entry and the
  PROVISION intro carries the line; with no checkout nothing is surveyed or
  said. The BUILD and TEST intros carry it as one `Survey:` line. Every clone
  answer, a fresh clone or a checkout already there, carries the same line from
  the survey; the clone tool's own "Java Version Required" narration, which let
  an active JDK win, is gone. When the model provisions another major than the
  held one, the answer adds one sentence: builds run on the chosen major until
  a build on it has failed, and the JDK just installed stays available.
- **`requirement` is offered for Maven only.** The `project` schema no longer
  suggests `'[21,)' for Java` on provision; a `requirement` that arrives with
  `java_version` is ignored and the answer says so, instead of failing the
  call with `SYSTEM_PARAMETER_NOT_APPLICABLE` (18 of 32 runs lost one call to
  it on 2026-11-13).

### The harness records the checkout's commit at start (2026-11-16)

- **A checkout already in the container is pinned before the model's first
  turn.** `sag project` reads HEAD of `/workspace/<project>` itself, with the
  same reader the receipts use, and records it in the run pin together with
  the `task_start` worktree snapshot. With `--ref` it records only a HEAD that
  is the commit the ref names (a full commit id compares directly); at another
  commit nothing is recorded and the clone answer reports the difference, as
  before. The host log says which happened. No checkout: nothing is read or
  said. In the development run of 2026-11-13 four of 32 adopted attempts never
  called `project clone`; their pin had no commit, every Maven call was refused
  (`task_run_pin_unavailable`) and the build gate aborted the run
  (`receipt_binding_target_sha_missing`), twice after a green build. In all
  four the HEAD at start was the run's `--ref`.
- **The pin keeps its first commit in every configuration.** A later clone
  answer at another commit no longer moves a default run's pin; the
  disagreement is a host log warning, as in an adopted container, with or
  without `--ref`: a clone answer is compared with the commit already pinned
  before it is checked against the ref. Only a
  clone answer for `/workspace/<project>` can pin: a clone into another
  directory does not. With `--ref`, a clone answer pins only the commit that
  ref names, so a first clone at the default branch cannot hold the pin
  against the clone at the ref that follows it. A pin write that failed is
  written again when the same commit is reported again.
- **A clone into a checkout already there says which commit it is at, in
  every configuration.** It used to report one only in an adopted container;
  a default run that had cloned with git itself got a bare "cloned
  successfully" that could never pin. A ref that is a full id but not HEAD
  (an annotated tag object, say) is peeled to its commit before the answer
  says whether it matches.
- **A pin that still names no commit says so.** The provision gate does not
  accept a success claim while the run's record names no commit for the
  checkout. Its reason, the text the model reads, says the record takes the
  commit from the answer to `project(action='clone', ...)` with the run's
  repository and ref. A failed or blocked provision in that state closes the
  run on its evidence instead of going on to build a checkout no result can
  be tied to. An unreadable record keeps today's handling. The Maven tool
  refuses only when a fixed task is declared; the refusal then says, in its
  error text, what is missing and the same call. The card reads that case as
  `task_run_pin_target_sha_missing`, "the record that fixes this run's inputs
  names no commit for the checkout", instead of "could not be read". The web
  tab's built bundle does not have that sentence yet; it shows the code until
  the next web build.

### The JDK to use is the one the project's own CI builds and tests on (2026-11-13)

- **The survey reads the repository's CI configuration.** For a Java project
  it lists `.github/workflows/*.yml|yaml`, the local composite actions
  `.github/actions/*/action.yml|yaml` and the version files `.java-version`,
  `.sdkmanrc` and `.tool-versions`, and reads them in one more exec,
  untruncated (at most 60 CI files, each at most 200,000 bytes). A JDK counts
  when a job that builds and runs the tests sets it up: setup-java (or
  oracle-actions/setup-java, graalvm/setup-graalvm) with a literal, a matrix
  axis, an `env` entry, or a reusable workflow's `java-version` input, in a
  job whose `run:` step calls Maven or Gradle with a goal that runs the tests
  and does not switch them off. Code-scanning jobs and jobs that only release,
  publish or skip tests do not count. Early-access versions, `latest`, and
  matrix entries marked `experimental: true` name nothing. Jenkinsfile,
  Travis, Azure and CircleCI are not read.
- **A Maven project's JDK is the newest LTS among them**, inside the declared
  range (8, 11, 17, 21, 25 are the LTS majors; the newest CI major when none
  is an LTS). When the CI names none: the version file's major, else the
  newest LTS the declared range and compiler level allow (a level of 7
  compiles up to JDK 19, so 17; 6 up to 11; 5 up to 8), else the lowest
  version in the range when no LTS lies in it. An active JDK inside the range
  is still kept. commons-validator (compiler level 8, CI on 8 to 26) now
  gets JDK 25 instead of 8. The build pre-flight installs the same choice;
  its "unresolved declarations" gate is unchanged, and the repair after a
  build tool states a floor still takes the smallest step.
- **The manifest records why**: `java_version_basis` (`ci-workflow`,
  `version-file`, `newest-lts-in-range`, `active-jdk`, `lowest-in-range`,
  `upper-bound`), `ci_java_versions`, `ci_java_version_files`, and
  `java_requirements.ci_java_majors` / `java_version_file_major`.
  `java_version_source` still names what the build files declare. Survey
  facts are v15, so an older manifest is re-surveyed.
- **The model reads the choice and the alternatives in one line**, in the
  survey brief and the analyze output, for example `java version to use: 25
  (the newest LTS the project's CI builds and tests on; CI builds on 8, 11,
  17, 21, 25, 26 in .github/workflows/maven.yml; build config declares 8 or
  newer (source maven-compiler), enforced: no)`. With no choice the line says
  what is declared and invents no number. Gradle keeps its build-config
  number and its exact-major pre-flight; its line adds the CI's JDKs.
- **Review fixes to the CI read.** The first CI file is no longer lost when
  the container orchestrator strips its output (the parse needed a leading
  newline the real orchestrator removes; gson, compile-testing, jimfs and six
  others named no CI JDK in a real run). The CI files are read at the git top
  level, so a project in a repository subdirectory still sees `.github`. A
  version or help check (`mvn -v`, `./gradlew --help`) is not a build; builds
  behind `then`, `do`, `( ... )`, `xvfb-run -a`, `timeout`, `sudo` or
  `bash -c '...'` are; `-Dmaven.test.skip.exec`, a `-DskipTests` in
  `MAVEN_ARGS` / `MAVEN_OPTS` and `--exclude-task=test` switch the tests off.
  YAML alias bombs are bounded: a non-scalar value is never walked or printed,
  at most 20,000 steps are evaluated per read and 2,000,000 bytes of CI files
  are read in all. The CI and version files are part of the survey's config
  fingerprint, so editing a workflow re-surveys. A project in a repository
  subdirectory still has its own `.java-version`, `.sdkmanrc` or
  `.tool-versions` read, before the repository root's, and in the fingerprint.
- **Review fixes to the choice.** A major the range's upper bound cuts into
  (`[17,21.0.3)`, `[17,21]`) is no candidate, since its current patch would
  fail the range: such a range now gets 17. The clone setup routes a choice
  made from the CI or a version file through the pre-flight instead of
  `apt-get install openjdk-<major>-jdk`, and the Gradle tool passes the
  manifest's `java_requirements` to the pre-flight, so a Maven survey's
  chosen `java_version` is no longer read there as a floor.

### `sag project` can adopt a running container (2026-11-12)

- **`SAG_ADOPT_EXISTING_CONTAINER`** (`adopt_existing_container`, default
  off). On, `sag project` works inside the container already named for the
  project instead of answering "already exists". It must be running; a
  stopped or missing container, one whose inspect fails, and one built from
  another image than `SAG_DOCKER_BASE_IMAGE` (when that names an image id)
  exit 1 with what was found. SAG creates, pulls, starts, stops and removes
  nothing, and does not replace the container if it disappears mid-run. Its
  Docker calls are ping/version, inspect of that container, exec
  create/start/inspect in it and archive reads from it; `--record` copies
  the run's files out through the archive call instead of `docker cp`. The
  CPU monitor's statistics call and every image inspect are skipped. A
  container whose image was removed after it was made is still adopted: its
  recorded image id goes into the run pin (telling the two apart needs an
  image inspect). The image, memory and CPU settings are not applied to an
  adopted container; it runs as it was made.
- **What creation set up is checked, not redone.** One exec checks the
  commands SAG's steps and advice use (git, grep, rg, curl, tar, python3,
  setsid, ps, pkill, sha256sum, timeout, base64), the executables its execs
  name, the workspace, and with `SAG_PROJECT_USER` the account, its home,
  `setpriv` and root's git access to a checkout that account owns. Anything
  missing stops the run before the model starts and is named on the console.
  Every exec carries `DEBIAN_FRONTEND=noninteractive` and `TERM`, which
  creation puts in the container's own environment.
- **The framework's checkout is used as it is.** In an adopted container,
  cloning into a directory that already holds the repository answers with
  the commit it is at and whether that is the requested ref, read locally;
  nothing is fetched, reset, cleaned or checked out, and the pinned-task
  provision reads it as done. The run pin keeps the first commit recorded, so
  a later repeated clone cannot move it. Without adoption the answer is the
  one it was.

### The executor's tool calls can reason (2026-11-12)

- **`SAG_ACTION_TOOL_REASONING_EFFORT`** (`action_tool_reasoning_effort`:
  none, low, medium or high; default unset). Set, every executor call that
  carries tools on a GPT-5 action model sends that reasoning effort with
  `drop_params`, and no longer sends temperature or max tokens (a 2000-token
  cap would be spent by the reasoning itself). The provider refuses function
  tools with a reasoning effort on chat completions for GPT-5.4 and later, so
  for low, medium and high on GPT-5.4 and later (openai or azure provider)
  litellm sends these calls to its Responses API and returns the reply in the
  usual shape: the tool calls, finish reason, and prompt, completion, cached
  and reasoning tokens read as before. `none` stays on chat completions with
  reasoning off, and earlier GPT-5 names (gpt-5, gpt-5.1, gpt-5.2) stay on
  chat completions with the effort in the request. Calls without tools still
  send `SAG_GPT5_REASONING_EFFORT`; a model that is not GPT-5 is unaffected.
  Unset, every request is byte-for-byte what it was. The run pin's recorded
  config shows the value. The repo-only benchmark runs every agent's model
  calls at medium effort.
- An effort litellm would silently drop for the action model (`none` on
  gpt-5 or gpt-5-mini, any value on gpt-5-chat-latest) stops the run at
  setup with an error naming the setting and the model.
- On these calls each tool is sent with `"strict": false`, because the
  Responses API documents strict as on by default and SAG's tools have
  optional parameters.
- A Responses reply that holds no message and no tool call (only reasoning)
  is an empty turn, as on chat completions, not a provider error that is
  retried and then aborts the run. Its tokens are not read back: the
  request ledger records it as returned with usage missing
  (`bridged_reply_without_items`), and the token tracker records nothing,
  so SAG's own totals miss that reply (litellm's logging callbacks do see
  its usage; reading it from there is not built).
- Through the bridge, a reply's model (`returned_model` in the request
  ledger, `model_used` on each step) is the requested name, not the
  snapshot that served it; litellm does not pass that on.
- The setting covers the executor's calls only. The advisor keeps
  `SAG_ADVISOR_REASONING_EFFORT` and `SAG_ADVISOR_MAX_TOKENS`; with
  `SAG_ADVISOR_CONTEXT_SELECTION=on-demand` its tool-carrying calls reach
  the action model with that cap, which reasoning counts against, so raise
  `SAG_ADVISOR_MAX_TOKENS` when giving the advisor an effort there.

### Web search can be turned off for a run (2026-11-12)

- **`SAG_WEB_SEARCH_ENABLED`** (`web_search_enabled`, default on). Off, the
  search tool is built without its web backend: the `web:` (DuckDuckGo) and
  `url:` (page reader) targets, and the legacy `web_search` name, are refused
  with "Web access is turned off for this run" and no request is made, and the
  tool description, parameter help, suggestions, system prompt and
  unknown-tool hints no longer mention the web. Clone fetches only this run's
  repository, matched by host and path, or by its exact text for a local path
  or `file://` URL (any other URL is refused, `CLONE_NOT_RUN_REPOSITORY`). On, every
  one of those texts is byte-for-byte what it was and clone takes any URL as
  before. The run pin's recorded config shows the value. The repo-only
  benchmark runs every agent without a web tool; SAG's own fixed downloads
  (JDK, GraalVM, Maven, the uv installer, apt) and the shell inside the
  container are unchanged.
- **Yes/no settings read strictly.** `SAG_WEB_SEARCH_ENABLED` and
  `SAG_ADOPT_EXISTING_CONTAINER` take true/1/yes/on or false/0/no/off in any
  case; any other value stops SAG with an error naming the variable, so a
  typo can neither turn the web off nor leave adoption off unnoticed.

### The verdict says what happened, in measured terms (2026-10-22)

- **The word follows the pinned command.** A grounded coding of every
  non-success cell of a 52-project run showed that `partial` mixed two opposite
  cases: six runs whose CI command passed with CI-equal modules and tests but
  one SAG self-check unconfirmed, and six whose CI command failed or never
  finished. The build judgment came from class files on disk and was `success`
  in all 52 cells, so a failed command never read `failed`. With a pinned task
  the word now follows the command's result and nothing else; without one, the
  terminal build receipt's exit code decides the build judgment, with class
  files only as a fallback.
- **Measured dimensions beside the word.** `verdict.json` (schema v6) carries
  `ci_command` (result, steps passed, first unpassed step and exit code,
  toolchain as pinned, sources unchanged), `official_ci` (this run's modules
  and tests beside the CI cell it was handed), `sag_checks` (four checks, each
  confirmed or with the sentence that says why not) and `run_control`
  (ended normally, time limit, job-control failure). Conflicts are split into
  project conflicts and knowledge conflicts; the union stays.
- **The card, in this order:** CI command, Official CI, Not confirmed by SAG,
  Run, Summary (derived), Coverage, Report — on the console, in the markdown
  card, in the host report and in the Workbench. The gloss for
  `build_requirements_unavailable` now says what was undecided (a Maven
  profile's activation), and `integration-test` through `deploy` count as
  build lifecycle phases.

### Provisioning and phases (2026-10-21)

- **Provision from the pinned task.** With a pinned task the harness checks
  out the pinned commit and installs the pinned JDK and Maven as controller
  actions before the first model turn, and closes the provision phase itself
  when all of that succeeded (`SAG_PROVISION_FROM_TASK`, default on). Over 7
  paired projects: −25.6% tokens, provision model requests 18 → 0.
- **Test-phase reuse on by default.** When the build phase already proved the
  pinned tests, the test phase closes through the real gate without a model
  turn (`SAG_REUSE_VERIFIED_TEST_PHASE`): −27.6% tokens mean, test-phase
  model requests 13 → 0, advisor consults halved, no outcome changed.
- **Survey facts in the analyze brief, a report turn only for non-green runs**,
  and receipt reads for `search file:` targets, from the earlier lever rounds.

### The project's commands run as a user (2026-10-22)

- `SAG_PROJECT_USER` names an unprivileged account for Maven, Gradle, pip,
  pytest and the bash tool; SAG's control work (apt, alternatives, receipts,
  probes) stays root. The orchestrator drops privileges with `setpriv` at the
  final exec of each dispatch, the checkout is handed to the user after clone,
  `jcmd`/`jstack` attach as the user, and a passwordless `sudo` hint appears on
  a permission-denied error. `docker/project-user/` adds the account to the
  pinned benchmark image. Three projects whose tests depend on file permissions
  (commons-io, xmlgraphics-batik, commons-vfs) now complete.
- **Follow-ups the first user run found:** project commands run with
  `umask 022` (`docker exec` sessions start with 0000, so every file a build
  wrote was world-writable); a stalled job whose shell leader exited after TERM
  is still killed when every live member of the group is in the job's session;
  stall diagnostics dump every JVM in the group, newest first.

### Java versions with five parts (2026-11-10)

- Ubuntu 24.04's `openjdk-17-jdk` moved to `17.0.21.0.3`; JEP 322 allows any
  number of numeric parts. The Java version reader accepted at most four, so
  the version was unknown and could satisfy no requirement: `env register`
  refused the JDK 17 the provision had just installed (`Registered java
  17.0.21.0.3 does not satisfy [17,)`), and every Maven call ran on the image's
  Java 8 (commons-csv r2 and r3 of the 2026-11-10 regression run). The reader
  now keeps every numeric part, `17.0.21` and `17.0.21.0.0` are the same
  version, and qualified strings (`17.0.21.0.3+1`) stay unknown.
- The toolchain manager reads all five parts from `java -version` (it kept
  `17.0.21.0`), counts every part in exact and range checks for any tool,
  treats `3.9` and `3.9.0` as one version, and picks the highest registered
  version by version order whatever the lengths (it chose 17 over 17.0.1).

### Task completion

- Tracked files that the required command itself rewrote (a test suite
  regenerating its fixtures) no longer make the task `unavailable`: the
  before/after worktree snapshots of the command's own invocations attribute
  them, and the record lists them as `source_changes_by_task`.
- A non-canonical `working_directory` (`/workspace/x/.`) is written in
  canonical form by the engine's parameter normalizer; a path outside
  `/workspace` is refused with `INVALID_WORKING_DIRECTORY`; a contract that
  fails validation reports `CONTRACT_REJECTED: <reason>` instead of a
  persistence failure.
- Surefire's `TEST-TestSuite.xml` copy of a TestNG run (19 MB of logged output
  in casbin-jcasbin) is read for its tags only, within the bound of the native
  TestNG record, instead of counting as a dropped report file.
- A pinned commit that no branch reaches is fetched directly before the
  checkout fails, in SAG's clone and in the harness's baseline clone.

### Benchmark harness

- `scripts/freeze_benchmark_definitions.py` builds review-required definitions
  from a project's CI log and POM; the harness and the SAG CLI admit them with
  `--allow-review-required` (task completion scored, requirement groups
  `unavailable`).
- The model gateway records a request that failed while connecting as
  `provider_reached: false`; the usage reader counts it apart and keeps the
  run total defined, since nothing reached the provider.
- The passive observer binds a pinned Maven launch behind leading `NAME=value`
  prefixes, through a launcher named `mvn-<version>`, and for sequential
  pinned builds inside one shell call. The Claude Code arm's shell may wait as
  long as the attempt budget; both baseline arms' shells run with
  `LANG=C.UTF-8`.
- The process tracer watches the agent's Maven launcher only. Following
  children (`strace -ff`) put every Maven JVM thread and surefire fork under
  ptrace, which stops each thread on every system call; in the pinned image
  curator's TestCuratorCache.testGreaterThan64kZNodes failed 3 of 3 under it
  and passed 3 of 3 without it, and the baseline arms' test classes ran a
  median 1.5 to 1.7 times SAG's time. The observer reads only the launcher's
  exit line, which tracing the launcher alone keeps.
- A Bash call that Claude Code refuses at input validation never runs and
  reaches no hook; the observer no longer counts it as a capture gap. Only an
  error result carrying that refusal exempts a call.

### Dependencies

- litellm 1.83.7 → 1.106.2 (the October 2026 advisories); the gateway imports
  litellm's Anthropic adapters from their new module path.
- The dependency is `litellm[mcp]==1.106.2` (2026-11-10). litellm 1.106.2's
  `completion()` imports its MCP handler whenever `tools` is passed, and that
  handler imports the `mcp` package, which litellm declares only under its
  `mcp` and `proxy` extras. With plain `litellm`, an environment built from
  SAG's own lock had no `mcp`, and every native executor turn aborted with
  `No module named 'mcp'` before a request was sent. The extra adds `mcp`
  2.3.0, `mcp-types`, `httpx2`, `httpcore2` and their dependencies, and changes
  no other locked version. A test now makes a real tool-carrying `litellm.completion` call
  against a refused local port and requires a connection error, not an import
  error. The other litellm tests replace `completion` with a fake, which is why
  none of them caught this.

### The record and its derivations

- **One ledger, two derivations.** Everything a run states about itself now
  comes from `control_events.jsonl`, the append-only control ledger the engine
  writes on the host and mirrors into the container. The **trajectory**
  (`src/sag/trajectory/`) folds it into turns — call, result, grading, recorded
  span, token bill; the **result card** (`src/sag/result_card/`) states the run
  as seven rows in a fixed order. Console logs are no longer a source anywhere.
- **`sag trajectory`** prints a session as a table (one line per turn, as the
  run happened), as the trajectory document (`--format json`, `--detail full`),
  or tails a running session (`--follow`). **`sag result`** prints the card from
  a container or a recorded session directory (`--json` for programs).
  `sag inspect --turn N` shows one turn end to end.
- Each turn's `turn_record` carries the engine's own start and end for the turn
  and its token bill; phase calls carry the outcome the model stated beside the
  word the gate delivered.

### Terminal

- **Turn stream.** The console prints one readable line per turn, live, grouped
  under phase bands, in place of a log that was mostly docker-exec noise. A
  turn's outcome line is settled when the ledger records the turn, so the
  duration it prints is the one the trajectory, the report, and the Workbench
  print. A gate continuation appears only when the gate's word differs from what
  the model stated. Warnings written to the console no longer land inside an
  open turn line: the log sink lets the stream finish its line first.
- **Result block.** The run ends with the seven-row card. Exit code follows the
  Setup row.
- The console shows warnings only by default; `--verbose` opens the debug log.
  Validator probes whose negative answer is expected, and the orchestrator's
  head-and-tail output cut, are logged as facts at DEBUG rather than as failures.

### Report

- **Rendered on the host at run end**, from the record, after the run's last
  event — so it states the run that finished (the in-loop report was written one
  turn before the run ended and disagreed with the terminal by a turn and nine
  seconds). Written into the session directory and copied back into the
  container, best-effort. Sections: header, Result, What was set up, The run
  (one row per turn), Tokens, Evidence (counted, with the commands that open
  it), Evidence accounting; blockers directly under the Result table when
  there are any.
- The in-loop `report` tool now writes only the header and the Result table in
  setup mode; the report phase gate is unchanged.
- The Setup row's phase fraction counts the run's phases from the ledger rather
  than the judgment's records, which are written before the report phase
  exists; a phase that closed blocked is not counted as finished.

### Advisor accounting

- The advisor's own model calls are recorded on the turn that consulted it —
  in the ledger's `turn_record`, in `token_usage.csv`, on the trajectory's
  `advisor_tokens`, on the card's `advisor_tokens_in/out` — and shown apart
  from the executing model's spend on every surface. Where a total is shown it
  is labelled as the sum of the two. The advisor's model name resolves from the
  run pin's `same-model` mode.

### Workbench

- Result band (collapsible) above the tabs; Overview with time and token tiles
  and an attention list that appears only when something needs attention; a
  Turns tab with three per-turn strips (model tokens, advisor tokens, duration)
  whose hover panel says what the turn ran; an Official CI tab; evidence
  accounting; a header that names the model and the advisor. The disconnected
  `--ui` mode is retired.
- The card's measurements arrive as `dimensions` on the API; the Workbench
  leads with this run's Build and Tests, shows task verification only when a
  task was supplied and the CI comparison only when a CI reference was, and a
  **Flow** tab (goal, phase timeline, tasks, iterations, clickable tool calls
  with output and observation details) replaces the Turns tab.

### Development

- `scripts/ship_gate.py` runs vitest, the TypeScript build, the bundle, and
  pytest, and reports each leg. Archived real runs under
  `tests/fixtures/trajectory/` and `tests/fixtures/report_document/` replay
  end to end as fences for every surface.

## [0.3.0] - 2026-06-14

This release reworks how SAG drives a project setup. An engine-owned **phase
machine** replaces the model-managed task bookkeeping that caused most loop
waste; a single **verdict policy** makes the CLI banner, exit code, and report
always agree; long builds run **detached** instead of being killed by a
per-command timeout; the tool surface is consolidated from twelve tools to six
behind a uniform result envelope; and the Workbench gains a context trace,
a phase timeline, and workspace deletion.

### Agent loop and reliability

- **Phase machine for `sag project`.** Setup now runs as a fixed, engine-driven
  sequence: provision -> analyze -> build -> test -> report. The model works
  freely inside a phase and signals with one tool (`phase`: done / blocked /
  note); the engine validates the "done" claim against physical evidence,
  advances, and rebuilds a clean context window for the next phase. This retires
  the `manage_context` ceremony for setup runs (previously 18-26 calls per run).
- **`blocked` escape valve.** A phase that genuinely cannot finish is recorded
  honestly and the run degrades to partial/failed, instead of looping to the
  iteration cap.
- **Per-phase iteration floors.** No phase has a fixed quota; a phase is only
  cut short when continuing would starve the minimum needs of later phases, so a
  hard build can use the iterations an easy clone saved while the run still
  always reaches the report phase.
- **Dispatch-and-poll for long builds.** Long Maven/Gradle/bash commands run
  detached with output to an in-container log; if a command is still running
  when its soft window closes, the agent polls the log tail across iterations
  rather than the build being SIGKILLed. A global wall-clock cap
  (`SAG_MAX_WALL_CLOCK_SECONDS`, default 7200s) bounds the whole run. Builds that
  previously ran for hours against an unenforced timeout are now bounded.
- **Toolchain provisioning.** The detected JDK is installed for Gradle projects,
  and a Maven that satisfies a pom's enforced minimum is provisioned before the
  first build instead of after repeated failures.
- **Completion-integrity gates.** Build/test work cannot be marked complete
  without real artifacts or test reports; a documented-but-unremediated
  toolchain requirement blocks completion; the run cannot report success with a
  failed build task and zero artifacts.
- **Single verdict kernel.** One ordering (failed < partial < success) feeds the
  report header, CLI banner, exit code, and Workbench state, so they can no
  longer disagree. A build-green run with no test evidence is reported as
  partial, not a full success.
- **Collision-free task ids and idempotent re-planning.** Task ids come from a
  monotonic per-trunk sequence (never reused), and the analyzer no longer
  rewrites the plan when build evidence already identifies the project, ending
  the re-plan churn that could consume an entire run.

### Tools and context architecture

- **Six tools instead of twelve.** `bash`, `files`, `build` (Maven/Gradle behind
  one verb set: deps / compile / test / package), `project` (clone / provision /
  analyze / env), `search` (refs / files / job logs / web), and `report`. Legacy
  tool names alias to their successors so model drift degrades gracefully.
- **Uniform result envelope.** Every tool returns `verdict / facts / output /
  suggestions / refs`. Large output goes to a stored ref ("links, not dumps")
  retrievable via `search`, keeping the agent's context window lean.
- **Context journal.** Each iteration records what composed its prompt (segments,
  token counts, deltas, intro/ledger text) to an in-container journal, so a run
  can be replayed step by step.
- **Attempt-ledger compaction.** Long phases compact older history into a
  one-line-per-attempt ledger; failed approaches stay visible so the agent does
  not retry them blindly.
- **Evidence-driven reporting.** Tool results, task completion, and the final
  report are built from physical evidence (artifact and test-report parsing)
  rather than model-asserted prose.

### Web Workbench

- **Context trace.** A timeline view of a run: trunk goal -> phases ->
  iterations -> tool actions, with thoughts, observations, output refs, and the
  journal window per iteration. Long iteration lists paginate on demand.
- **Phases tab and API.** Phase histories and context journals are exposed at
  `/api/workspaces/{id}/phases` and `.../phases/{phase}/journal`.
- **Delete workspace.** Remove a workspace and its container from the dashboard,
  including stopped or already-gone containers, with a confirm dialog.
- **Dashboard redesign.** A documented design system (calm mission-control:
  status earns color, machine values in mono, flat-by-default), truthful
  build/test/report status, attention-ordered launches, and a first-run empty
  state.
- **Per-workspace session isolation** and a negative cache for unresolvable
  session ids, which removes a Docker-exec storm behind a stale "Workspace data
  unavailable" banner.

### CLI

- **`sag inspect`** renders phase timelines and per-iteration context windows
  from a live container or a recorded session, for debugging what the model saw.
- **Quieter logging** for non-agent CLI paths.

### Fixed

- Report header, dashboard, CLI banner, and exit code no longer report different
  verdicts for the same run.
- Dashboard build state showing "unknown" for completed setups.
- Gradle build validation no longer passes on the `.gradle` cache directory
  alone; it requires compiled outputs and excludes wrapper/tooling jars.
- A near-96% test pass rate is no longer overridden to a failure by a
  zero-tolerance gate; the documented threshold policy is the single source.

[0.3.0]: https://github.com/Codegass/Setup-Agent/compare/0.2.0...0.3.0
