"""A POM profile's activation is evaluated as Maven evaluates it, from facts SAG holds.

The six recorded cases at the end are cut down from what the dev3 run recorded:
the profile ids the survey left open, the build command each attempt ran and
the JDK its dispatch probe named, with each profile's activation and the part
that declares Java taken from the project's own POM.
"""

import pytest

import test_ci_comparison as comparison_fixture
import test_invocation_java_profiles as invocation_fixture
from sag.agent.verdict_dimensions import sag_checks
from sag.tools.internal.java_versions import maven_java_requirements
from sag.tools.internal.maven_profile_activation import MavenActivationFacts, MavenOsFacts

LOCATION = "/workspace/p/pom.xml"
RELEASE_21 = "<properties><maven.compiler.release>21</maven.compiler.release></properties>"


def pom(*profiles, base_release="8"):
    return (
        "<project><properties><maven.compiler.release>"
        + base_release
        + "</maven.compiler.release></properties><profiles>"
        + "".join(profiles)
        + "</profiles></project>"
    )


def profile(name, activation=None, body=RELEASE_21):
    return (
        f"<profile><id>{name}</id>"
        + (f"<activation>{activation}</activation>" if activation is not None else "")
        + body
        + "</profile>"
    )


def facts(**overrides):
    values = dict(java_version="17.0.20", command_known=True, user_properties={})
    values.update(overrides)
    return MavenActivationFacts(**values)


def evaluate(content, **overrides):
    return maven_java_requirements([(content, LOCATION)], activation=facts(**overrides))


def entry(name):
    return f"{LOCATION}:profile_activation:{name}"


def assert_active(result):
    assert result["unresolved"] == []
    assert result["compiler_release"] == "21"


def assert_inactive(result):
    assert result["unresolved"] == []
    assert result["compiler_release"] == "8"


def assert_unknown(result, name, missing):
    assert result["unresolved"] == [entry(name)]
    assert missing in result["unresolved_reasons"][entry(name)]


# --- <jdk> --------------------------------------------------------------------


@pytest.mark.parametrize(
    "condition, version, active",
    [
        ("17", "17.0.20", True),
        ("17", "21.0.1", False),
        ("1.8", "1.8.0_361", True),
        ("!1.8", "17.0.20", True),
        ("!17", "17.0.20", False),
        ("[17,)", "17.0.21.0.3", True),
        ("[17,)", "11.0.25", False),
        ("[11,17)", "17.0.2", False),
        ("[11,17)", "11.0.2", True),
        ("(,1.8]", "1.8.0_361", True),
        ("(,1.8]", "17.0.20", False),
    ],
)
def test_jdk_condition_is_a_prefix_a_negation_or_a_range(condition, version, active):
    result = evaluate(pom(profile("j", f"<jdk>{condition}</jdk>")), java_version=version)
    (assert_active if active else assert_inactive)(result)


def test_jdk_condition_without_the_build_jdk_stays_open_and_says_so():
    result = evaluate(pom(profile("j", "<jdk>[17,)</jdk>")), java_version=None)
    assert_unknown(result, "j", "the JDK the build runs on is not known")


# --- activeByDefault ------------------------------------------------------------


DEFAULT = "<activeByDefault>true</activeByDefault>"


def test_active_by_default_is_active_when_no_other_profile_of_the_pom_is():
    other = profile("other", "<jdk>1.8</jdk>", body="")
    assert_active(evaluate(pom(profile("d", DEFAULT), other)))


def test_active_by_default_is_not_active_when_another_profile_of_the_pom_is():
    other = profile("other", "<jdk>17</jdk>", body="")
    assert_inactive(evaluate(pom(profile("d", DEFAULT), other)))


def test_active_by_default_is_not_active_when_the_command_selects_another():
    other = profile("other", body="")
    result = evaluate(pom(profile("d", DEFAULT), other), enabled_profiles=frozenset({"other"}))
    assert_inactive(result)


def test_active_by_default_stays_open_while_another_profile_is_open():
    other = profile("other", "<jdk>[17,)</jdk>", body="")
    result = evaluate(pom(profile("d", DEFAULT), other), java_version=None)
    assert entry("d") in result["unresolved"]
    assert "'other'" in result["unresolved_reasons"][entry("d")]


# --- <property> -----------------------------------------------------------------


@pytest.mark.parametrize(
    "condition, properties, active",
    [
        ("<name>ci</name>", {"ci": "true"}, True),
        ("<name>ci</name>", {}, False),
        ("<name>!ci</name>", {}, True),
        ("<name>!ci</name>", {"ci": "true"}, False),
        ("<name>mode</name><value>fast</value>", {"mode": "fast"}, True),
        ("<name>mode</name><value>fast</value>", {"mode": "slow"}, False),
        ("<name>mode</name><value>!false</value>", {}, True),
        ("<name>mode</name><value>!false</value>", {"mode": "false"}, False),
        ("<name>java.version</name><value>17.0.20</value>", {}, True),
        ("<name>java.specification.version</name><value>17</value>", {}, True),
    ],
)
def test_property_condition_reads_the_command_and_the_known_system_properties(
    condition, properties, active
):
    result = evaluate(
        pom(profile("p", f"<property>{condition}</property>")), user_properties=properties
    )
    (assert_active if active else assert_inactive)(result)


def test_property_condition_without_the_command_stays_open_and_says_so():
    result = evaluate(pom(profile("p", "<property><name>ci</name></property>")), user_properties=None)
    assert_unknown(result, "p", "the build command's properties are not known")


@pytest.mark.parametrize(
    "name, missing",
    [
        ("os.arch", "the system property 'os.arch' is not known"),
        ("user.home", "the system property 'user.home' is not known"),
        ("env.CI", "the environment variable 'CI' is not known"),
    ],
)
def test_a_system_property_sag_does_not_hold_stays_open(name, missing):
    result = evaluate(pom(profile("p", f"<property><name>{name}</name></property>")))
    assert_unknown(result, "p", missing)


# --- <os> -----------------------------------------------------------------------

LINUX = MavenOsFacts(name="Linux", arch="amd64", version="6.8", families=frozenset({"unix"}))


@pytest.mark.parametrize(
    "condition, active",
    [
        ("<family>unix</family>", True),
        ("<family>windows</family>", False),
        ("<family>!windows</family><arch>amd64</arch>", True),
        ("<name>Linux</name><arch>aarch64</arch>", False),
    ],
)
def test_os_condition_is_evaluated_when_the_os_is_held(condition, active):
    result = evaluate(pom(profile("o", f"<os>{condition}</os>")), os=LINUX)
    (assert_active if active else assert_inactive)(result)


def test_os_condition_without_the_os_stays_open_and_says_so():
    result = evaluate(pom(profile("o", "<os><family>unix</family></os>")))
    assert_unknown(result, "o", "the operating system the build runs on is not known")


# --- <file> ---------------------------------------------------------------------


def oracle(present):
    return lambda path: path in present if path.startswith("/workspace/p/") else None


@pytest.mark.parametrize(
    "condition, present, active",
    [
        ("<exists>${basedir}/marker</exists>", {"/workspace/p/marker"}, True),
        ("<exists>${basedir}/marker</exists>", set(), False),
        ("<missing>marker</missing>", set(), True),
        ("<missing>${basedir}/marker</missing>", {"/workspace/p/marker"}, False),
    ],
)
def test_file_condition_is_evaluated_when_existence_can_be_read(condition, present, active):
    result = evaluate(pom(profile("f", f"<file>{condition}</file>")), file_exists=oracle(present))
    (assert_active if active else assert_inactive)(result)


def test_file_condition_sag_cannot_read_stays_open_and_names_the_file():
    result = evaluate(
        pom(profile("f", "<file><exists>${user.home}/.m2/toolchains.xml</exists></file>")),
        file_exists=oracle(set()),
    )
    assert_unknown(result, "f", "whether '${user.home}/.m2/toolchains.xml' exists is not known")


# --- explicit selection and AND --------------------------------------------------


def test_the_command_selects_and_deselects_a_profile_by_name():
    content = pom(profile("x", "<jdk>1.8</jdk>"))
    assert_active(evaluate(content, enabled_profiles=frozenset({"x"})))
    content = pom(profile("x", "<jdk>17</jdk>"))
    assert_inactive(evaluate(content, disabled_profiles=frozenset({"x"})))


def test_a_profile_without_activation_is_active_only_when_selected():
    assert_inactive(evaluate(pom(profile("x"))))
    assert_active(evaluate(pom(profile("x")), enabled_profiles=frozenset({"x"})))
    assert_unknown(
        evaluate(pom(profile("x")), command_known=False), "x", "the build command is not known"
    )


def test_every_condition_must_hold_and_one_that_fails_decides():
    both = "<jdk>[17,)</jdk><property><name>ci</name></property>"
    assert_active(evaluate(pom(profile("a", both)), user_properties={"ci": "1"}))
    assert_inactive(evaluate(pom(profile("a", both)), user_properties={}))
    # A failing condition decides even when another is not known.
    assert_inactive(evaluate(pom(profile("a", both)), java_version="11.0.2", user_properties=None))


def test_without_facts_the_survey_reading_is_unchanged():
    content = pom(profile("x"), profile("j", "<jdk>[17,)</jdk>"), profile("d", DEFAULT))
    result = maven_java_requirements([(content, LOCATION)])
    assert result["unresolved"] == [entry("x"), entry("j"), entry("d")]
    assert "unresolved_reasons" not in result


def test_the_reason_reaches_the_report_sentence():
    checks = sag_checks(
        conflicts=("build_requirements_unavailable",),
        test_judgment="success",
        test_reason=None,
        java_unresolved=(
            (entry("use-toolchains"), "whether '${user.home}/.m2/toolchains.xml' exists is not known"),
        ),
    )
    assert checks[0].reason == (
        "the 'use-toolchains' profile's activation could not be evaluated: "
        "whether '${user.home}/.m2/toolchains.xml' exists is not known"
    )


# --- through the run's own reader --------------------------------------------------


def _invocation(monkeypatch, content, *, args, version="17.0.20"):
    original = comparison_fixture.record_invocation

    def observed(*a, **kwargs):
        from sag.tools.build.build_tool import _effective_jdk_binding

        kwargs["effective_jdk"] = _effective_jdk_binding(
            {}, None, {"major": version.split(".")[0], "version": version, "executable": "/opt/jdk/bin/java"}
        )
        return original(*a, **kwargs)

    monkeypatch.setattr(comparison_fixture, "record_invocation", observed)
    monkeypatch.setattr(invocation_fixture, "POM", content)
    run, manifest = invocation_fixture.fixture_run(monkeypatch, args=args)
    return run, manifest


def test_the_run_reader_decides_a_profile_without_activation_from_the_command(monkeypatch):
    content = pom(profile("playground"))
    run, manifest = _invocation(monkeypatch, content, args=None)
    assert manifest["java_requirements"]["unresolved"] == [
        "/workspace/proj/pom.xml:profile_activation:playground"
    ]
    resolved = run.validator._java_requirements_for_invocation(manifest)
    assert resolved["unresolved"] == []
    assert resolved["compiler_release"] == "8"


def test_the_run_reader_reads_the_commands_properties(monkeypatch):
    content = pom(profile("strict", "<property><name>strict</name></property>"))
    run, manifest = _invocation(monkeypatch, content, args="-Dstrict")
    assert run.validator._java_requirements_for_invocation(manifest)["compiler_release"] == "21"
    run, manifest = _invocation(monkeypatch, content, args="-Dother=1")
    resolved = run.validator._java_requirements_for_invocation(manifest)
    assert resolved["unresolved"] == [] and resolved["compiler_release"] == "8"


def test_the_run_reader_names_what_was_missing(monkeypatch):
    content = pom(
        profile(
            "use-toolchains",
            "<file><exists>${user.home}/.m2/toolchains.xml</exists></file>",
            body="<build><plugins><plugin><artifactId>maven-toolchains-plugin</artifactId>"
            "</plugin></plugins></build>",
        )
    )
    run, manifest = _invocation(monkeypatch, content, args=None)
    resolved = run.validator._java_requirements_for_invocation(manifest)
    key = "/workspace/proj/pom.xml:profile_activation:use-toolchains"
    assert resolved["unresolved"] == [key]
    assert resolved["unresolved_reasons"][key] == (
        "whether '${user.home}/.m2/toolchains.xml' exists is not known"
    )


# --- the six recorded cases ---------------------------------------------------------

COMPILER = "<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration>{}</configuration></plugin></plugins></build>"
TOOLCHAINS = (
    "<build><plugins><plugin><artifactId>maven-toolchains-plugin</artifactId>"
    "<configuration><toolchains><jdk><version>${hc.build.toolchain.version}</version></jdk>"
    "</toolchains></configuration></plugin></plugins></build>"
)
ENFORCER_17 = (
    "<build><plugins><plugin><artifactId>maven-enforcer-plugin</artifactId><configuration>"
    "<rules><requireJavaVersion><version>[17,)</version></requireJavaVersion></rules>"
    "</configuration></plugin></plugins></build>"
)


def recorded_pom(base, profiles, *, head=""):
    return (
        "<project><properties>" + base + "</properties>" + head + "<profiles>"
        + "".join(profiles) + "</profiles></project>"
    )


RECORDED = {
    # mug-sag-1-00c1f548: `mvn -B clean test -U` on 24.0.2.
    "mug": (
        recorded_pom(
            "<maven.compiler.target>8</maven.compiler.target>",
            [
                "<profile><id>playground</id><build><pluginManagement><plugins><plugin>"
                "<artifactId>maven-compiler-plugin</artifactId><configuration><source>21</source>"
                "<target>21</target><release>21</release></configuration></plugin></plugins>"
                "</pluginManagement></build></profile>"
            ],
        ),
        "-B clean test -U",
        "24.0.2",
        [],
        {},
    ),
    # httpcomponents-core-sag-1-9e0679e5 and -client-sag-1-52159c45:
    # `mvn -B clean verify` on 17.0.21.0.3.
    "httpcomponents": (
        recorded_pom(
            "<maven.compiler.target>8</maven.compiler.target>",
            [
                "<profile><id>use-toolchains</id><activation><file>"
                "<exists>${user.home}/.m2/toolchains.xml</exists></file></activation>"
                + TOOLCHAINS
                + "</profile>"
            ],
            head=ENFORCER_17,
        ),
        "-B clean verify",
        "17.0.21.0.3",
        ["use-toolchains"],
        {"use-toolchains": "whether '${user.home}/.m2/toolchains.xml' exists is not known"},
    ),
    # iotdb-sag-1-9e8cdd2e-x1: `mvn clean verify` on 17.0.21.1. A JDK-only
    # activation, which the reader before this change also decided: the run
    # stopped earlier, at a check the records do not name (see the CHANGELOG),
    # which now says itself why.
    "iotdb": (
        recorded_pom(
            "<maven.compiler.target>17</maven.compiler.target>",
            [
                "<profile><id>.java-17-and-above</id><activation><jdk>[17,)</jdk></activation>"
                "<properties><maven.compiler.release>17</maven.compiler.release></properties>"
                "</profile>"
            ],
            head=ENFORCER_17,
        ),
        "clean verify",
        "17.0.21.1",
        [],
        {},
    ),
    # jimfs-sag-1-fc0133cf-x1: `mvn -B verify -U -Dmaven.javadoc.skip=true` on 21.0.13.0.3.
    "jimfs": (
        recorded_pom(
            "<java.version>8</java.version>",
            [
                "<profile><id>errorprone-enabled</id><activation><jdk>[21,)</jdk></activation>"
                + COMPILER.format(
                    "<compilerArgument>-Xplugin:ErrorProne -Xep:Java8ApiChecker:ERROR"
                    "</compilerArgument><compilerArgs><arg>-XDcompilePolicy=simple</arg></compilerArgs>"
                )
                + "</profile>"
            ],
        ),
        "-B verify -U -Dmaven.javadoc.skip=true",
        "21.0.13.0.3",
        ["errorprone-enabled"],
        {},
    ),
    # spring-grpc-sag-1-a939105f-x1: `./mvnw -B clean install` on 25.0.5.0.3.
    "spring-grpc": (
        recorded_pom(
            "<java.version>17</java.version>",
            [
                "<profile><id>java17</id><activation><jdk>[17,)</jdk></activation>"
                + COMPILER.format(
                    "<source>${java.version}</source><target>${java.version}</target>"
                    "<compilerArgument>-parameters</compilerArgument>"
                )
                + "</profile>",
                "<profile><id>jspecify</id><activation><jdk>[25,)</jdk><property>"
                "<name>jspecify.enabled</name><value>!false</value></property></activation>"
                + COMPILER.format(
                    "<release>${java.version}</release><compilerArgs>"
                    "<compilerArg>-Xplugin:ErrorProne</compilerArg></compilerArgs>"
                )
                + "</profile>",
            ],
        ),
        "-B clean install",
        "25.0.5.0.3",
        ["java17", "jspecify"],
        {},
    ),
}


@pytest.mark.parametrize("case", sorted(RECORDED))
def test_the_recorded_cases_get_the_answer_their_facts_give(case):
    content, command, version, open_profiles, reasons = RECORDED[case]
    from sag.tools.internal.maven_profile_activation import maven_command_properties

    result = maven_java_requirements(
        [(content, LOCATION)],
        activation=MavenActivationFacts(
            java_version=version,
            command_known=True,
            user_properties=maven_command_properties(command.split()),
        ),
    )
    names = [item.rsplit(":", 1)[1] for item in result["unresolved"]]
    assert names == open_profiles
    kinds = {item.rsplit(":", 2)[1] for item in result["unresolved"]}
    if case in {"jimfs", "spring-grpc"}:
        # Activation is decided (active); what stays open is the compiler arguments.
        assert kinds == {"profile_compiler_arguments"}
    for name, reason in reasons.items():
        assert result["unresolved_reasons"][f"{LOCATION}:profile_activation:{name}"] == reason
    if case == "iotdb":
        assert result["compiler_release"] == "17"


# --- after review: what the run's reader may and may not read as the whole command ---
#
# The run's reader decides a profile from the command only when the command is
# known in full. Each source below can select a profile or set a property that
# SAG does not read, so with it the profile stays open, with the reason. The
# live file check answers only "exists" or "not known" (never "missing"), and
# no live source gives the operating system: the `oracle()` and `MavenOsFacts`
# cases above test the evaluator, not answers a run can give.

PROJ = "/workspace/proj"
PLAYGROUND = f"{PROJ}/pom.xml:profile_activation:playground"


class MavenContainer:
    """The run's container as the reader's probes see it: which directories
    hold `.mvn`, which paths the pinned commit tracks, and what the rest of
    the double answers."""

    def __init__(self, fs, *, mvn_dirs=None, tracked=()):
        self.fs = fs
        self.mvn_dirs = mvn_dirs
        self.tracked = set(tracked)
        self.original = fs.execute_command
        fs.execute_command = self.execute_command

    def execute_command(self, command, **kwargs):
        import shlex

        if command.startswith("test -d ") and command.endswith("/.mvn") and self.mvn_dirs is not None:
            path = shlex.split(command)[2]
            hit = path.rsplit("/.mvn", 1)[0] in self.mvn_dirs
            return {"success": hit, "exit_code": 0 if hit else 1, "output": ""}
        if " cat-file -e " in command and " && test -e " in command:
            path = shlex.split(command)[-1]
            known = path in self.tracked
            return {"success": known, "exit_code": 0 if known else 1, "output": ""}
        return self.original(command, **kwargs)


def _latest(run, **changes):
    """The run's receipts, with the latest Maven one changed as given."""
    rows = [dict(row) for row in run.validator._current_scoped_receipts(PROJ) or ()]
    latest = max(
        (row for row in rows if row.get("tool") == "maven"), key=run.validator._receipt_sequence
    )
    latest.update(changes)
    run.validator._current_scoped_receipts = lambda root: rows
    return latest


def _read(run, manifest):
    return run.validator._java_requirements_for_invocation(manifest)


def _stays_open(result, key, reason):
    assert result["unresolved"] == [key], result
    assert result["unresolved_reasons"][key] == reason, result["unresolved_reasons"]


@pytest.mark.parametrize(
    "argv, cwd",
    [
        ("/opt/maven/bin/mvn -Pplayground test", f"{PROJ}/sub"),
        ("/opt/maven/bin/mvn -f sub/pom.xml -Pplayground test", PROJ),
    ],
)
def test_a_build_of_a_module_is_not_read_as_the_whole_command(monkeypatch, argv, cwd):
    # The selection reader ignores the -P of a build that is not of the root
    # pom.xml; reading its -D as the whole command would decide the profile it
    # selected as not active.
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, argv=argv, actual_cwd=cwd)
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the last Maven build "
        "did not build the root pom.xml from the project root",
    )


@pytest.mark.parametrize(
    "argv, named",
    [
        ("/opt/maven/bin/mvn -s ci/settings.xml test", "ci/settings.xml"),
        ("/opt/maven/bin/mvn --settings=.mvn/settings.xml test", ".mvn/settings.xml"),
        ("/opt/maven/bin/mvn -gs /etc/m2.xml test", "/etc/m2.xml"),
    ],
)
def test_a_command_that_names_a_settings_file_keeps_the_profile_open(monkeypatch, argv, named):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, argv=argv)
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the last Maven build "
        f"names the settings file '{named}', which SAG does not read",
    )


@pytest.mark.parametrize(
    "argv, first",
    [
        ("MAVEN_ARGS=-Pplayground /opt/maven/bin/mvn test", "MAVEN_ARGS=-Pplayground"),
        ("env MAVEN_ARGS=-Pplayground /opt/maven/bin/mvn test", "env"),
    ],
)
def test_words_before_maven_keep_the_profile_open(monkeypatch, argv, first):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, argv=argv)
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the last Maven build's "
        f"command starts with '{first}', which SAG does not read",
    )


@pytest.mark.parametrize(
    "name, value, reason",
    [
        (
            "MAVEN_ARGS",
            "-Pplayground",
            "the environment variable MAVEN_ARGS adds arguments to the build, which SAG does "
            "not read",
        ),
        (
            "JAVA_TOOL_OPTIONS",
            "-Dci=true",
            "the environment variable JAVA_TOOL_OPTIONS sets system properties, which SAG does "
            "not read",
        ),
    ],
)
def test_the_environment_of_the_build_keeps_the_profile_open(monkeypatch, name, value, reason):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.maven_env = {name: value}
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        f"it is active only when the build selects it by name, and {reason}",
    )


def test_jvm_options_that_set_no_property_do_not_keep_the_profile_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.maven_env = {"MAVEN_OPTS": "-Xmx2g -XX:+UseG1GC"}
    assert _read(run, manifest)["unresolved"] == []


def test_a_settings_file_with_profiles_keeps_the_profile_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.files["/root/.m2/settings.xml"] = (
        "<settings><activeProfiles><activeProfile>playground</activeProfile>"
        "</activeProfiles></settings>"
    )
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the settings file "
        "'/root/.m2/settings.xml' selects or defines profiles, which SAG does not read",
    )


def test_a_settings_file_without_profiles_does_not_keep_the_profile_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.files["/opt/maven/conf/settings.xml"] = (
        "<settings><profiles/><mirrors><mirror><id>m</id></mirror></mirrors></settings>"
    )
    result = _read(run, manifest)
    assert result["unresolved"] == [] and result["compiler_release"] == "8"


# --- .mvn/maven.config and .mvn/jvm.config ---------------------------------------------


def test_maven_config_selects_a_profile_and_sets_a_property(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = "-Pplayground\n"
    assert _read(run, manifest)["compiler_release"] == "21"

    content = pom(profile("strict", "<property><name>strict</name></property>"))
    run, manifest = _invocation(monkeypatch, content, args=None)
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = "-Dstrict\n"
    assert _read(run, manifest)["compiler_release"] == "21"


def test_the_command_line_wins_over_maven_config(monkeypatch):
    content = pom(
        profile("strict", "<property><name>mode</name><value>strict</value></property>")
    )
    run, manifest = _invocation(monkeypatch, content, args="-Dmode=lax")
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = "-Dmode=strict\n"
    result = _read(run, manifest)
    assert result["unresolved"] == [] and result["compiler_release"] == "8"


def test_a_maven_config_selection_the_command_contradicts_is_not_read(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args="-P-playground")
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = "-Pplayground\n"
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the build both selects "
        "and deselects one profile",
    )


@pytest.mark.parametrize(
    "condition, active",
    [("<name>!legacy</name>", True), ("<name>legacy</name>", False)],
)
def test_a_bare_property_in_jvm_config_is_the_empty_string(monkeypatch, condition, active):
    # The JVM sets `-Dlegacy` to "", which Maven's property activation reads
    # as not set; only Maven's own command line makes it "true".
    content = pom(profile("modern", f"<property>{condition}</property>"))
    run, manifest = _invocation(monkeypatch, content, args=None)
    run.fs.files[f"{PROJ}/.mvn/jvm.config"] = "-Xmx2g -Dlegacy\n"
    result = _read(run, manifest)
    assert result["unresolved"] == []
    assert result["compiler_release"] == ("21" if active else "8")


def test_jvm_config_sets_a_system_property(monkeypatch):
    content = pom(profile("strict", "<property><name>strict</name><value>yes</value></property>"))
    run, manifest = _invocation(monkeypatch, content, args=None)
    run.fs.files[f"{PROJ}/.mvn/jvm.config"] = "-Dstrict=yes\n"
    assert _read(run, manifest)["compiler_release"] == "21"


@pytest.mark.parametrize(
    "state, reason",
    [
        ("changed_paths", "'.mvn/maven.config' differs from the pinned commit"),
        ("untracked_paths", "'.mvn/maven.config' differs from the pinned commit"),
        ("removed_paths", "'.mvn/maven.config' was removed after the pinned commit"),
    ],
)
def test_a_config_file_that_is_not_the_pinned_commits_is_not_read(monkeypatch, state, reason):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    path = f"{PROJ}/.mvn/maven.config"
    if state != "removed_paths":
        run.fs.files[path] = "-P!playground\n"
    setattr(run.fs, state, {path})
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        f"it is active only when the build selects it by name, and {reason}",
    )


def test_a_config_file_that_cannot_be_read_keeps_the_profile_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = '-P"playground\n'
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and '.mvn/maven.config' "
        "could not be read",
    )


def test_a_mvn_directory_above_the_project_root_is_not_read(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    MavenContainer(run.fs, mvn_dirs={"/workspace"})
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and the .mvn directory Maven "
        "reads lies above the project root",
    )


def test_without_a_mvn_directory_only_the_command_is_read(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args="-Pplayground")
    MavenContainer(run.fs, mvn_dirs=set())
    assert _read(run, manifest)["compiler_release"] == "21"


# --- <file> through the run's reader ------------------------------------------------------


def _marker_pom(modules=""):
    return pom(profile("m", "<file><exists>${basedir}/marker</exists></file>")).replace(
        "<profiles>", modules + "<profiles>"
    )


def test_a_tracked_file_that_is_present_decides_exists(monkeypatch):
    run, manifest = _invocation(monkeypatch, _marker_pom(), args=None)
    MavenContainer(run.fs, tracked={f"{PROJ}/marker"})
    assert _read(run, manifest)["compiler_release"] == "21"


def test_a_file_the_commit_does_not_track_stays_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, _marker_pom(), args=None)
    MavenContainer(run.fs, tracked=set())
    _stays_open(
        _read(run, manifest),
        f"{PROJ}/pom.xml:profile_activation:m",
        "whether '${basedir}/marker' exists is not known",
    )


def test_a_file_condition_of_a_build_with_modules_stays_open(monkeypatch):
    # Maven tests an inherited profile's file condition in each module's own
    # directory, so the root's answer is not the build's.
    run, manifest = _invocation(
        monkeypatch, _marker_pom("<modules><module>core</module></modules>"), args=None
    )
    MavenContainer(run.fs, tracked={f"{PROJ}/marker"})
    _stays_open(
        _read(run, manifest),
        f"{PROJ}/pom.xml:profile_activation:m",
        "the build has modules, and Maven tests whether '${basedir}/marker' exists in each "
        "module's own directory",
    )


def test_a_project_basedir_path_stays_open():
    result = evaluate(
        pom(profile("f", "<file><missing>${project.basedir}/marker</missing></file>")),
        file_exists=oracle({"/workspace/p/marker"}),
    )
    assert_unknown(result, "f", "whether '${project.basedir}/marker' exists is not known")


# --- -P forms ---------------------------------------------------------------------------


def test_plus_before_a_profile_name_selects_it(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args="-P+playground")
    result = _read(run, manifest)
    assert result["unresolved"] == [] and result["compiler_release"] == "21"


def test_a_question_mark_selection_is_not_read(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args="-P?playground")
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "the profiles the last Maven build selected could not be read",
    )


# --- <jdk> range with a space, activeByDefault edges ---------------------------------------


@pytest.mark.parametrize("condition", ["[17, 21)", "[ 17,)"])
def test_a_jdk_range_with_a_space_is_not_one_sag_reads(condition):
    result = evaluate(pom(profile("j", f"<jdk>{condition}</jdk>")), java_version="17.0.21")
    assert_unknown(result, "j", f"its JDK condition '{condition}' is not one SAG reads")


def test_a_selection_of_a_profile_the_pom_does_not_have_leaves_its_default_active():
    other = profile("other", body="")
    result = evaluate(pom(profile("d", DEFAULT), other), enabled_profiles=frozenset({"elsewhere"}))
    assert_active(result)


def test_a_default_profile_stays_open_when_the_command_is_not_known_in_full():
    # The unread part of the command may select the default profile by name.
    other = profile("other", body="")
    result = evaluate(
        pom(profile("d", DEFAULT), other),
        enabled_profiles=frozenset({"other"}),
        command_known=False,
        user_properties=None,
    )
    assert_unknown(result, "d", "it is active by default unless another profile of its POM")


# --- when the reader stops before evaluating ----------------------------------------------


def test_a_stale_configuration_names_itself_as_the_reason(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    monkeypatch.setattr("sag.agent.physical_survey.config_fingerprint", lambda *a: "changed")
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "the project's build configuration has changed since the survey",
    )


def test_no_maven_build_names_itself_as_the_reason(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.validator._current_scoped_receipts = lambda root: []
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "no Maven build of this run under the project root was recorded",
    )


def test_the_reason_reaches_the_report_through_the_finalizers_reader(monkeypatch):
    from sag.agent.verdict_finalizer import _java_requirement_gaps

    content = pom(
        profile(
            "use-toolchains",
            "<file><exists>${user.home}/.m2/toolchains.xml</exists></file>",
            body="<build><plugins><plugin><artifactId>maven-toolchains-plugin</artifactId>"
            "</plugin></plugins></build>",
        )
    )
    run, _ = _invocation(monkeypatch, content, args=None)
    gaps = _java_requirement_gaps(run.fs, run.validator)
    checks = sag_checks(
        conflicts=("build_requirements_unavailable",),
        test_judgment="success",
        test_reason=None,
        java_unresolved=gaps,
    )
    assert checks[0].reason == (
        "the 'use-toolchains' profile's activation could not be evaluated: "
        "whether '${user.home}/.m2/toolchains.xml' exists is not known"
    )


# --- after the review check: the exits a rerun reads, and the remaining sources ---------


def test_receipts_that_cannot_be_read_are_not_reported_as_no_build(monkeypatch):
    # A run that recorded Maven builds but whose receipts (or their scope)
    # cannot be read must not be told it ran no Maven build.
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.validator._current_scoped_receipts = lambda root: None
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "the run's build receipts could not be read",
    )


def test_an_unfinished_build_names_itself_as_the_reason(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, termination_reason="timeout")
    _stays_open(_read(run, manifest), PLAYGROUND, "the last Maven build had not finished")


def test_a_build_of_another_configuration_names_itself_as_the_reason(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, config_fingerprint="cfg-other")
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "the last Maven build ran on a build configuration other than the surveyed one",
    )


def test_a_build_of_another_commit_names_itself_as_the_reason(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, target_sha="f" * 40)
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "the last Maven build ran on a commit other than the surveyed one",
    )


def test_a_reader_that_fails_gives_the_report_a_reason(monkeypatch):
    from sag.agent.verdict_finalizer import _java_requirement_gaps

    run, _ = _invocation(monkeypatch, pom(profile("playground")), args=None)

    def broken(root):
        raise OSError("receipts unavailable")

    run.validator._current_scoped_receipts = broken
    gaps = _java_requirement_gaps(run.fs, run.validator)
    assert gaps == ((PLAYGROUND, "the run's reader of the last Maven build failed: OSError"),)
    checks = sag_checks(
        conflicts=("build_requirements_unavailable",),
        test_judgment="success",
        test_reason=None,
        java_unresolved=gaps,
    )
    assert checks[0].reason == (
        "the 'playground' profile's activation could not be evaluated: "
        "the run's reader of the last Maven build failed: OSError"
    )


@pytest.mark.parametrize(
    "line",
    ["-s ci/settings.xml", "--settings=ci/settings.xml", "-gs /etc/m2.xml", "-sci/settings.xml"],
)
def test_maven_config_that_names_a_settings_file_keeps_the_profile_open(monkeypatch, line):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    run.fs.files[f"{PROJ}/.mvn/maven.config"] = line + "\n"
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and '.mvn/maven.config' "
        "names a settings file, which SAG does not read",
    )


def _overlay(monkeypatch, overlay):
    from sag.runtime import env_overlay

    def inspect(self):
        if isinstance(overlay, Exception):
            raise overlay
        return overlay

    monkeypatch.setattr(env_overlay.EnvOverlayStore, "inspect", inspect)


def _maven_candidate(env):
    return {"tools": {"maven": {"active": "c1", "candidates": {"c1": {"env": env}}}}}


@pytest.mark.parametrize(
    "env, reason",
    [
        (
            {"MAVEN_ARGS": "-Pplayground"},
            "the environment variable MAVEN_ARGS adds arguments to the build, which SAG does "
            "not read",
        ),
        (
            {"MAVEN_OPTS": "-Xmx1g -Dci=true"},
            "the environment variable MAVEN_OPTS sets system properties, which SAG does not read",
        ),
    ],
)
def test_the_environment_overlay_keeps_the_profile_open(monkeypatch, env, reason):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _overlay(monkeypatch, _maven_candidate(env))
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        f"it is active only when the build selects it by name, and {reason}",
    )


def test_an_overlay_that_sets_nothing_maven_reads_does_not_keep_the_profile_open(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _overlay(monkeypatch, _maven_candidate({"MAVEN_OPTS": "-Xmx1g"}))
    result = _read(run, manifest)
    assert result["unresolved"] == [] and result["compiler_release"] == "8"


@pytest.mark.parametrize(
    "overlay",
    [
        RuntimeError("overlay store unavailable"),
        {"tools": {}, "warnings": ["Env overlay unavailable at /x: bad bytes"]},
    ],
)
def test_an_overlay_that_cannot_be_loaded_is_not_read_as_empty(monkeypatch, overlay):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _overlay(monkeypatch, overlay)
    _stays_open(
        _read(run, manifest),
        PLAYGROUND,
        "it is active only when the build selects it by name, and what the build's settings "
        "files and environment add could not be read",
    )


def test_a_launcher_outside_the_project_root_is_not_read(monkeypatch):
    from sag.tools.internal.java_versions import resolve_maven_java_requirements

    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    result = resolve_maven_java_requirements(
        run.fs,
        manifest,
        runtime_version="17.0.20",
        disabled_profiles=frozenset(),
        enabled_profiles=frozenset(),
        command_properties={},
        launcher_dir="/elsewhere",
        executable="/opt/maven/bin/mvn",
    )
    _stays_open(
        result,
        PLAYGROUND,
        "it is active only when the build selects it by name, and the last Maven build was "
        "launched from outside the project root",
    )


@pytest.mark.parametrize(
    "words",
    [
        ["test", "-pl", "-slow-tests"],
        ["test", "--projects", "-site"],
        ["test", "-rf", "-sub"],
        ["test", "-f", "-s.xml"],
        ["test", "-D", "-skip"],
        ["test", "-P", "-sonar"],
    ],
)
def test_the_value_of_another_option_is_not_a_settings_file(words):
    from sag.tools.internal.maven_profile_activation import maven_settings_option

    assert maven_settings_option(words) == ""


@pytest.mark.parametrize(
    "words, named",
    [
        (["-pl", "core", "-s", "ci.xml"], "ci.xml"),
        (["-pl", "core", "-sci.xml"], "ci.xml"),
        (["-rf", ":core", "--settings=ci.xml"], "ci.xml"),
    ],
)
def test_a_settings_option_after_another_options_value_is_still_found(words, named):
    from sag.tools.internal.maven_profile_activation import maven_settings_option

    assert maven_settings_option(words) == named


def test_a_module_exclusion_is_not_reported_as_a_settings_file(monkeypatch):
    run, manifest = _invocation(monkeypatch, pom(profile("playground")), args=None)
    _latest(run, argv="/opt/maven/bin/mvn test -pl -slow-tests")
    result = _read(run, manifest)
    assert result["unresolved"] == [] and result["compiler_release"] == "8"
