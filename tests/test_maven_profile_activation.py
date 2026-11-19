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
        ("<exists>${project.basedir}/marker</exists>", set(), False),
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
    # iotdb-sag-1-9e8cdd2e-x1: `mvn clean verify` on 17.0.21.1.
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
