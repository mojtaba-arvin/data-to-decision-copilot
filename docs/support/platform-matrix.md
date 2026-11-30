# Supported platform matrix

## Current support declaration

The only platform combination with repository CI evidence for package build,
installed-wheel smoke, and offline wheelhouse installation is:

| OS / runner | Architecture | Python | Status | Evidence |
|---|---|---|---|---|
| GitHub-hosted Ubuntu `ubuntu-24.04` | x86_64 | CPython 3.13 | CI-verified target | CI quality, wheel build, installed CLI smoke, and offline wheelhouse demo |

The browser UI workflow separately pins `ubuntu-24.04` and Node.js 22 for
Chromium tests. This is browser-test infrastructure evidence, not a claim that
the complete runtime installation matrix has been verified on every Ubuntu
release.

## Explicitly not verified / not currently supported

Until the complete quality, package, installed-wheel, offline-install, and
runtime smoke suite is executed on an exact target, do not claim support for:

- Windows (all versions and architectures).
- macOS (Intel and Apple Silicon).
- Linux ARM64 or other non-x86_64 architectures.
- CPython versions other than 3.13, including 3.12 and 3.14+.
- Other Linux distributions/releases as a production support commitment.

The package metadata currently declares Python `>=3.13`; that declaration is
not evidence that every later Python version has been tested. DuckDB and other
native dependencies make OS/architecture-specific wheel availability part of
the installation contract.

## Release policy

A platform may be added to the supported matrix only when an exact CI run
records all of the following against the release candidate SHA:

1. Ruff, Pyright, and the complete test/coverage suite.
2. Wheel and source distribution build.
3. Installation of the built wheel in a clean environment.
4. Offline wheelhouse installation without package-index access.
5. Installed CLI demo, schema discovery, and query journey.
6. Runtime-specific smoke checks, including TLS/authentication when remote REST
   is included in the target.

Record the runner image/version, architecture, Python patch version, artifact
SHA-256, and workflow run URL. The primary CI jobs are pinned to `ubuntu-24.04` so the supported validation
image does not move when GitHub changes the `ubuntu-latest` alias.

Issue #124 owns expanding this matrix and adding previous-release database
upgrade fixtures. Issue #127 owns the integrated disposable-environment
browser-to-service and restore acceptance drill.
