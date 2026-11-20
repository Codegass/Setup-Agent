""""Unchanged since the survey", for what the Maven Java-requirement reading reads.

The reading of the Java requirement's open Maven profiles from the last Maven
build first checked that nothing the survey fingerprints had changed. In one
attempt a build generated a git-ignored `pyproject.toml` outside `target/`;
the whole-project fingerprint changed, the profiles stayed open, and the
outcome came to depend on whether a re-survey happened to run before the last
build. The reading depends only on the POMs and the `.mvn/` configuration
files, so the survey records a digest of exactly those, and the reading
compares it. A record without it (an older one) behaves as before.
"""

from __future__ import annotations

from test_invocation_java_profiles import fixture_run
from test_java_choice_sites import HostShellOrch

from sag.agent.physical_survey import config_fingerprint, maven_inputs_fingerprint

CHANGED = "the project's build configuration has changed since the survey"


def _project(tmp_path):
    root = tmp_path / "proj"
    (root / "core").mkdir(parents=True)
    (root / ".mvn" / "wrapper").mkdir(parents=True)
    (root / "pom.xml").write_text("<project><modules><module>core</module></modules></project>")
    (root / "core" / "pom.xml").write_text("<project/>")
    (root / ".mvn" / "maven.config").write_text("-B\n")
    (root / ".mvn" / "wrapper" / "maven-wrapper.properties").write_text("distributionUrl=x\n")
    return root


def test_a_generated_file_outside_the_poms_and_mvn_leaves_the_digest_equal(tmp_path):
    root = _project(tmp_path)
    orch = HostShellOrch()
    whole, maven = config_fingerprint(orch, str(root)), maven_inputs_fingerprint(orch, str(root))
    assert whole and maven

    (root / "client").mkdir()
    (root / "client" / "pyproject.toml").write_text("[project]\nname='generated'\n")
    # A wrapper's downloaded jar is the build's own output, not configuration.
    (root / ".mvn" / "wrapper" / "maven-wrapper.jar").write_bytes(b"jar")
    # A build extension's own state beside the configuration.
    (root / ".mvn" / ".extension-state").mkdir()
    (root / ".mvn" / ".extension-state" / "workspace-id").write_text("id\n")
    (root / "core" / "target").mkdir()
    (root / "core" / "target" / "pom.xml").write_text("<project/>")

    assert config_fingerprint(orch, str(root)) != whole
    assert maven_inputs_fingerprint(orch, str(root)) == maven


def test_a_pom_or_an_mvn_configuration_change_changes_the_digest(tmp_path):
    root = _project(tmp_path)
    orch = HostShellOrch()
    before = maven_inputs_fingerprint(orch, str(root))

    (root / "core" / "pom.xml").write_text("<project><properties/></project>")
    after_pom = maven_inputs_fingerprint(orch, str(root))
    assert after_pom != before

    (root / ".mvn" / "jvm.config").write_text("-Dx=1\n")
    after_jvm = maven_inputs_fingerprint(orch, str(root))
    assert after_jvm != after_pom

    (root / ".mvn" / "maven.config").write_text("-B -Pextra\n")
    assert maven_inputs_fingerprint(orch, str(root)) != after_jvm


def test_the_digest_is_none_when_the_probe_cannot_run():
    class Failing:
        def execute_command(self, command, **kwargs):
            return {"success": False, "output": "", "exit_code": 1}

    assert maven_inputs_fingerprint(Failing(), "/workspace/proj") is None
    assert maven_inputs_fingerprint(None, "/workspace/proj") is None


def _run(monkeypatch, *, whole, maven, recorded_maven="mvn-7"):
    run, manifest = fixture_run(monkeypatch)
    if recorded_maven is not None:
        manifest["survey"]["maven_inputs_fingerprint"] = recorded_maven
    monkeypatch.setattr("sag.agent.physical_survey.config_fingerprint", lambda *a: whole)
    monkeypatch.setattr("sag.agent.physical_survey.maven_inputs_fingerprint", lambda *a: maven)
    return run, manifest


def test_an_unrelated_fingerprinted_file_changing_no_longer_keeps_the_profiles_open(monkeypatch):
    run, manifest = _run(monkeypatch, whole="cfg-changed", maven="mvn-7")

    result = run.validator._java_requirements_for_invocation(manifest)

    assert result["unresolved"] == []
    assert result["compiler_toolchain"] is False


def test_a_pom_or_mvn_change_still_keeps_them_open_with_the_same_reason(monkeypatch):
    run, manifest = _run(monkeypatch, whole="cfg-7", maven="mvn-changed")

    result = run.validator._java_requirements_for_invocation(manifest)

    assert result["unresolved"] == manifest["java_requirements"]["unresolved"]
    assert set(result["unresolved_reasons"].values()) == {CHANGED}


def test_an_older_record_without_the_digest_behaves_as_before(monkeypatch):
    run, manifest = _run(monkeypatch, whole="cfg-changed", maven="mvn-7", recorded_maven=None)

    result = run.validator._java_requirements_for_invocation(manifest)

    assert result["unresolved"] == manifest["java_requirements"]["unresolved"]
    assert set(result["unresolved_reasons"].values()) == {CHANGED}

    run, manifest = _run(monkeypatch, whole="cfg-7", maven="mvn-changed", recorded_maven=None)
    assert run.validator._java_requirements_for_invocation(manifest)["unresolved"] == []


def test_the_survey_records_the_digest_in_its_stamp_and_the_preflight_accepts_it():
    from build_requirements_fakes import complete_build_requirements_v1

    from sag.tools.internal.build_preflight import validate_build_requirements_v1

    manifest = complete_build_requirements_v1(
        project_root="/workspace/proj", target_sha="a" * 40, config_fingerprint="cfg-7"
    )
    manifest["survey"]["maven_inputs_fingerprint"] = "123 456"
    assert validate_build_requirements_v1(manifest)["survey"]["maven_inputs_fingerprint"] == (
        "123 456"
    )
