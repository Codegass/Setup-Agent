"""One reader for the versions a JVM states about itself.

A registered runtime states its version however the registrar spelled it:
"21", "21.0.9" and the legacy "1.8" are all the same JDK to a build. The
comparison is therefore between MAJORS, so a spelling difference is never a
conflict — and `1.8.0_361` is major 8, never major 1.

The provision path also reads the block its own verification command prints,
because "the JDK I installed" and "the JVM this container now runs" are two
different facts (live camel-quarkus d2r3: `openjdk version "11.0.31"` under
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-arm64).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Dict, Optional

# `openjdk version "11.0.31"`, `java version "1.8.0_361"` — the quoted string a
# JVM prints for itself.  `javac 11.0.31` is the compiler's own spelling.
_JAVA_RUNTIME_VERSION_RE = re.compile(r'version\s+"([^"]+)"')
_JAVAC_VERSION_RE = re.compile(r"(?:^|\n)\s*javac\s+([0-9][0-9._]*)")
_JAVA_MAJOR_RE = re.compile(r"^(?:1\.)?(\d+)")
# The major an installation PATH states about itself: `java-17-openjdk-amd64`,
# `jdk-21.0.1`, `java-1.8.0-openjdk-amd64`. Deliberately narrow — only the
# `java`/`jdk`/`openjdk` spellings, and only when a number follows them — so a
# path that states no major yields none rather than a guess.
_JAVA_PATH_MAJOR_RE = re.compile(r"(?:openjdk|jdk|java)[-_]?((?:1\.)?\d+)", re.IGNORECASE)
# The separator the provision path echoes between its two probes.
JAVA_VERIFICATION_SEPARATOR = "---"


def java_major(version: Any) -> Optional[str]:
    """The JDK major a version string names, or None if it names none."""
    if version is None:
        return None
    match = _JAVA_MAJOR_RE.match(str(version).strip())
    return match.group(1) if match else None


def java_major_from_path(path: Any) -> Optional[str]:
    """The JDK major an installation path names, or None when it names none.

    geode d2r4 seq 227 registered `/usr/lib/jvm/java-17-openjdk-amd64/bin/java`.
    The path says which JDK the run wanted; a refusal that answers it with a
    `<major>` placeholder makes the model re-supply a fact it already stated,
    and a re-supplied fact is a fact that can come back different.
    """
    match = _JAVA_PATH_MAJOR_RE.search(str(path or ""))
    return java_major(match.group(1)) if match else None


def java_distribution(output: str) -> Optional[str]:
    """Runtime family observed in Java's own banner; absent identity stays absent."""
    output = "\n".join(line for line in output.splitlines() if not line.strip().startswith("/"))
    if "graalvm" in output.lower():
        return "graalvm"
    if "openjdk" in output.lower():
        return "openjdk"
    if "Java(TM)" in output:
        return "oracle"
    return None


def names_bare_java_major(version: Any) -> bool:
    """Whether a version string names a MAJOR and nothing narrower.

    `21` and the legacy `1.8` name a major; `21.0.1` and `1.8.0_361` name one
    particular runtime within it. The distinction is what keeps "the same JDK
    spelled at two precisions" from turning into "any patch of that major
    satisfies a requirement that named one".
    """
    return _JAVA_MAJOR_RE.fullmatch(str(version or "").strip()) is not None


def parse_java_verification(output: str) -> Dict[str, Optional[str]]:
    """Read the runtime and compiler versions out of one verification block.

    The block is what `java -version` and `javac -version` printed under the
    JAVA_HOME a provision just configured, separated by an echoed `---`.
    Reading it is the only way the provision can know which JVM its own
    configuration actually activated.
    """
    text = str(output or "")
    runtime_text, _, compiler_text = text.partition(f"\n{JAVA_VERIFICATION_SEPARATOR}")
    runtime_match = _JAVA_RUNTIME_VERSION_RE.search(runtime_text)
    compiler_match = _JAVAC_VERSION_RE.search(compiler_text or text)
    return {
        "java_version": runtime_match.group(1) if runtime_match else None,
        "javac_version": compiler_match.group(1) if compiler_match else None,
    }


def _java_version_tuple(raw: Any) -> Optional[tuple[int, ...]]:
    """Numeric Enforcer versions only; unresolved/qualified versions stay unknown.

    JEP 322 puts no limit on the numeric parts: Ubuntu 24.04's openjdk-17-jdk
    states itself as `17.0.21.0.3`, and every part counts. The tuple is padded
    to four parts and drops zeros past the fourth, so `17.0.21` and
    `17.0.21.0.0` are one tuple and Python's tuple order is version order
    whatever the lengths.
    """
    value = str(raw or "").strip()
    if not re.fullmatch(r"\d+(?:[._-]\d+)*", value):
        return None
    parts = [int(part) for part in re.split(r"[._-]", value)]
    if len(parts) > 1 and parts[0] == 1:
        parts.pop(0)
    parts += [0] * (4 - len(parts))
    while len(parts) > 4 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


@dataclass(frozen=True)
class _JavaRange:
    lower: Optional[tuple[int, ...]] = None
    upper: Optional[tuple[int, ...]] = None
    lower_closed: bool = True
    upper_closed: bool = True

    def contains(self, version: tuple[int, ...]) -> bool:
        return not (
            (
                self.lower is not None
                and (version < self.lower or (version == self.lower and not self.lower_closed))
            )
            or (
                self.upper is not None
                and (version > self.upper or (version == self.upper and not self.upper_closed))
            )
        )

    def intersect(self, other: "_JavaRange") -> "_JavaRange":
        lower = max((v for v in (self.lower, other.lower) if v is not None), default=None)
        upper = min((v for v in (self.upper, other.upper) if v is not None), default=None)
        return _JavaRange(
            lower,
            upper,
            all(
                bound != lower or closed
                for bound, closed in (
                    (self.lower, self.lower_closed),
                    (other.lower, other.lower_closed),
                )
            ),
            all(
                bound != upper or closed
                for bound, closed in (
                    (self.upper, self.upper_closed),
                    (other.upper, other.upper_closed),
                )
            ),
        )

    @property
    def empty(self) -> bool:
        return bool(
            self.lower is not None
            and self.upper is not None
            and (
                self.lower > self.upper
                or (self.lower == self.upper and not (self.lower_closed and self.upper_closed))
            )
        )


def _java_range(raw: Any) -> Optional[_JavaRange]:
    value = str(raw or "").strip()
    bare = _java_version_tuple(value)
    if bare is not None:
        return _JavaRange(lower=bare)  # Enforcer bare versions are MINIMUMS.
    if value.startswith("[") and value.endswith("]") and "," not in value:
        exact = _java_version_tuple(value[1:-1])
        return _JavaRange(exact, exact) if exact is not None else None
    match = re.fullmatch(r"([\[(])\s*([^,\[\]()]*),\s*([^,\[\]()]*)\s*([\])])", value)
    if not match:
        return None  # Unions and property expressions need Maven's own resolution.
    start, lower_text, upper_text, end = match.groups()
    lower = _java_version_tuple(lower_text) if lower_text.strip() else None
    upper = _java_version_tuple(upper_text) if upper_text.strip() else None
    if (lower_text.strip() and lower is None) or (upper_text.strip() and upper is None):
        return None
    if lower is None and upper is None:
        return None
    return _JavaRange(lower, upper, start == "[", end == "]")


def java_constraint_matches(constraint: str, version: str) -> Optional[bool]:
    """Match one supported Enforcer constraint without reducing it to a major."""
    bound, actual = _java_range(constraint), _java_version_tuple(version)
    return bound.contains(actual) if bound is not None and actual is not None else None


def java_requirements_range(
    requirements: Dict[str, Any], *, observed_major: Optional[str] = None
) -> Optional[_JavaRange]:
    """Intersect the small set of proved JVM constraints, not a Maven model solver."""
    bound = _JavaRange()
    for entry in requirements.get("runtime", []):
        parsed = _java_range(entry.get("constraint"))
        if parsed is None:
            return None
        bound = bound.intersect(parsed)
    release = requirements.get("compiler_release")
    if release and not requirements.get("compiler_toolchain"):
        parsed = _java_range(release)
        if parsed is None:
            return None
        bound = bound.intersect(parsed)
    if observed_major:
        major = java_major(observed_major)
        if major is None:
            return None
        bound = bound.intersect(
            _JavaRange((int(major), 0, 0, 0), (int(major) + 1, 0, 0, 0), True, False)
        )
    return bound


def java_requirement_candidate(
    requirements: Dict[str, Any],
    *,
    active_version: Optional[str] = None,
    observed_major: Optional[str] = None,
) -> Optional[str]:
    bound = java_requirements_range(requirements, observed_major=observed_major)
    if bound is None or bound.empty:
        return None
    active = _java_version_tuple(active_version)
    if active is not None and bound.contains(active):
        return str(active[0])
    if requirements.get("unresolved"):
        return None
    # A major is only an install candidate; the exact activated version is
    # checked against the full range after provisioning. Never claim that
    # installing "11" proves [11] or a patch-specific bound.
    if bound.lower is not None:
        candidate = bound.lower[0]
    elif bound.upper is not None:
        candidate = bound.upper[0] - (not bound.upper_closed)
    else:
        return None
    if candidate < 1:
        return None
    major_floor = (candidate, 0, 0, 0)
    if bound.upper is not None and (
        major_floor > bound.upper or (major_floor == bound.upper and not bound.upper_closed)
    ):
        return None
    return str(candidate)


# Keys the survey adds to the build files' requirements: what the CI names.
_CI_REQUIREMENT_KEYS = ("ci_java_majors", "java_version_file_major")

# The long-term-support JDK majors, newest last.
LTS_JAVA_MAJORS = (8, 11, 17, 21, 25)

# The newest JDK whose javac still accepts a declared -source/-target/--release
# level. Read from javac's own `Source.MIN` in the OpenJDK sources (the policy
# of JEP 182: a release keeps a few older levels, then drops the oldest):
#   - JDK 8 still accepts 1.5 and older (no MIN; JDK1_2..JDK1_8 in
#     jdk8u langtools Source.java); JDK 9 has MIN = JDK1_6, so 5 and older are gone.
#   - JDK 11 has MIN = JDK6; JDK 12 has MIN = JDK7, so 6 is gone.
#   - JDK 19 has MIN = JDK7; JDK 20 has MIN = JDK8, so 7 is gone.
# A level of 8 or newer is accepted by every JDK today, so it caps nothing.
_JAVAC_NEWEST_JDK_FOR_LEVEL = ((5, 8), (6, 11), (7, 19))

JAVA_CHOICE_BASIS_TEXT = {
    "ci-workflow": "the newest LTS the project's CI builds and tests on",
    "version-file": "the version the repository's Java version file names",
    "newest-lts-in-range": "newest LTS in the declared range",
    "lowest-in-range": "no LTS lies inside the declared range, so the lowest version it allows",
    "upper-bound": "the highest version the declared range allows",
}


@dataclass(frozen=True)
class JavaChoice:
    """The JDK major to use, and why (`basis` is a short machine value)."""

    major: Optional[str]
    basis: Optional[str]

    @property
    def reason(self) -> Optional[str]:
        return JAVA_CHOICE_BASIS_TEXT.get(self.basis) if self.basis else None


def _version_text(version: tuple[int, ...]) -> str:
    parts = list(version)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return ".".join(str(part) for part in parts)


def describe_declared_java(requirements: Dict[str, Any]) -> str:
    """The declared Java range in plain words: `8 or newer`, `17 up to 26 (not 26)`."""
    bound = java_requirements_range(requirements)
    if bound is None:
        return "a Java range SAG cannot read"
    if bound.empty:
        return "Java bounds that contradict each other"
    lower, upper = bound.lower, bound.upper
    if lower is None and upper is None:
        return "no Java version"
    if lower is not None and upper is not None:
        if lower == upper:
            return f"exactly {_version_text(lower)}"
        low = _version_text(lower) + ("" if bound.lower_closed else " (not included)")
        high = _version_text(upper)
        return f"{low} up to {high}" + ("" if bound.upper_closed else f" (not {high})")
    if lower is not None:
        return (
            f"{_version_text(lower)} or newer"
            if bound.lower_closed
            else (f"newer than {_version_text(lower)}")
        )
    return (
        f"{_version_text(upper)} or older"
        if bound.upper_closed
        else (f"older than {_version_text(upper)}")
    )


def _range_admits_major(bound: _JavaRange, major: int) -> bool:
    """True when a current release of this major lies inside the range.

    An install takes the newest patch of a major, so an upper bound inside the
    major (`[17,21.0.3)`, or `[17,21]`, which admits 21.0.0 only) leaves that
    major out: a JDK 21.0.5 would fail the range it was chosen for.
    """
    if bound.lower is not None and major < bound.lower[0]:
        return False
    if bound.upper is not None and bound.upper[0] <= major:
        return False
    return True


def _majors(values: Any) -> list[int]:
    majors: list[int] = []
    for value in values or ():
        major = java_major(str(value))
        if major is not None and int(major) > 0 and int(major) not in majors:
            majors.append(int(major))
    return sorted(majors)


def _newest_lts_else_newest(majors: list[int]) -> Optional[int]:
    lts = [major for major in majors if major in LTS_JAVA_MAJORS]
    if lts:
        return max(lts)
    return max(majors) if majors else None


def _javac_cap(requirements: Dict[str, Any]) -> Optional[int]:
    if requirements.get("compiler_toolchain"):
        return None  # The compiler runs on its own JDK; the Maven JVM is not capped.
    level = java_major(str(requirements.get("compiler_release") or ""))
    if level is None:
        return None
    for highest_level, newest_jdk in _JAVAC_NEWEST_JDK_FOR_LEVEL:
        if int(level) <= highest_level:
            return newest_jdk
    return None


def choose_java_major(
    requirements: Dict[str, Any],
    *,
    ci_majors: Optional[Any] = None,
    version_file_major: Optional[Any] = None,
    observed_major: Optional[str] = None,
) -> JavaChoice:
    """The JDK to use for a build: the CI's newest LTS, not the lowest allowed.

    The choice never depends on the JDK that happens to be active: it is the
    one the build is held on (`java_hold`). In order: the
    newest LTS among the majors the project's CI builds and tests on that lie
    inside the range (the newest of them when none is an LTS; every CI major
    when the range is unknown or a declaration is unresolved); else the
    version file's major when the range allows it; else, with a fully known
    range that has a lower bound, the newest LTS inside it that the declared
    compiler level still compiles with (the lowest version in the range when
    no LTS lies inside it); else no choice. `ci_majors` and
    `version_file_major` default to what the survey stored in `requirements`.

    The repair path does not use this: a floor a build tool printed is met by
    the smallest step (`java_requirement_candidate`).
    """
    if ci_majors is None:
        ci_majors = requirements.get("ci_java_majors")
    if version_file_major is None:
        version_file_major = requirements.get("java_version_file_major")
    bound = java_requirements_range(requirements, observed_major=observed_major)
    if bound is not None and bound.empty:
        return JavaChoice(None, None)
    unresolved = bool(requirements.get("unresolved"))
    ci = _majors(ci_majors)
    if bound is not None and not unresolved:
        ci = [major for major in ci if _range_admits_major(bound, major)]
    chosen = _newest_lts_else_newest(ci)
    if chosen is not None:
        return JavaChoice(str(chosen), "ci-workflow")
    version_file = _majors([version_file_major] if version_file_major is not None else [])
    if version_file and (bound is None or _range_admits_major(bound, version_file[0])):
        return JavaChoice(str(version_file[0]), "version-file")
    if bound is None or unresolved:
        return JavaChoice(None, None)
    if bound.lower is None:
        today = java_requirement_candidate(requirements, observed_major=observed_major)
        return JavaChoice(today, "upper-bound" if today else None)
    cap = _javac_cap(requirements)
    lts = [
        major
        for major in LTS_JAVA_MAJORS
        if _range_admits_major(bound, major) and (cap is None or major <= cap)
    ]
    if lts:
        return JavaChoice(str(max(lts)), "newest-lts-in-range")
    today = java_requirement_candidate(requirements, observed_major=observed_major)
    return JavaChoice(today, "lowest-in-range" if today else None)


def _compiler_args_may_select_java(element: ET.Element) -> bool:
    """Diagnostic switches alone do not declare a Java version or toolchain.

    Keep unknown arguments, interpolation and empty overrides unresolved. This
    does not judge whether a given javac supports a warning flag; the actual
    runner reports compiler-option and plugin compatibility failures.
    """
    import shlex

    name = element.tag.rsplit(".", 1)[-1]
    if name == "compilerArgument":
        values = [element.text or ""] if not list(element) else []
    elif name == "compilerArgs":
        values = [child.text or "" for child in element if not list(child)]
        if len(values) != len(element) or (element.text or "").strip():
            return True
    else:  # Legacy compilerArguments map prepends '-' to each key.
        values = [f"-{child.tag} {child.text or ''}" for child in element if not list(child)]
        if len(values) != len(element) or (element.text or "").strip():
            return True
    try:
        args = [arg for value in values for arg in shlex.split(value)]
    except ValueError:
        return True
    return not args or any(
        "${" in arg
        or (
            arg not in {"-Xlint", "-nowarn", "-deprecation", "-verbose", "-Werror"}
            and not arg.startswith("-Xlint:")
        )
        for arg in args
    )


def _profile_declares_java_requirement(profile: ET.Element) -> bool:
    """Track conditional Java declarations, not merely a compiler plugin name.

    A profile that only changes testIncludes does not declare another Java
    version. Conversely Maven compiler properties can override a version even
    when the profile contains no plugin element. Plugin execution and plugin
    dependency compatibility remain the native runner's responsibility.
    """
    compiler_options = {
        "release",
        "source",
        "target",
        "testRelease",
        "testSource",
        "testTarget",
        "jdkToolchain",
        "executable",
        "fork",
        "compilerId",
        "compilerVersion",
    }
    argument_options = {"compilerArgs", "compilerArgument", "compilerArguments"}
    properties = {"java.version"} | {
        "maven.compiler." + key for key in compiler_options | argument_options
    }
    if any(element.tag in properties for element in profile.findall("./properties/*")):
        return True
    if any(True for _ in profile.iter("requireJavaVersion")):
        return True
    return any(
        plugin.findtext("artifactId") == "maven-toolchains-plugin"
        or (
            plugin.findtext("artifactId") == "maven-compiler-plugin"
            and any(
                element.tag in compiler_options
                or (element.tag in argument_options and _compiler_args_may_select_java(element))
                for element in plugin.iter()
            )
        )
        for plugin in profile.iter("plugin")
    )


def maven_java_requirements(
    poms: list[tuple[str, str]],
    *,
    disabled_profiles: frozenset[str] = frozenset(),
    enabled_profiles: frozenset[str] = frozenset(),
    runtime_version: str | None = None,
    activation: Any = None,
) -> Dict[str, Any]:
    """Preserve declared runtime bounds and compiler requirements with their source.

    Each profile's activation is evaluated as Maven evaluates it
    (`maven_profile_activation`), from what is known about the build:
    ``activation`` (a `MavenActivationFacts`) when the caller holds the build
    command, else only the explicit selections and the JDK given here. A
    profile whose activation cannot be evaluated, remote parents, toolchain
    selection and arbitrary interpolation remain explicit unresolved facts;
    with ``activation`` given, ``unresolved_reasons`` says for each open
    profile which fact was missing.
    """
    from .maven_profile_activation import (
        ACTIVE,
        INACTIVE,
        MavenActivationFacts,
        decide_pom_profiles,
    )

    facts = activation or MavenActivationFacts(
        java_version=runtime_version,
        enabled_profiles=frozenset(enabled_profiles),
        disabled_profiles=frozenset(disabled_profiles),
    )
    result: Dict[str, Any] = {
        "runtime": [],
        "compiler_release": None,
        "compiler_source": None,
        "compiler_toolchain": False,
        "unresolved": [],
    }
    reasons: Dict[str, str] = {}
    for content, location in poms:
        try:
            root = ET.fromstring(content)
        except ET.ParseError:
            result["unresolved"].append(f"{location}:xml_unreadable")
            continue
        for element in root.iter():
            element.tag = element.tag.rsplit("}", 1)[-1]
        profiles = root.find("./profiles")
        active_profiles = []
        open_reasons: Dict[int, str] = {}
        if profiles is not None:
            members = [profile for profile in list(profiles) if profile.tag == "profile"]
            decisions = decide_pom_profiles(
                members,
                facts,
                basedir=location.rsplit("/", 1)[0] if "/" in location else None,
                has_modules=_pom_builds_modules(root),
            )
            for profile in members:
                decision = decisions[id(profile)]
                if decision.state == INACTIVE:
                    profiles.remove(profile)
                elif decision.state == ACTIVE:
                    active_profiles.append(profile)
                else:
                    open_reasons[id(profile)] = decision.reason
        # Resolve only one local, unconditional literal property. This covers
        # <release>${javaVersion}</release> without implementing Maven's model
        # interpolation or guessing which profile/parent supplies a value.
        properties = {}
        ambiguous = set()
        for element in root.findall("./properties/*"):
            if element.tag in properties:
                ambiguous.add(element.tag)
            properties[element.tag] = (element.text or "").strip()
        for profile in root.findall("./profiles/profile"):
            for element in profile.findall("./properties/*"):
                if profile in active_profiles:
                    properties[element.tag] = (element.text or "").strip()
                else:
                    ambiguous.add(element.tag)

        def local_literal(value):
            match = re.fullmatch(r"\$\{([^{}]+)\}", value)
            if match and match[1] not in ambiguous:
                literal = properties.get(match[1], "")
                if literal and "${" not in literal:
                    return literal
            return value

        for rule in root.iter("requireJavaVersion"):
            raw = (rule.findtext("version") or "").strip()
            if raw:
                result["runtime"].append(
                    {"constraint": local_literal(raw), "source": f"{location}:requireJavaVersion"}
                )
        for profile in root.findall("./profiles/profile"):
            if profile not in active_profiles and _profile_declares_java_requirement(profile):
                entry = f"{location}:profile_activation:{profile.findtext('id') or 'unknown'}"
                result["unresolved"].append(entry)
                if open_reasons.get(id(profile)):
                    reasons[entry] = open_reasons[id(profile)]
            elif profile in active_profiles and any(
                element.tag in {"compilerArgs", "compilerArgument", "compilerArguments"}
                and _compiler_args_may_select_java(element)
                for plugin in profile.iter("plugin")
                if plugin.findtext("artifactId") == "maven-compiler-plugin"
                for element in plugin.iter()
            ):
                result["unresolved"].append(
                    f"{location}:profile_compiler_arguments:{profile.findtext('id') or 'unknown'}"
                )
        compiler_plugins = [
            plugin
            for plugin in root.iter("plugin")
            if plugin.findtext("artifactId") == "maven-compiler-plugin"
        ]
        if result["compiler_release"] is None:
            compiler_unresolved = []
            for tag in (
                "maven.compiler.release",
                "maven.compiler.target",
                "maven.compiler.source",
                "java.version",
                "release",
                "target",
                "source",
            ):
                if "." in tag:
                    values = [local_literal(properties[tag])] if tag in properties else []
                else:
                    active_elements = [
                        element
                        for profile in active_profiles
                        for plugin in profile.iter("plugin")
                        if plugin.findtext("artifactId") == "maven-compiler-plugin"
                        for element in plugin.iter(tag)
                    ]
                    elements = active_elements or [
                        element for plugin in compiler_plugins for element in plugin.iter(tag)
                    ]
                    values = [local_literal((element.text or "").strip()) for element in elements]
                if len(set(values)) > 1:
                    result["unresolved"].append(f"{location}:{tag}:multiple_values")
                value = next((value for value in values if names_bare_java_major(value)), None)
                if value:
                    result["compiler_release"] = java_major(value)
                    result["compiler_source"] = f"{location}:{tag}"
                    break
                if values:
                    compiler_unresolved.append(f"{location}:{tag}:{values[0]}")
            if result["compiler_release"] is None:
                result["unresolved"].extend(compiler_unresolved)
        if any(
            plugin.find(".//jdkToolchain") is not None
            or (
                plugin.find(".//executable") is not None
                and any(
                    (element.text or "").strip().lower() == "true"
                    for element in plugin.iter("fork")
                )
            )
            for plugin in compiler_plugins
        ) or any(
            plugin.findtext("artifactId") == "maven-toolchains-plugin"
            for plugin in root.iter("plugin")
        ):
            result["compiler_toolchain"] = True
    if activation is not None:
        result["unresolved_reasons"] = reasons
    return result


def _pom_builds_modules(root: ET.Element) -> bool:
    """Whether a POM's build may have modules, which inherit its profiles."""
    if (root.findtext("packaging") or "jar").strip() == "pom":
        return True
    return any(element.tag == "module" for element in root.iter())


def requirements_kept_open(requirements: Any, reason: str) -> Any:
    """The survey's own reading, with ``reason`` given for each profile it left
    open: the run's reader stopped before it could evaluate any of them."""
    if not isinstance(requirements, dict) or not requirements.get("unresolved"):
        return requirements
    entries = [
        str(item) for item in requirements["unresolved"] if ":profile_activation:" in str(item)
    ]
    if entries:
        from loguru import logger

        logger.info(
            f"The Java requirement's open profiles were not evaluated from the last Maven "
            f"build: {reason}"
        )
    kept = dict(requirements)
    kept["unresolved_reasons"] = {entry: reason for entry in entries}
    return kept


_MAVEN_CONFIG_NAMES = ("maven.config", "jvm.config")
_MAVEN_CONFIG_MARKER = "__SAG_MAVEN_CONFIG_STATE__"
_MAVEN_CONTEXT_MARKER = "__SAG_MAVEN_CONTEXT__"
_MAVEN_CONTEXT_END = "__SAG_MAVEN_CONTEXT_END__"
# Variables the Maven launcher or the JVM reads, which can add -P, -D or a
# settings file to every build without the command naming them.
_MAVEN_ENVIRONMENT = ("MAVEN_ARGS", "MAVEN_OPTS", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS")


def _inside(path: str, root: str) -> bool:
    import posixpath

    path, root = posixpath.normpath(path), posixpath.normpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _maven_launcher_directory(orchestrator, start: str) -> tuple[bool, Optional[str]]:
    """(whether it could be read, the directory whose `.mvn` Maven reads or None).

    Maven looks for `.mvn` from the build's launcher directory upward and
    uses the first directory that has one.
    """
    import posixpath
    import shlex

    current = posixpath.normpath(start)
    while True:
        try:
            result = orchestrator.execute_command(
                f"test -d {shlex.quote(posixpath.join(current, '.mvn'))}"
            )
        except Exception:
            return False, None
        if not isinstance(result, dict):
            return False, None
        if result.get("success"):
            return True, current
        if result.get("exit_code") != 1:
            return False, None
        parent = posixpath.dirname(current)
        if parent == current:
            return True, None
        current = parent


def _maven_config_states(orchestrator, root: str, launcher: str, target_sha: str):
    """For each `.mvn` config file: (present now, tracked at the pinned commit,
    the same bytes as there), or None when that could not be read."""
    import posixpath
    import shlex

    lines = []
    for name in _MAVEN_CONFIG_NAMES:
        relative = posixpath.relpath(posixpath.join(launcher, ".mvn", name), root)
        quoted = shlex.quote(relative)
        object_name = shlex.quote(f"{target_sha}:./{relative}")
        lines.append(
            f"if git cat-file -e {object_name} 2>/dev/null; then t=tracked; else t=untracked; fi; "
            f"if test -e {quoted}; then p=present; else p=absent; fi; "
            f"if [ $t = tracked ] && [ $p = present ] && "
            f"git diff --quiet {shlex.quote(target_sha)} -- {quoted} 2>/dev/null; "
            f"then s=same; else s=differs; fi; "
            f"printf '{_MAVEN_CONFIG_MARKER} %s %s %s %s\\n' {shlex.quote(name)} $t $p $s"
        )
    command = f"cd {shlex.quote(root)} && {{ " + "; ".join(lines) + "; }"
    try:
        result = orchestrator.execute_command(command)
    except Exception:
        return None
    if not isinstance(result, dict) or not result.get("success"):
        return None
    states = {}
    for line in str(result.get("output") or "").splitlines():
        words = line.split()
        if len(words) == 5 and words[0] == _MAVEN_CONFIG_MARKER and words[1] in _MAVEN_CONFIG_NAMES:
            states[words[1]] = (
                words[3] == "present",
                words[2] == "tracked",
                words[4] == "same",
            )
    return states if set(states) == set(_MAVEN_CONFIG_NAMES) else None


def _maven_context_gap(orchestrator, executable: Optional[str]) -> str:
    """Why settings files or environment variables may add to the build's
    profile selection or properties, in plain words, or "" when none does.

    Read: the user settings files of the container's homes, the global
    settings of the Maven the build ran (and of `MAVEN_HOME`, `M2_HOME` and
    the wrapper's downloads), and the variables in `_MAVEN_ENVIRONMENT` from
    the container and from the run's environment overlay. A settings file
    matters only when it selects or defines profiles.
    """
    import base64
    import posixpath
    import shlex

    from sag.runtime.container_io import read_container_text

    globals_ = []
    if executable and executable.startswith("/") and posixpath.basename(executable) == "mvn":
        globals_.append(
            posixpath.join(posixpath.dirname(posixpath.dirname(executable)), "conf", "settings.xml")
        )
    candidates = " ".join(
        [
            '"$HOME/.m2/settings.xml"',
            "/root/.m2/settings.xml",
            "/home/*/.m2/settings.xml",
            '"${MAVEN_HOME:-/nonexistent}/conf/settings.xml"',
            '"${M2_HOME:-/nonexistent}/conf/settings.xml"',
            *(shlex.quote(path) for path in globals_),
        ]
    )
    command = (
        f"printf '{_MAVEN_CONTEXT_MARKER}\\n'; "
        f"for f in {candidates}; do [ -f \"$f\" ] && printf 'settings %s\\n' \"$f\"; done; "
        "for h in \"$HOME\" /root /home/*; do [ -d \"$h/.m2/wrapper/dists\" ] && "
        "find \"$h/.m2/wrapper/dists\" -maxdepth 6 -path '*/conf/settings.xml' -type f "
        "-exec printf 'settings %s\\n' {} \\; ; done 2>/dev/null; "
        f"for v in {' '.join(_MAVEN_ENVIRONMENT)}; do eval \"x=\\${{$v-}}\"; "
        "[ -n \"$x\" ] && printf 'env %s %s\\n' \"$v\" \"$(printf %s \"$x\" | base64 | tr -d '\\n')\"; done; "
        f"printf '{_MAVEN_CONTEXT_END}\\n'"
    )
    unread = "what the build's settings files and environment add could not be read"
    try:
        result = orchestrator.execute_command(command)
    except Exception:
        return unread
    output = str((result or {}).get("output") or "") if isinstance(result, dict) else ""
    lines = output.splitlines()
    if (
        not isinstance(result, dict)
        or not result.get("success")
        or _MAVEN_CONTEXT_MARKER not in lines
        or _MAVEN_CONTEXT_END not in lines
    ):
        return unread
    environment: Dict[str, str] = {}
    settings: list = []
    for line in lines:
        kind, _, rest = line.partition(" ")
        if kind == "settings" and rest:
            settings.append(rest)
        elif kind == "env" and rest:
            name, _, encoded = rest.partition(" ")
            try:
                environment[name] = base64.b64decode(encoded).decode("utf-8")
            except Exception:
                return unread
    try:
        from sag.runtime.env_overlay import EnvOverlayStore

        overlay = EnvOverlayStore(orchestrator).inspect()
    except Exception:
        return unread
    # `inspect` answers an overlay it could not load with an empty one and
    # warnings; that is not an overlay that sets nothing.
    if not isinstance(overlay, dict) or overlay.get("warnings"):
        return unread
    for tool in (overlay.get("tools") or {}).values():
        active = (tool or {}).get("active")
        candidate = ((tool or {}).get("candidates") or {}).get(active) or {}
        for name, value in (candidate.get("env") or {}).items():
            if name in _MAVEN_ENVIRONMENT and str(value).strip():
                environment.setdefault(name, str(value))
    for name in _MAVEN_ENVIRONMENT:
        value = environment.get(name, "").strip()
        if not value:
            continue
        if name == "MAVEN_ARGS":
            return "the environment variable MAVEN_ARGS adds arguments to the build, which SAG does not read"
        try:
            words = shlex.split(value)
        except ValueError:
            words = value.split()
        if any(word.startswith(("-D", "@")) for word in words):
            return f"the environment variable {name} sets system properties, which SAG does not read"
    for path in dict.fromkeys(settings):
        try:
            text = read_container_text(orchestrator, path, exact_bytes=True)
            parsed = ET.fromstring(text) if text else None
        except Exception:
            return f"the settings file '{path}' could not be read"
        if parsed is None:
            continue
        for element in parsed.iter():
            element.tag = element.tag.rsplit("}", 1)[-1]
        if parsed.findall("./activeProfiles/activeProfile") or parsed.findall(
            "./profiles/profile"
        ):
            return f"the settings file '{path}' selects or defines profiles, which SAG does not read"
    return ""


def _maven_activation_facts(
    orchestrator,
    root: str,
    target_sha: str,
    *,
    runtime_version,
    disabled_profiles,
    enabled_profiles,
    command_properties,
    launcher_dir: Optional[str] = None,
    executable: Optional[str] = None,
):
    """(What the build knew when Maven decided the root POM's profiles, "")
    or (None, why that is not known in full).

    The command's own ``-P`` and ``-D``, what `.mvn/maven.config` adds to
    them, the system properties `.mvn/jvm.config` sets, and the JDK the
    build's dispatch probe named. The two config files count only when they
    hold the pinned commit's bytes (a file changed or removed since may not
    be the one the build read), and only when nothing SAG does not read can
    add to the selection: a settings file with profiles, or an environment
    variable (`_maven_context_gap`).
    """
    import posixpath
    import shlex

    from sag.runtime.container_io import read_container_text

    from .maven_profile_activation import (
        MavenActivationFacts,
        maven_command_properties,
        maven_config_arguments,
        maven_config_profiles,
        maven_settings_option,
    )

    normalized_root = posixpath.normpath(root)
    start = posixpath.normpath(launcher_dir or root)
    if not _inside(start, normalized_root):
        return None, "the last Maven build was launched from outside the project root"
    readable, launcher = _maven_launcher_directory(orchestrator, start)
    if not readable:
        return None, "whether the build has a .mvn directory could not be read"
    if launcher is not None and not _inside(launcher, normalized_root):
        return None, "the .mvn directory Maven reads lies above the project root"
    user = dict(command_properties)
    system: Dict[str, str] = {}
    enabled, disabled = set(enabled_profiles), set(disabled_profiles)
    if launcher is not None:
        states = _maven_config_states(orchestrator, normalized_root, launcher, target_sha)
        if states is None:
            return None, "whether the .mvn config files are the pinned commit's could not be read"
        for name in _MAVEN_CONFIG_NAMES:
            present, tracked, same = states[name]
            label = f"'.mvn/{name}'"
            if not present:
                if tracked:
                    return None, f"{label} was removed after the pinned commit"
                continue
            if not (tracked and same):
                return None, f"{label} differs from the pinned commit"
            try:
                text = read_container_text(
                    orchestrator, posixpath.join(launcher, ".mvn", name), exact_bytes=True
                )
            except Exception:
                return None, f"{label} could not be read"
            if not text:
                continue
            arguments = maven_config_arguments(text)
            if arguments is None:
                return None, f"{label} could not be read"
            defined = maven_command_properties(
                arguments, bare_value="" if name == "jvm.config" else "true"
            )
            if defined is None:
                return None, f"the properties {label} sets could not be read"
            if name == "jvm.config":
                system.update(defined)
                continue
            if maven_settings_option(arguments):
                return None, f"{label} names a settings file, which SAG does not read"
            selection = maven_config_profiles(arguments)
            if selection is None:
                return None, f"the profiles {label} selects could not be read"
            # The command line comes after the config file, so its -D wins.
            user = {**defined, **user}
            enabled |= selection[0]
            disabled |= selection[1]
    contested = enabled & disabled
    if contested:
        # Which of the two Maven applies differs between its lines, so those
        # profiles are decided by neither selection.
        return (
            MavenActivationFacts(
                java_version=runtime_version,
                enabled_profiles=frozenset(enabled - contested),
                disabled_profiles=frozenset(disabled - contested),
                command_gap="the build both selects and deselects one profile",
            ),
            "",
        )
    gap = _maven_context_gap(orchestrator, executable)
    if gap:
        return None, gap

    def file_exists(path: str) -> Optional[bool]:
        # Only a file the pinned commit tracks and the checkout still has is
        # known to have existed when the build started; anything else (a
        # build output, a file outside the checkout) is not known. So this
        # answers True or None, never False.
        if not path.startswith(normalized_root.rstrip("/") + "/") or not target_sha:
            return None
        relative = posixpath.relpath(path, normalized_root)
        try:
            result = orchestrator.execute_command(
                f"git -C {shlex.quote(normalized_root)} cat-file -e "
                f"{shlex.quote(target_sha + ':./' + relative)} && test -e {shlex.quote(path)}"
            )
        except Exception:
            return None
        return True if isinstance(result, dict) and result.get("exit_code") == 0 else None

    return (
        MavenActivationFacts(
            java_version=runtime_version,
            enabled_profiles=frozenset(enabled),
            disabled_profiles=frozenset(disabled),
            command_known=True,
            user_properties=user,
            system_properties=system,
            file_exists=file_exists,
        ),
        "",
    )


def resolve_maven_java_requirements(
    orchestrator,
    manifest,
    *,
    runtime_version=None,
    disabled_profiles=frozenset(),
    enabled_profiles=frozenset(),
    command_properties=None,
    command_gap="",
    launcher_dir=None,
    executable=None,
):
    """Re-evaluate the pinned root POM only if it reproduces the entire survey.

    Used by the invocation reader; a different POM or additional
    inherited requirements cannot be erased by a convenient local parse.
    ``command_properties`` are the build command's ``-D`` properties: given,
    the command is known in full and each profile's activation is evaluated
    from it (`_maven_activation_facts`, from the build's ``launcher_dir`` and
    the Maven ``executable`` it ran); None keeps the older reading, which
    knows only the explicit selections and the JDK, and ``command_gap`` says
    why. Every open profile carries its reason in ``unresolved_reasons``,
    also when the reading stops before evaluating any.
    """
    import posixpath
    from sag.agent import physical_survey
    from sag.runtime.container_io import read_container_text

    requirements = manifest.get("java_requirements")
    if not isinstance(requirements, dict) or not requirements.get("unresolved"):
        return requirements
    survey = manifest.get("survey") or {}
    root = survey.get("project_path")
    # "Unchanged since the survey" for what this reading depends on: the POMs
    # and the `.mvn/` files (survey v19). A record without that digest is
    # compared on the whole-project fingerprint, as before.
    if survey.get("maven_inputs_fingerprint"):
        fingerprint = survey.get("maven_inputs_fingerprint")
        probe = physical_survey.maven_inputs_fingerprint
    else:
        fingerprint = survey.get("config_fingerprint")
        probe = physical_survey.config_fingerprint
    if not root or not fingerprint or not survey.get("target_sha"):
        return requirements_kept_open(
            requirements, "the survey recorded no configuration fingerprint or pinned commit"
        )
    changed = "the project's build configuration has changed since the survey"
    if probe(orchestrator, root) != fingerprint:
        return requirements_kept_open(requirements, changed)
    path = posixpath.join(root, "pom.xml")
    try:
        content = read_container_text(orchestrator, path, exact_bytes=True)
    except Exception:
        content = None
    if content is None or len(content.encode("utf-8")) > 1024 * 1024:
        return requirements_kept_open(requirements, "the root pom.xml could not be read in full")
    poms = [(content, path)]
    # The CI facts ride along in the persisted dict; the POM reproduces the rest.
    ci_facts = {key: requirements[key] for key in _CI_REQUIREMENT_KEYS if key in requirements}
    declared = {key: value for key, value in requirements.items() if key not in ci_facts}
    if maven_java_requirements(poms) != declared:
        return requirements_kept_open(
            requirements, "the root pom.xml no longer gives the survey's reading"
        )
    if probe(orchestrator, root) != fingerprint:
        return requirements_kept_open(requirements, changed)
    from .maven_profile_activation import MavenActivationFacts

    activation, gap = (
        _maven_activation_facts(
            orchestrator,
            root,
            str(survey.get("target_sha") or ""),
            runtime_version=runtime_version,
            disabled_profiles=disabled_profiles,
            enabled_profiles=enabled_profiles,
            command_properties=command_properties,
            launcher_dir=launcher_dir,
            executable=executable,
        )
        if command_properties is not None
        else (None, command_gap or "the last Maven build's command could not be read in full")
    )
    if activation is None:
        # The older reading: only the explicit selections and the JDK, with
        # the reason the command is not known in full.
        activation = MavenActivationFacts(
            java_version=runtime_version,
            enabled_profiles=frozenset(enabled_profiles),
            disabled_profiles=frozenset(disabled_profiles),
            command_gap=gap,
        )
    resolved = maven_java_requirements(
        poms,
        runtime_version=runtime_version,
        disabled_profiles=disabled_profiles,
        enabled_profiles=enabled_profiles,
        activation=activation,
    )
    resolved.update(ci_facts)
    return resolved
