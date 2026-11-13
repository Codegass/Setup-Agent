"""The JDK majors a repository's own CI configuration builds and tests on.

The fixtures under tests/fixtures/ci_java/<project>/ are copies of the
projects' own workflow files at the commit named in each file's first line.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sag.tools.internal.ci_java_versions import (
    MAX_CI_FILE_BYTES,
    MAX_CI_FILES,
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
    ],
)
def test_which_run_scripts_are_tested_builds(script, tested):
    assert runs_tested_build(script) is tested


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
