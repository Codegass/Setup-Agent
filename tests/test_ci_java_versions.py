"""The JDK majors a repository's own CI configuration builds and tests on.

The fixtures under tests/fixtures/ci_java/<project>/ are copies of the
projects' own workflow files at the commit named in each file's first line.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sag.tools.internal.ci_java_versions import (
    MAX_CI_FILE_BYTES,
    MAX_CI_FILES,
    MAX_CI_TOTAL_BYTES,
    ci_candidate_paths,
    java_major_from_ci_value,
    read_ci_java_versions,
    runs_tested_build,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ci_java"


def _project_files(project: str) -> dict:
    root = FIXTURES / project
    return {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _workflow(text: str, name: str = "ci.yml") -> dict:
    return {f".github/workflows/{name}": text}


def _jobs(result):
    return {
        major: sorted({job for _path, job in origins}) for major, origins in result.sources.items()
    }


# --- real repositories -------------------------------------------------------


def test_commons_validator_names_every_released_matrix_jdk_and_not_the_experimental_ones():
    result = read_ci_java_versions(_project_files("commons-validator"))
    assert result.majors == (8, 11, 17, 21, 25, 26)
    # 27-ea and 28-ea are `experimental: true` include entries: they name nothing.
    assert 27 not in result.majors and 28 not in result.majors
    assert 27 not in result.other_majors and 28 not in result.other_majors
    assert all(
        (".github/workflows/maven.yml", "build") in origins for origins in result.sources.values()
    )
    # The monthly data-source check (JDK 8) runs `mvn --batch-mode -PDomainValidatorTest`:
    # the project's default goal, which runs the tests. It adds no major.
    assert result.sources[8] == (
        (".github/workflows/data-source-check.yml", "datacheck"),
        (".github/workflows/maven.yml", "build"),
    )
    # CodeQL's job builds to analyse; its JDK is not a candidate.
    assert result.files == (
        ".github/workflows/data-source-check.yml",
        ".github/workflows/maven.yml",
    )


def test_gctoolkit_counts_only_the_build_job_not_codeql_publish_or_release():
    result = read_ci_java_versions(_project_files("gctoolkit"))
    # Counted: maven.yml job `build` (./mvnw -B verify on matrix 11, 17, 21).
    # Not counted: codeql-analysis.yml `analyze` (a code-scanning job), and the
    # publish / release_to_github / jreleaser jobs, whose ./mvnw calls run only
    # plugin goals (help:evaluate, release:prepare, versions:set, jreleaser:release).
    assert result.majors == (11, 17, 21)
    assert _jobs(result) == {11: ["build"], 17: ["build"], 21: ["build"]}
    assert result.files == (".github/workflows/maven.yml",)
    assert ((".github/workflows/publish.yml", "publish")) in result.other_sources[11]
    assert ((".github/workflows/codeql-analysis.yml", "analyze")) in result.other_sources[17]


def test_iotdb_sonar_job_with_skipped_tests_is_not_a_test_running_build():
    result = read_ci_java_versions(_project_files("iotdb"))
    assert result.majors == (17,)
    assert _jobs(result) == {17: ["unit-test"]}
    # sonar sets up JDK 21 but its only build call passes -DskipTests.
    assert result.other_majors == (21,)
    assert result.other_sources[21] == ((".github/workflows/sonar-codecov.yml", "sonar"),)


def test_guice_setup_inside_a_local_composite_action_uses_the_callers_matrix():
    result = read_ci_java_versions(_project_files("guice"))
    assert result.majors == (11, 17, 21)
    assert ".github/actions/maven-test/action.yml" in result.files_read
    assert (".github/workflows/ci.yml", "maven-test") in result.sources[17]
    assert (".github/workflows/ci.yml", "maven-test") in result.sources[21]
    # bazel-test runs no Maven or Gradle build: its matrix JDKs are not candidates.
    assert all(job != "bazel-test" for _path, job in result.sources.get(21, ()))


def test_logging_flume_reusable_workflow_java_version_input_counts():
    result = read_ci_java_versions(_project_files("logging-flume"))
    assert result.majors == (17,)
    assert (".github/workflows/build.yaml", "build") in result.sources[17]


def test_gson_several_jobs_and_several_jdks():
    result = read_ci_java_versions(_project_files("gson"))
    assert result.majors == (11, 17, 21, 25)
    assert (".github/workflows/build.yml", "build") in result.sources[11]
    assert (".github/workflows/build.yml", "build-gson-subset") in result.sources[21]
    # -Dmaven.test.skip jobs set up 17 too, but 17 is also a tested major.
    assert (".github/workflows/check-android-compatibility.yml", "check-android-compatibility") in (
        result.other_sources[17]
    )


def test_mug_names_a_single_non_lts_major():
    result = read_ci_java_versions(_project_files("mug"))
    assert result.majors == (24,)


# --- value forms -------------------------------------------------------------

_RUN = "      - run: mvn -B verify\n"


def _setup_job(value: str, *, matrix: str = "", env: str = "", job_env: str = "") -> str:
    return (
        f"{env}"
        "jobs:\n"
        "  build:\n"
        f"{job_env}"
        f"{matrix}"
        "    steps:\n"
        "      - uses: actions/setup-java@v4\n"
        "        with:\n"
        f"          java-version: {value}\n"
        f"{_RUN}"
    )


@pytest.mark.parametrize(
    "value, majors",
    [
        ("1.8", (8,)),
        ("'17'", (17,)),
        ("17.0.x", (17,)),
        ("8.0.452", (8,)),
        ("21", (21,)),
        ("|\n            11\n            17\n            21", (21,)),
        # The LAST listed version, not the newest one.
        ("|\n            21\n            17\n            11", (11,)),
        ("21-ea", ()),
        ("latest", ()),
        ("lts", ()),
        ("EA", ()),
        ("25-beta", ()),
    ],
)
def test_literal_value_forms(value, majors):
    assert read_ci_java_versions(_workflow(_setup_job(value))).majors == majors


def test_version_value_parser():
    assert java_major_from_ci_value(1.8) == 8
    assert java_major_from_ci_value(17) == 17
    assert java_major_from_ci_value("17.0.x") == 17
    assert java_major_from_ci_value("26-ea") is None
    assert java_major_from_ci_value("x17") is None
    assert java_major_from_ci_value(True) is None


def test_matrix_value_with_include_and_exclude():
    matrix = (
        "    strategy:\n"
        "      matrix:\n"
        "        java: [8, 11, 17]\n"
        "        include:\n"
        "          - java: 21\n"
        "          - java: 25\n"
        "            experimental: true\n"
        "        exclude:\n"
        "          - java: 11\n"
    )
    result = read_ci_java_versions(_workflow(_setup_job("${{ matrix.java }}", matrix=matrix)))
    assert result.majors == (8, 17, 21)


def test_exclude_naming_another_axis_too_removes_nothing():
    matrix = (
        "    strategy:\n"
        "      matrix:\n"
        "        java: [11, 17]\n"
        "        os: [ubuntu, windows]\n"
        "        exclude:\n"
        "          - java: 11\n"
        "            os: windows\n"
    )
    result = read_ci_java_versions(_workflow(_setup_job("${{ matrix.java }}", matrix=matrix)))
    assert result.majors == (11, 17)


def test_env_value_from_job_and_from_workflow():
    job = _setup_job("${{ env.JDK }}", job_env="    env:\n      JDK: '21'\n")
    assert read_ci_java_versions(_workflow(job)).majors == (21,)
    workflow = _setup_job("${{ env.JDK }}", env="env:\n  JDK: 17\n")
    assert read_ci_java_versions(_workflow(workflow)).majors == (17,)


def test_inputs_expression_and_version_file_input_are_skipped_and_recorded():
    result = read_ci_java_versions(_workflow(_setup_job("${{ inputs.java }}")))
    assert result.majors == ()
    assert any("inputs.java" in reason for reason in result.skipped)
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n"
        "        with:\n          java-version-file: .java-version\n"
        f"{_RUN}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert any("java-version-file" in reason for reason in result.skipped)


@pytest.mark.parametrize(
    "script, tested",
    [
        ("mvn -B verify", True),
        ("./mvnw --batch-mode", True),
        ("mvn clean install -DskipTests", False),
        ("mvn clean install -DskipTests=true", False),
        ("mvn -DskipTests=false verify", True),
        ("mvn package -Dmaven.test.skip", False),
        ("./gradlew build -x test", False),
        ("./gradlew build -x check", False),
        ("./gradlew build", True),
        ("gradle integrationTest", True),
        ("./mvnw help:evaluate -Dexpression=project.version -q", False),
        ("mvn -f pom.xml test", True),
        ("echo mvn verify", False),
        ("cd sub && MAVEN_OPTS=-Xmx1g mvn -B verify", True),
        # A shell variable is not a goal: this runs the default goal
        # (httpcomponents-client maven.yml).
        ('./mvnw -V --file pom.xml -Dv="${V}" ${HC_PROFILE_ARGS} -Pdocker', True),
        ("./gradlew $GRADLE_ARGS", True),
        ("mvn clean install -DskipTests\nmvn -P it clean test", True),
        # A version or help check is not a build.
        ("mvn -v", False),
        ("mvn --version", False),
        ("mvn -version", False),
        ("mvn -h", False),
        ("./mvnw --help", False),
        ("gradle --version", False),
        ("./gradlew -v", False),
        ("./gradlew --help", False),
        ("./gradlew -h", False),
        # Capital -V shows the version and then builds.
        ("mvn -V -B verify", True),
        # Builds behind shell keywords, grouping and launchers.
        ("if true; then mvn verify; fi", True),
        ("for i in 1; do mvn verify; done", True),
        ("if mvn -B verify; then echo ok; fi", True),
        ("if [ -n x ]; then echo; else ./mvnw -B verify; fi", True),
        ("(cd sub && mvn verify)", True),
        ("{ mvn verify; }", True),
        ("! mvn verify", True),
        ("xvfb-run -a mvn verify", True),
        ("xvfb-run --auto-servernum -s '-screen 0 1024x768x24' ./mvnw verify", True),
        ("timeout 60m ./gradlew test", True),
        ("sudo -E mvn verify", True),
        ("bash -c 'mvn verify'", True),
        ('sh -c "./gradlew check"', True),
        ("bash -c 'mvn -DskipTests package'", False),
        # Tests switched off in other spellings.
        ("mvn -Dmaven.test.skip.exec=true verify", False),
        ("MAVEN_OPTS=-DskipTests mvn verify", False),
        ("MAVEN_ARGS='-B -DskipTests' mvn verify", False),
        ("MAVEN_OPTS=-Xmx1g mvn -DskipTests=false verify", True),
        ("./gradlew build --exclude-task=test", False),
        ("./gradlew build --exclude-task test", False),
    ],
)
def test_which_run_scripts_are_tested_builds(script, tested):
    assert runs_tested_build(script) is tested


def test_a_version_check_beside_a_build_with_tests_off_is_not_a_tested_build():
    text = (
        "jobs:\n  release:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 21\n"
        "      - run: mvn -v\n"
        "      - run: mvn -B -DskipTests package\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (21,)


@pytest.mark.parametrize(
    "where",
    [
        "step",
        "job",
        "workflow",
    ],
)
def test_tests_switched_off_through_maven_args_in_an_env_block(where):
    env = "MAVEN_ARGS: -B -DskipTests\n"
    workflow_env = f"env:\n  {env}" if where == "workflow" else ""
    job_env = f"    env:\n      {env}" if where == "job" else ""
    step_env = f"        env:\n          {env}" if where == "step" else ""
    text = (
        f"{workflow_env}"
        "jobs:\n  build:\n"
        f"{job_env}"
        "    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: mvn verify\n"
        f"{step_env}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (17,)


def test_maven_opts_without_a_skip_flag_still_counts():
    text = (
        "env:\n  MAVEN_OPTS: -Xmx2g\n"
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: mvn verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (17,)


def test_a_job_with_tests_switched_off_names_other_majors_only():
    text = (
        "jobs:\n  docs:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 21\n"
        "      - run: mvn -B site -DskipTests\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (21,)


# --- robustness --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "jobs: [unclosed",
        "- a\n- b\n",
        "on: push\nname: x\n",
        "jobs:\n  build:\n    strategy:\n      matrix: ${{ fromJSON(needs.a.outputs.m) }}\n"
        "    steps:\n      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ matrix.java }}\n      - run: mvn verify\n",
        "on:\n  push: {}\njobs:\n  build:\n    runs-on: ubuntu\n",
        "base: &b\n  java-version: 17\njobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          <<: *b\n      - run: mvn verify\n",
        "jobs:\n  build: 3\n  other:\n    steps: notalist\n",
    ],
)
def test_bad_workflows_never_raise(text):
    result = read_ci_java_versions(_workflow(text))
    assert isinstance(result.majors, tuple)


def test_unparseable_list_and_jobless_files_are_listed_as_skipped():
    files = {
        ".github/workflows/a.yml": "jobs: [unclosed",
        ".github/workflows/b.yml": "- a\n- b\n",
        ".github/workflows/c.yml": "name: x\n",
        ".github/workflows/d.yml": None,
    }
    result = read_ci_java_versions(files)
    for name in "abcd":
        assert any(reason.startswith(f".github/workflows/{name}.yml") for reason in result.skipped)


def test_a_matrix_given_as_an_expression_is_skipped_with_its_reason():
    text = (
        "jobs:\n  build:\n    strategy:\n      matrix: ${{ fromJSON(needs.a.outputs.m) }}\n"
        "    steps:\n      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ matrix.java }}\n      - run: mvn verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert any("matrix" in reason for reason in result.skipped)


def test_anchors_and_merges_are_read():
    text = (
        "base: &b\n  java-version: 17\njobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          <<: *b\n      - run: mvn verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (17,)


def test_an_oversized_file_is_skipped_not_read():
    big = _setup_job("17") + "#" + "x" * (MAX_CI_FILE_BYTES + 10) + "\n"
    files = {**_workflow(big, "big.yml"), **_workflow(_setup_job("21"), "small.yml")}
    result = read_ci_java_versions(files)
    assert result.majors == (21,)
    assert any(reason.startswith(".github/workflows/big.yml") for reason in result.skipped)


def test_a_two_megabyte_file_never_raises():
    text = "jobs:\n" + "".join(f"  j{i}:\n    steps: []\n" for i in range(60_000))
    assert len(text) > 1_000_000
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()


def _alias_bomb(levels: int, name: str = "n") -> str:
    """Nested YAML aliases: tiny text, a structure 10**levels leaves wide."""
    lines = [f"  {name}0: &{name}0 [x, x, x, x, x, x, x, x, x, x]\n"]
    for level in range(1, levels + 1):
        refs = ", ".join([f"*{name}{level - 1}"] * 10)
        lines.append(f"  {name}{level}: &{name}{level} [{refs}]\n")
    return "".join(lines)


def test_an_alias_bomb_in_an_env_value_is_skipped_quickly_with_a_short_reason():
    # 9 levels: under 1 KB of text, 10**10 leaves if anything walks or prints it.
    text = (
        "env:\n" + _alias_bomb(9) + "  J: *n9\n"
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ env.J }}\n"
        "      - run: mvn verify\n"
    )
    assert len(text) < 1024
    started = time.monotonic()
    result = read_ci_java_versions(_workflow(text))
    assert time.monotonic() - started < 2.0
    assert result.majors == ()
    assert any("env value is not a literal" in reason for reason in result.skipped)
    assert sum(len(reason) for reason in result.skipped) < 2000


def test_alias_bombs_in_a_matrix_are_never_compared_or_printed():
    text = (
        "x:\n" + _alias_bomb(9, "a") + _alias_bomb(9, "b") + "jobs:\n  build:\n"
        "    strategy:\n      matrix:\n        java: [17, *a9]\n"
        "        include:\n          - java: *b9\n        exclude:\n          - java: *b9\n"
        "    steps:\n      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ matrix.java }}\n      - run: mvn verify\n"
    )
    started = time.monotonic()
    result = read_ci_java_versions(_workflow(text))
    assert time.monotonic() - started < 2.0
    assert result.majors == (17,)
    assert sum(len(reason) for reason in result.skipped) < 2000


def test_alias_amplified_jobs_and_steps_stay_within_a_work_budget():
    # One anchored pair of steps, aliased 500 times into a job, which is aliased
    # 500 times: 250,000 steps from about 11 KB of text.
    steps = ", ".join(["*s"] * 500)
    jobs = "".join(f"  j{i}: *job\n" for i in range(1, 500))
    text = (
        "x:\n  s: &s {uses: actions/setup-java@v4, with: {java-version: 17}, run: mvn -B verify}\n"
        f"jobs:\n  j0: &job\n    steps: [{steps}]\n{jobs}"
    )
    started = time.monotonic()
    result = read_ci_java_versions(_workflow(text))
    assert time.monotonic() - started < 2.0
    assert result.majors == (17,)
    assert any("work budget" in reason for reason in result.skipped)


def test_files_past_the_total_byte_budget_are_skipped():
    filler = "#" + "x" * 150_000 + "\n"
    files = {
        f".github/workflows/w{i:02d}.yml": _setup_job("17") + filler
        for i in range(MAX_CI_TOTAL_BYTES // 150_000 + 2)
    }
    result = read_ci_java_versions(files)
    assert result.majors == (17,)
    assert sum(len(files[path]) for path in result.files_read) <= MAX_CI_TOTAL_BYTES
    assert any("total" in reason for reason in result.skipped)


def test_ci_candidate_paths_keeps_the_listing_within_the_bounds():
    listing = [(f".github/workflows/w{i:02d}.yml", 100) for i in range(MAX_CI_FILES + 1)]
    listing += [
        (".github/workflows/zz-big.yml", MAX_CI_FILE_BYTES + 1),
        (".java-version", 5000),
        (".sdkmanrc", 20),
        ("README.md", 10),
    ]
    paths, skipped = ci_candidate_paths(listing)
    workflows = [path for path in paths if path.startswith(".github/")]
    assert len(workflows) == MAX_CI_FILES
    assert ".github/workflows/w60.yml" not in paths
    assert ".github/workflows/zz-big.yml" not in paths
    assert ".java-version" not in paths
    assert ".sdkmanrc" in paths
    assert "README.md" not in paths
    for name in ("w60.yml", "zz-big.yml", ".java-version"):
        assert any(name in reason for reason in skipped)


def test_ci_candidate_paths_stops_at_the_total_byte_budget():
    size = MAX_CI_FILE_BYTES
    listing = [(f".github/workflows/w{i:02d}.yml", size) for i in range(MAX_CI_FILES)]
    paths, skipped = ci_candidate_paths(listing)
    assert len(paths) * size <= MAX_CI_TOTAL_BYTES
    assert len(paths) == MAX_CI_TOTAL_BYTES // size
    assert any("total" in reason for reason in skipped)


def test_at_most_sixty_files_are_read():
    files = {f".github/workflows/w{i:02d}.yml": _setup_job("17") for i in range(MAX_CI_FILES + 1)}
    result = read_ci_java_versions(files)
    assert len(result.files_read) == MAX_CI_FILES
    assert any("more than" in reason for reason in result.skipped)
    assert result.majors == (17,)


# --- version files -----------------------------------------------------------


@pytest.mark.parametrize(
    "name, text, major",
    [
        (".java-version", "21\n", 21),
        (".java-version", "17.0.2\n", 17),
        (".sdkmanrc", "# sdk env\njava=21.0.2-tem\nmaven=3.9.6\n", 21),
        (".tool-versions", "maven 3.9.6\njava temurin-21.0.2+13\n", 21),
        (".sdkmanrc", "java=26.ea.1-open\n", None),
    ],
)
def test_version_files(name, text, major):
    result = read_ci_java_versions({name: text})
    assert result.version_file_major == major
    assert result.version_file == (name if major else None)


def test_version_files_are_not_used_when_workflows_name_a_major():
    files = {**_workflow(_setup_job("17")), ".java-version": "21\n"}
    result = read_ci_java_versions(files)
    assert result.majors == (17,)
    assert result.version_file_major is None


def test_a_project_subdirectory_version_file_comes_before_the_repository_root_one():
    # The project lives at java/ below the repository root; its own version
    # file is read first, the root one only when the project has none.
    files = {"java/.java-version": "17\n", ".java-version": "21\n"}
    result = read_ci_java_versions(files)
    assert result.version_file_major == 17
    assert result.version_file == "java/.java-version"
    result = read_ci_java_versions({".java-version": "21\n", "java/.sdkmanrc": "maven=3.9.6\n"})
    assert result.version_file_major == 21
    assert result.version_file == ".java-version"


def test_ci_candidate_paths_keeps_a_project_subdirectory_version_file():
    paths, skipped = ci_candidate_paths(
        [("java/.java-version", 3), ("java/.sdkmanrc", 5000), ("java/README.md", 3)]
    )
    assert paths == ["java/.java-version"]
    assert any("java/.sdkmanrc" in reason for reason in skipped)


# --- the JDK the build step is launched on -----------------------------------
#
# After actions/setup-java runs, JAVA_HOME and the front of PATH are those of
# the last run; earlier JDKs stay installed and reachable only through
# JAVA_HOME_<major>_<ARCH>. So a JDK a job installs only as a Maven toolchain
# is not a JDK the CI builds on.


def test_httpcomponents_client_launches_maven_on_17_and_installs_the_matrix_as_toolchains():
    # .github/workflows/maven.yml of apache/httpcomponents-client at
    # be07c77297576b08bc01bb93789eca6f5f9bf850: "Set up toolchain JDK
    # ${{ matrix.java }}" (8, 11, 17, 21), then "Set up JDK 17 for Maven",
    # then "Build with Maven".
    result = read_ci_java_versions(_project_files("httpcomponents-client"))
    assert result.majors == (17,)
    assert result.sources[17] == ((".github/workflows/maven.yml", "build"),)
    assert result.other_majors == (8, 11, 21)
    for major in (8, 11, 21):
        assert result.other_sources[major] == ((".github/workflows/maven.yml", "build"),)


def test_httpcomponents_core_launches_maven_on_17_and_installs_the_matrix_as_toolchains():
    # .github/workflows/maven.yml of apache/httpcomponents-core at
    # 6e0fd205cfa52e59ad66e63d2e2eef8f49844697: the same shape, matrix 8, 11,
    # 17, 21, 25.
    result = read_ci_java_versions(_project_files("httpcomponents-core"))
    assert result.majors == (17,)
    assert result.other_majors == (8, 11, 21, 25)


def test_google_java_format_two_mutually_exclusive_setup_steps():
    # A regression pin: the launcher rule leaves this result unchanged (both
    # setup steps are conditional, so each adds; no build runs between them).
    # .github/workflows/ci.yml of google/google-java-format at
    # 81650924a7e3cb10bc156f822018417642f1fe31: an `if:` oracle-actions step
    # for EA (no java-version) and an `if:` setup-java step for 25 and 21.
    result = read_ci_java_versions(_project_files("google-java-format"))
    assert result.majors == (21, 25)
    assert _jobs(result) == {21: ["test-OpenJDK"], 25: ["test-OpenJDK"]}


def test_spring_grpc_a_conditional_second_setup_step_adds_to_the_launcher():
    # A regression pin: builds run both before and after the conditional step,
    # so this result is the same whether it adds or replaces; the synthetic
    # test below is the one that tells the two apart.
    # .github/workflows/check-samples-gradle.yml of spring-projects/spring-grpc
    # at db8698e9ea679b8319b9e07716c664788e856b2b: matrix 25 and 17, then an
    # `if: matrix.javaVersion == 25` JDK 24 for one Gradle step. The 17 cell's
    # last build step runs on 17, so the conditional step must not replace it.
    result = read_ci_java_versions(_project_files("spring-grpc"))
    assert result.majors == (17, 24, 25)
    assert result.other_majors == ()


def test_an_unconditional_setup_step_replaces_the_launcher():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 11\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 21\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == (21,)
    assert result.other_majors == (11,)


def test_a_build_between_two_setup_steps_runs_on_the_one_before_it():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 11\n"
        "      - run: mvn -B verify\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 21\n"
        "      - run: mvn -B verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (11, 21)


def test_an_unconditional_setup_step_that_cannot_be_resolved_clears_the_launcher():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ inputs.java }}\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (17,)
    assert any("inputs.java" in reason for reason in result.skipped)


def test_a_conditional_setup_step_that_cannot_be_resolved_keeps_the_launcher():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - if: ${{ inputs.other }}\n        uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ inputs.java }}\n"
        "      - run: mvn -B verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (17,)


def test_setup_steps_inside_a_composite_action_called_under_if_are_conditional():
    action = (
        "runs:\n  using: composite\n  steps:\n"
        "    - uses: actions/setup-java@v4\n      with:\n        java-version: 21\n"
    )
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - if: ${{ github.event_name == 'push' }}\n"
        "        uses: ./.github/actions/newer-jdk\n"
        "      - run: mvn -B verify\n"
    )
    files = {**_workflow(text), ".github/actions/newer-jdk/action.yml": action}
    # The action may not have run: 21 is added, 17 is kept.
    assert read_ci_java_versions(files).majors == (17, 21)
    # Called without `if:`, its setup step replaces the launcher.
    unconditional = text.replace("      - if: ${{ github.event_name == 'push' }}\n        uses", "      - uses")
    files = {**_workflow(unconditional), ".github/actions/newer-jdk/action.yml": action}
    result = read_ci_java_versions(files)
    assert result.majors == (21,)
    assert result.other_majors == (17,)


@pytest.mark.parametrize(
    "build_step",
    [
        "      - run: mvn -B verify\n        env:\n          JAVA_HOME: /opt/jdk-11\n",
        "      - run: JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: |\n          export JAVA_HOME=/opt/jdk-11\n          mvn -B verify\n",
    ],
)
def test_a_build_step_that_sets_java_home_itself_attributes_nothing(build_step):
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        f"{build_step}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (17,)
    assert any("JAVA_HOME" in reason for reason in result.skipped)


def test_a_variable_that_only_ends_in_java_home_is_not_a_java_home_of_the_build():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: TOOLCHAIN_JAVA_HOME=/opt/jdk-11 mvn -B verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (17,)


def test_a_conditional_resolvable_setup_step_adds_to_the_launcher():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - if: ${{ github.event_name == 'push' }}\n        uses: actions/setup-java@v4\n"
        "        with:\n          java-version: 21\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == (17, 21)
    assert result.other_majors == ()


@pytest.mark.parametrize(
    "build_step",
    [
        "      - run: |\n          echo JAVA_HOME=$JAVA_HOME\n          mvn -B verify\n",
        "      - run: |\n          echo \"JAVA_HOME=$JAVA_HOME\"\n          mvn -B verify\n",
        "      - run: |\n          grep JAVA_HOME= build.env || true\n          mvn -B verify\n",
        "      - run: mvn -B verify -Dtoolchain.home=$JAVA_HOME_11_X64\n",
    ],
)
def test_a_build_step_that_only_mentions_java_home_still_counts(build_step):
    text = (
        "jobs:\n  build:\n    strategy:\n      matrix:\n        java: [11, 17]\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n"
        "          java-version: ${{ matrix.java }}\n"
        f"{build_step}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == (11, 17)
    assert not any("JAVA_HOME" in reason for reason in result.skipped)


@pytest.mark.parametrize(
    "build_step",
    [
        "      - run: env JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: MAVEN_OPTS=-Xmx1g JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: cd core && JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: |\n          if true; then JAVA_HOME=/opt/jdk-11 mvn -B verify; fi\n",
        "      - run: |\n          export MAVEN_OPTS=-X JAVA_HOME=/opt/jdk-11\n          mvn -B verify\n",
    ],
)
def test_more_forms_of_a_build_step_setting_java_home(build_step):
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        f"{build_step}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert any("JAVA_HOME" in reason for reason in result.skipped)


@pytest.mark.parametrize("target", ['>> $GITHUB_ENV', '>> "$GITHUB_ENV"', ">> ${GITHUB_ENV}"])
def test_an_earlier_step_that_writes_java_home_to_github_env_leaves_the_launcher_unknown(target):
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 11\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        f"      - run: echo \"JAVA_HOME=$JAVA_HOME_11_X64\" {target}\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (11, 17)
    assert any("GITHUB_ENV" in reason for reason in result.skipped)


def test_a_setup_step_after_a_github_env_java_home_names_the_launcher_again():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 11\n"
        "      - run: echo \"JAVA_HOME=/opt/jdk\" >> $GITHUB_ENV\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 21\n"
        "      - run: mvn -B verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (21,)


@pytest.mark.parametrize("level", ["job", "workflow"])
def test_a_java_home_set_for_the_whole_job_leaves_the_launcher_unknown(level):
    job_env = "    env:\n      JAVA_HOME: /opt/jdk-11\n" if level == "job" else ""
    workflow_env = "env:\n  JAVA_HOME: /opt/jdk-11\n" if level == "workflow" else ""
    text = (
        f"{workflow_env}jobs:\n  build:\n{job_env}    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert result.other_majors == (17,)
    assert any("JAVA_HOME" in reason for reason in result.skipped)


def test_a_variable_that_only_ends_in_java_home_written_to_github_env_keeps_the_launcher():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: echo \"TOOLCHAIN_JAVA_HOME=$JAVA_HOME\" >> $GITHUB_ENV\n"
        "      - run: mvn -B verify\n"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == (17,)
    assert not any("GITHUB_ENV" in reason for reason in result.skipped)


@pytest.mark.parametrize(
    "build_step",
    [
        "      - run: sudo JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: sudo -E JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: sudo -u runner JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: time JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: xvfb-run -a env JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
        "      - run: cd core && nice JAVA_HOME=/opt/jdk-11 mvn -B verify\n",
    ],
)
def test_a_build_step_setting_java_home_behind_a_wrapper_attributes_nothing(build_step):
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        f"{build_step}"
    )
    result = read_ci_java_versions(_workflow(text))
    assert result.majors == ()
    assert any("JAVA_HOME" in reason for reason in result.skipped)


def test_a_wrapper_that_only_prints_java_home_still_counts():
    text = (
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/setup-java@v4\n        with:\n          java-version: 17\n"
        "      - run: |\n          sudo echo JAVA_HOME=$JAVA_HOME\n          mvn -B verify\n"
    )
    assert read_ci_java_versions(_workflow(text)).majors == (17,)
