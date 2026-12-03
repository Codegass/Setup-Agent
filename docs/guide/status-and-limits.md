# Status and limits

Part of the [SAG documentation](../../README.md#documentation).

- The package version is 0.3.0 (June 2026). Everything since then is listed under *Unreleased* in the [changelog](../../CHANGELOG.md) and has not been tagged as a release.
- Build backends are Maven, Gradle and Python with pytest. Other build systems are not supported.
- CI facts (JDKs, test commands) are read from GitHub Actions workflows only.
- Dependencies are not locked in the repository (`uv.lock` is not committed), so two installs on different days can resolve different versions. `litellm` is the exception and is pinned exactly.
- Token counts are what SAG observed in provider responses. They are not a bill: cached input is not separated and provider-side retries are not visible.
- The Workbench is a local tool without authentication.
