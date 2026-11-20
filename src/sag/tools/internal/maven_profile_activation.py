"""Which of a POM's profiles Maven activates, decided from facts SAG holds.

Maven 3 decides a POM's profiles at the start of a build, before any plugin
runs, from four inputs: the profiles the command line selects or deselects by
name (``-P a,!b``), each profile's ``<activation>`` conditions, the
``activeByDefault`` rule, and the properties and files those conditions name.
This module reads the same inputs the same way (Maven 3.9's
``DefaultProfileSelector`` and its activators) and answers, for each profile,
active, not active, or not known; a profile that is not known carries the one
fact that was missing.

The rules it follows, all Maven's own:

* a profile deselected by name is not active; one selected by name is active;
* otherwise the profile is active when it has at least one activation
  condition and every one holds (``jdk``, ``os``, ``property``, ``file``);
* a profile marked ``activeByDefault`` whose conditions do not make it active
  is active when no other profile of the same POM is active;
* ``<jdk>`` is a prefix of ``java.version``, a negated prefix (``!1.8``), or a
  two-bound range (``[17,)``) compared on the first three numbers;
* ``<property>`` reads the command line's ``-D`` properties first and the
  system properties second; a value names what the property must equal, a
  ``!`` before it negates that, and with no value the property must be set
  (or, with ``!`` before the name, not set);
* ``<file>`` tests ``exists`` (or else ``missing``) after ``${basedir}`` is
  replaced by the POM's directory.

What SAG does not hold stays not known: the JDK when no build named it, a
property no source SAG reads sets or could set, the operating system, a file
whose existence SAG cannot read, a ``<file>`` condition of a POM whose build
has modules (Maven tests a relative path in each module's own directory, and
whether a path outside it existed for the build's user is not read), a path written
with ``${project.basedir}`` (Maven lines before 3.9 do not replace it), and a
build whose command SAG cannot read in full. The caller says when the command
is not known in full, and why (``MavenActivationFacts.command_gap``): a
settings file, an environment variable or a config file that can add profiles
or properties SAG does not read.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Tuple

ACTIVE = "active"
INACTIVE = "inactive"
UNKNOWN = "unknown"

# System properties a JVM or Maven always sets whose value SAG does not know.
# A condition on one of these is not known; a name outside this set that no
# source SAG reads sets is a property Maven does not have.
_UNKNOWN_SYSTEM_PROPERTY_PREFIXES = ("java.", "jdk.", "sun.", "user.", "file.", "os.")
_UNKNOWN_SYSTEM_PROPERTIES = frozenset(
    {
        "line.separator",
        "path.separator",
        "native.encoding",
        "stdout.encoding",
        "stderr.encoding",
        "maven.home",
        "maven.version",
        "maven.build.version",
        "maven.conf",
        "maven.multiModuleProjectDirectory",
        "library.jansi.path",
        "classworlds.conf",
    }
)
_RANGE_UPPER_DEFAULT = "99999999"


@dataclass(frozen=True)
class MavenOsFacts:
    """The operating system Maven's JVM reports, as Maven's ``<os>`` reads it."""

    name: str
    arch: str
    version: str
    families: frozenset[str]


@dataclass(frozen=True)
class MavenActivationFacts:
    """What SAG knows about one build when Maven decides its profiles.

    ``command_known`` says the build command's whole name selection is
    ``enabled_profiles`` and ``disabled_profiles``: then a profile the command
    does not name is not selected by name. ``user_properties`` None means the
    command's ``-D`` properties are not known. ``system_properties`` are the
    ones a project file SAG read sets (``.mvn/jvm.config``); ``java.version``
    and the specification versions come from ``java_version``.
    ``file_exists`` answers True, False or None (not known) for an absolute
    path; the run's own reader answers only True or None. ``command_gap``
    says, in plain words, why the command is not known in full when it is
    not.
    """

    java_version: Optional[str] = None
    enabled_profiles: frozenset[str] = frozenset()
    disabled_profiles: frozenset[str] = frozenset()
    command_known: bool = False
    user_properties: Optional[Mapping[str, str]] = None
    system_properties: Mapping[str, str] = field(default_factory=dict)
    os: Optional[MavenOsFacts] = None
    file_exists: Optional[Callable[[str], Optional[bool]]] = None
    command_gap: str = ""

    def command_unknown(self) -> str:
        return self.command_gap or "the build command is not known"


@dataclass(frozen=True)
class ProfileDecision:
    state: str
    reason: str = ""


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _text(element: Optional[ET.Element]) -> str:
    return (element.text or "").strip() if element is not None else ""


# --- jdk ----------------------------------------------------------------------


def _version_triple(value: str) -> Optional[Tuple[int, int, int]]:
    """The first three numbers of a version, as Maven's JDK activator reads them."""
    tokens = [token for token in re.split(r"[._-]", re.sub(r"[^\d._-]", "", value))]
    while tokens and tokens[-1] == "":
        tokens.pop()
    tokens += ["0"] * (3 - len(tokens))
    try:
        return tuple(int(token) for token in tokens[:3])  # type: ignore[return-value]
    except ValueError:
        return None


def _relation(value: str, bound: str, closed: bool, *, left: bool) -> Optional[int]:
    if not bound:
        return 1 if left else -1
    actual = _version_triple(value)
    stated = _version_triple(bound) if re.fullmatch(r"\d+(?:\.\d+)*", bound) else None
    if actual is None or stated is None:
        return None
    if actual != stated:
        return -1 if actual < stated else 1
    if not closed:
        return -1 if left else 1
    return 0


def _jdk_range_matches(raw: str, version: str) -> Optional[bool]:
    # Maven does not trim inside a range: a bound with a space is one it
    # cannot read (3.9 then leaves the profile inactive, with a warning), so it
    # is not one SAG reads either.
    if any(character.isspace() for character in raw):
        return None
    bounds: List[Tuple[str, bool]] = []
    for token in raw.split(","):
        if token.startswith("["):
            bounds.append((token[1:], True))
        elif token.startswith("("):
            bounds.append((token[1:], False))
        elif token.endswith("]"):
            bounds.append((token[:-1], True))
        elif token.endswith(")"):
            bounds.append((token[:-1], False))
        elif not token:
            bounds.append(("", False))
        else:
            return None
    if len(bounds) == 1:
        bounds.append((_RANGE_UPPER_DEFAULT, False))
    if len(bounds) != 2:
        return None
    left = _relation(version, *bounds[0], left=True)
    if left is None:
        return None
    if left == 0:
        return True
    if left < 0:
        return False
    right = _relation(version, *bounds[1], left=False)
    return None if right is None else right <= 0


def jdk_activation_matches(raw: str, version: Optional[str]) -> Tuple[Optional[bool], str]:
    """Maven's ``<jdk>`` test of ``java.version``, or None with what was missing."""
    value = (raw or "").strip()
    if not value or "${" in value:
        return None, f"its JDK condition '{value}' is not one SAG reads"
    if not version:
        return None, "the JDK the build runs on is not known"
    if value.startswith("!"):
        return not version.startswith(value[1:]), ""
    if value.startswith(("[", "(")):
        matched = _jdk_range_matches(value, version)
        if matched is None:
            return None, f"its JDK condition '{value}' is not one SAG reads"
        return matched, ""
    return version.startswith(value), ""


# --- property -------------------------------------------------------------------


def _java_specification_version(version: str) -> Optional[str]:
    match = re.match(r"^1\.(\d+)", version)
    if match:
        return f"1.{match.group(1)}"
    match = re.match(r"^(\d+)", version)
    return match.group(1) if match else None


def _property_value(name: str, facts: MavenActivationFacts) -> Tuple[Optional[str], bool, str]:
    """(value or None when it is not set, whether that is known, what was missing)."""
    if facts.user_properties is None:
        return None, False, (
            facts.command_gap or "the build command's properties are not known"
        )
    if name in facts.user_properties:
        return facts.user_properties[name], True, ""
    if name in facts.system_properties:
        return facts.system_properties[name], True, ""
    if name == "java.version":
        if facts.java_version:
            return facts.java_version, True, ""
        return None, False, "the JDK the build runs on is not known"
    if name in {"java.specification.version", "java.vm.specification.version"}:
        spec = _java_specification_version(facts.java_version or "")
        if spec:
            return spec, True, ""
        return None, False, "the JDK the build runs on is not known"
    if name.startswith("os.") and facts.os is not None and name in {"os.name", "os.arch", "os.version"}:
        return {"os.name": facts.os.name, "os.arch": facts.os.arch, "os.version": facts.os.version}[
            name
        ], True, ""
    if name.startswith("env."):
        return None, False, f"the environment variable '{name[4:]}' is not known"
    if name in _UNKNOWN_SYSTEM_PROPERTIES or name.startswith(_UNKNOWN_SYSTEM_PROPERTY_PREFIXES):
        return None, False, f"the system property '{name}' is not known"
    return None, True, ""


def property_activation_matches(
    element: ET.Element, facts: MavenActivationFacts
) -> Tuple[Optional[bool], str]:
    name = ""
    value = ""
    for child in element:
        if _local(child) == "name":
            name = _text(child)
        elif _local(child) == "value":
            value = _text(child)
    reverse_name = name.startswith("!")
    if reverse_name:
        name = name[1:]
    if not name or "${" in name or "${" in value:
        return None, "its property condition is not one SAG reads"
    actual, known, missing = _property_value(name, facts)
    if not known:
        return None, missing
    if value:
        # Maven ignores a '!' before the name when a value is given.
        reverse_value = value.startswith("!")
        expected = value[1:] if reverse_value else value
        result = expected == actual
        return (not result) if reverse_value else result, ""
    result = bool(actual)
    return (not result) if reverse_name else result, ""


# --- os ------------------------------------------------------------------------


def os_activation_matches(
    element: ET.Element, facts: MavenActivationFacts
) -> Tuple[Optional[bool], str]:
    tests = {_local(child): _text(child) for child in element}
    if facts.os is None:
        return None, "the operating system the build runs on is not known"
    facts_os = facts.os
    for key in ("name", "family", "arch", "version"):
        raw = tests.get(key)
        if not raw:
            continue
        reverse = raw.startswith("!")
        wanted = (raw[1:] if reverse else raw).lower()
        if key == "family":
            holds = wanted in {family.lower() for family in facts_os.families}
        else:
            holds = wanted == getattr(facts_os, key).lower()
        if holds == reverse:
            return False, ""
    return True, ""


# --- file ----------------------------------------------------------------------


def _under_module_directory(raw: str) -> bool:
    """Whether a `<file>` path is read from the module's directory: one that
    starts with `${basedir}` / `${project.basedir}`, or any relative path, a
    property inside it included (`conf/${env.name}.properties`). A path that
    starts with `/`, a drive letter, or another property (`${user.home}`) is not."""
    if raw.startswith(("${basedir}", "${project.basedir}")):
        return True
    return not (raw.startswith(("/", "\\", "${")) or re.match(r"[A-Za-z]:[\\/]", raw))


def file_activation_matches(
    element: ET.Element,
    facts: MavenActivationFacts,
    basedir: Optional[str],
    *,
    has_modules: bool = False,
) -> Tuple[Optional[bool], str]:
    tests = {_local(child): _text(child) for child in element}
    exists = tests.get("exists", "")
    missing = tests.get("missing", "")
    raw, wants_existence = (exists, True) if exists else (missing, False)
    if not raw:
        return None, "its file condition names no file"
    if has_modules and not _under_module_directory(raw):
        # An absolute path or one under `${user.home}` names one file for
        # every module: whether it existed for the user the build ran as,
        # when it started, is what decides, and SAG does not read that.
        return None, (
            f"whether '{raw}' existed for the build's user when the build started is not known"
        )
    if has_modules:
        # The modules inherit the profile, and Maven tests the condition in
        # each module's own directory, not only in this POM's.
        return None, (
            f"the build has modules, and Maven tests whether '{raw}' exists in "
            "each module's own directory"
        )
    path = raw
    if basedir:
        # Only ${basedir}: Maven lines before 3.9 leave ${project.basedir}
        # unreplaced here, so which path was tested depends on the line.
        path = path.replace("${basedir}", basedir)
    if "${" in path:
        return None, f"whether '{raw}' exists is not known"
    if not path.startswith("/"):
        if not basedir:
            return None, f"whether '{raw}' exists is not known"
        path = posixpath.join(basedir, path)
    path = posixpath.normpath(path)
    present = facts.file_exists(path) if facts.file_exists is not None else None
    if present is None:
        return None, f"whether '{raw}' exists is not known"
    return present if wants_existence else not present, ""


# --- one POM -------------------------------------------------------------------


def _conditions(
    activation: ET.Element,
    facts: MavenActivationFacts,
    basedir: Optional[str],
    has_modules: bool = False,
) -> Tuple[bool, Optional[bool], str]:
    """(has a condition, whether all hold or None, what was missing)."""
    seen: Dict[str, int] = {}
    found = False
    unknown: List[str] = []
    for child in activation:
        kind = _local(child)
        if kind == "activeByDefault":
            continue
        found = True
        seen[kind] = seen.get(kind, 0) + 1
        if seen[kind] > 1:
            return True, None, f"it states more than one '{kind}' condition"
        if kind == "jdk":
            holds, missing = jdk_activation_matches(_text(child), facts.java_version)
        elif kind == "property":
            holds, missing = property_activation_matches(child, facts)
        elif kind == "os":
            holds, missing = os_activation_matches(child, facts)
        elif kind == "file":
            holds, missing = file_activation_matches(
                child, facts, basedir, has_modules=has_modules
            )
        else:
            holds, missing = None, f"its '{kind}' condition is not one SAG evaluates"
        if holds is False:
            return True, False, ""
        if holds is None:
            unknown.append(missing)
    if unknown:
        return found, None, "; ".join(dict.fromkeys(unknown))
    return found, (True if found else False), ""


def decide_pom_profiles(
    profiles: Iterable[ET.Element],
    facts: MavenActivationFacts,
    *,
    basedir: Optional[str] = None,
    has_modules: bool = False,
) -> Dict[int, ProfileDecision]:
    """Each profile of ONE POM, keyed by ``id()`` of its element.

    ``has_modules`` says the POM's build has modules, which inherit its
    profiles: a ``<file>`` condition is then not decided from this POM's
    directory alone."""
    decisions: Dict[int, ProfileDecision] = {}
    defaults: List[ET.Element] = []
    possibly_active: List[str] = []
    profiles = list(profiles)
    for profile in profiles:
        name = (profile.findtext("id") or "").strip()
        if name in facts.disabled_profiles:
            decisions[id(profile)] = ProfileDecision(INACTIVE)
            continue
        if name in facts.enabled_profiles:
            decisions[id(profile)] = ProfileDecision(ACTIVE)
            continue
        activation = profile.find("activation")
        by_default = activation is not None and any(
            _local(child) == "activeByDefault" and _text(child).lower() == "true"
            for child in activation
        )
        found, holds, missing = (
            _conditions(activation, facts, basedir, has_modules)
            if activation is not None
            else (False, False, "")
        )
        if holds is True:
            decisions[id(profile)] = ProfileDecision(ACTIVE)
        elif holds is None:
            decisions[id(profile)] = ProfileDecision(UNKNOWN, missing)
            possibly_active.append(name or "unnamed")
            if by_default:
                defaults.append(profile)
        elif by_default:
            defaults.append(profile)
        elif not found and not facts.command_known:
            decisions[id(profile)] = ProfileDecision(
                UNKNOWN,
                "it is active only when the build selects it by name, "
                f"and {facts.command_unknown()}",
            )
        else:
            decisions[id(profile)] = ProfileDecision(INACTIVE)
    active_elsewhere = any(
        decision.state == ACTIVE for decision in decisions.values()
    )
    for profile in defaults:
        if decisions.get(id(profile), ProfileDecision(UNKNOWN)).state == ACTIVE:
            continue
        if not facts.command_known:
            # The part of the command SAG does not know may select this
            # profile by name, or another of its POM.
            decisions[id(profile)] = ProfileDecision(
                UNKNOWN,
                "it is active by default unless another profile of its POM is "
                f"active, and {facts.command_unknown()}",
            )
            continue
        if active_elsewhere:
            if id(profile) not in decisions:
                decisions[id(profile)] = ProfileDecision(INACTIVE)
            continue
        others = [
            other
            for other in possibly_active
            if other != ((profile.findtext("id") or "").strip() or "unnamed")
        ]
        if id(profile) in decisions:
            # Its own conditions are not known: active either way unless another
            # profile is.
            if not others:
                decisions[id(profile)] = ProfileDecision(ACTIVE)
            continue
        if others:
            decisions[id(profile)] = ProfileDecision(
                UNKNOWN,
                "it is active by default only when no other profile of its POM is "
                f"active, and whether {_quoted(others)} is active is not known",
            )
        else:
            decisions[id(profile)] = ProfileDecision(ACTIVE)
    return decisions


def _quoted(names: List[str]) -> str:
    quoted = [f"'{name}'" for name in names]
    return quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " or " + quoted[-1]


# --- the build command -----------------------------------------------------------


def maven_command_properties(
    tokens: Iterable[str], *, bare_value: str = "true"
) -> Optional[Dict[str, str]]:
    """The ``-D`` properties of Maven arguments, or None when one cannot be read.

    ``-Dname`` sets ``name`` to ``true`` on Maven's command line and in
    ``.mvn/maven.config``, as Maven does. In ``.mvn/jvm.config`` the words go
    to the JVM, where ``-Dname`` sets the empty string: pass ``bare_value=""``.
    """
    properties: Dict[str, str] = {}
    tokens = list(tokens)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        definition: Optional[str] = None
        if token in {"-D", "--define"}:
            if index + 1 >= len(tokens):
                return None
            definition = tokens[index + 1]
            index += 1
        elif token.startswith("--define="):
            definition = token.split("=", 1)[1]
        elif token.startswith("-D"):
            definition = token[2:]
        elif token.startswith("--define"):
            return None
        index += 1
        if definition is None:
            continue
        name, separator, value = definition.partition("=")
        if not name.strip():
            return None
        properties[name] = value if separator else bare_value
    return properties


def maven_config_arguments(text: str) -> Optional[List[str]]:
    """The arguments a ``.mvn/maven.config`` or ``.mvn/jvm.config`` adds."""
    arguments: List[str] = []
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            arguments.extend(shlex.split(line))
        except ValueError:
            return None
    return arguments


def maven_config_profiles(arguments: Iterable[str]) -> Optional[Tuple[frozenset, frozenset]]:
    """The ``-P`` selection a config file adds, or None when it cannot be read."""
    enabled: set = set()
    disabled: set = set()
    arguments = list(arguments)
    index = 0
    while index < len(arguments):
        token = arguments[index]
        value: Optional[str] = None
        if token in {"-P", "--activate-profiles"}:
            if index + 1 >= len(arguments):
                return None
            value = arguments[index + 1]
            index += 1
        elif token.startswith("--activate-profiles="):
            value = token.split("=", 1)[1]
        elif token.startswith("--activate-profiles"):
            return None
        elif token.startswith("-P"):
            value = token[2:].removeprefix("=")
        index += 1
        if value is None:
            continue
        for item in value.split(","):
            parsed = maven_profile_item(item)
            if parsed is None:
                return None
            (disabled if parsed[1] else enabled).add(parsed[0])
    return frozenset(enabled), frozenset(disabled)


def maven_profile_item(item: str) -> Optional[Tuple[str, bool]]:
    """One name of a ``-P`` list as Maven reads it: (name, deselected), or
    None when it is not one SAG reads.

    ``+name`` selects, ``!name`` and ``-name`` deselect. ``?name`` (Maven 4's
    optional selection) and anything else unusual are not read.
    """
    item = item.strip()
    if not item:
        return None
    deselected = item[0] in {"!", "-"}
    if item[0] in {"!", "-", "+"}:
        item = item[1:]
    if (
        not item
        or item[0] in {"!", "-", "+", "?"}
        or any(char.isspace() or char in "\x00\r\n,?" for char in item)
    ):
        return None
    return item, deselected


_SETTINGS_OPTIONS = ("-s", "--settings", "-gs", "--global-settings")
# Maven options whose value is the next word, which may itself start with "-s".
_VALUE_OPTIONS = frozenset(
    {
        "-pl",
        "--projects",
        "-rf",
        "--resume-from",
        "-f",
        "--file",
        "-T",
        "--threads",
        "-l",
        "--log-file",
        "-t",
        "--toolchains",
        "-gt",
        "--global-toolchains",
        "-b",
        "--builder",
        "-D",
        "--define",
        "-P",
        "--activate-profiles",
    }
)


def maven_settings_option(tokens: Iterable[str]) -> Optional[str]:
    """The settings file Maven arguments name (``-s``, ``-gs`` and their long
    forms), "" when they name none. A settings file can select POM profiles
    and set the properties their activation reads, which SAG does not read."""
    tokens = list(tokens)
    skip = False
    for index, token in enumerate(tokens):
        if skip:
            # The value of the option before it (`-pl -slow-tests` excludes a
            # module), not an option of its own.
            skip = False
            continue
        if token in _VALUE_OPTIONS:
            skip = True
            continue
        if token in _SETTINGS_OPTIONS:
            return tokens[index + 1] if index + 1 < len(tokens) else token
        for option in ("--settings=", "--global-settings="):
            if token.startswith(option):
                return token[len(option) :] or token
        if token.startswith("-gs") or (token.startswith("-s") and len(token) > 2):
            return token[3:] if token.startswith("-gs") else token[2:]
    return ""


__all__ = [
    "ACTIVE",
    "INACTIVE",
    "UNKNOWN",
    "MavenActivationFacts",
    "MavenOsFacts",
    "ProfileDecision",
    "decide_pom_profiles",
    "file_activation_matches",
    "jdk_activation_matches",
    "maven_command_properties",
    "maven_config_arguments",
    "maven_config_profiles",
    "maven_profile_item",
    "maven_settings_option",
    "os_activation_matches",
    "property_activation_matches",
]
