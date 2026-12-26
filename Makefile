.NOTPARALLEL:

.PHONY: help lint test test-unit test-integration test-all build verify-dist wheel-smoke typecheck check release-check release release-recover

PYTHON ?= python3
UV ?= uv
UV_BOOTSTRAP_VERSION ?= 0.14.0
UV_BOOTSTRAP_DIR ?= $(HOME)/.cache/d2d-copilot/uv-$(UV_BOOTSTRAP_VERSION)
VERSION ?=

help:
	@printf '%s\n' \
	  'lint             Run the repository Ruff gate' \
	  'typecheck        Run strict Pyright checks for source and tests' \
  'test             Run the complete test suite (bootstrap pinned uv if needed)' \
	  'test-unit        Run the complete pytest suite (the repository has one pytest suite)' \
	  'test-integration Build/install the wheel and run the installed-wheel FastAPI example test' \
	  'test-all         Run tests in sequence' \
	  'build            Build wheel and source distribution' \
	  'verify-dist      Verify distribution contents' \
	  'wheel-smoke      Install the wheel in a clean venv and run the installed CLI smoke' \
	  'check            Run lint, tests, build, distribution verification and wheel smoke' \
	  'release-check    Run all local release gates without publishing' \
	  'release VERSION=x.y.z  Tag and push the verified current main commit to trigger publication'
	@printf '%s\n' 'release-recover TAG=vX.Y.Z  Rebuild and create a GitHub Release for an already-published version (no PyPI upload)'

lint:
	$(UV) run --locked ruff check .

typecheck:
	$(UV) run --locked pyright

# CI currently has one pytest suite; do not invent unit/integration markers.
test-unit:
	$(UV) run --locked pytest -vv

test-integration: build
	@set -eu; tmpdir=$$(mktemp -d); trap 'rm -rf "$${tmpdir}"' EXIT; \
	  $(PYTHON) -m venv "$${tmpdir}/venv"; \
	  "$${tmpdir}/venv/bin/python" -m pip install --disable-pip-version-check dist/*.whl \
	    "fastapi>=0.115,<1" "httpx>=0.27,<1" "pytest>=8.3"; \
	  "$${tmpdir}/venv/bin/python" -m pytest -q examples/fastapi/test_app.py

test-all: test-unit test-integration

# Generic repository-local Task-v1 runners use the conventional "make test" entry point.
# Bootstrap a pinned uv into a private cache when the runner does not provide it.
test:
	@if command -v "$(UV)" >/dev/null 2>&1; then \
	  $(UV) sync --locked --all-groups --extra mcp && make test-all; \
	else \
	  bootstrap_uv="$(UV_BOOTSTRAP_DIR)/bin/uv"; \
	  if [ ! -x "$$bootstrap_uv" ]; then \
	    mkdir -p "$(dir $(UV_BOOTSTRAP_DIR))"; \
	    $(PYTHON) -m venv "$(UV_BOOTSTRAP_DIR)"; \
	    "$(UV_BOOTSTRAP_DIR)/bin/python" -m pip install --disable-pip-version-check "uv==$(UV_BOOTSTRAP_VERSION)"; \
	  fi; \
	  "$$bootstrap_uv" sync --locked --all-groups --extra mcp && make UV="$$bootstrap_uv" test-all; \
	fi

build:
	rm -rf dist
	@if command -v "$(UV)" >/dev/null 2>&1; then \\
	  $(UV) build; \\
	else \\
	  bootstrap_uv="$(UV_BOOTSTRAP_DIR)/bin/uv"; \\
	  if [ ! -x "$bootstrap_uv" ]; then \\
	    mkdir -p "$(dir $(UV_BOOTSTRAP_DIR))"; \\
	    $(PYTHON) -m venv "$(UV_BOOTSTRAP_DIR)"; \\
	    "$(UV_BOOTSTRAP_DIR)/bin/python" -m pip install --disable-pip-version-check "uv==$(UV_BOOTSTRAP_VERSION)"; \\
	  fi; \\
	  "$bootstrap_uv" build; \\
	fi

verify-dist: build
	$(PYTHON) scripts/verify_distribution_contents.py dist/

wheel-smoke: build
	@set -eu; tmpdir=$$(mktemp -d); trap 'rm -rf "$${tmpdir}"' EXIT; \
	  $(PYTHON) -m venv "$${tmpdir}/venv"; \
	  "$${tmpdir}/venv/bin/python" -m pip install --disable-pip-version-check dist/*.whl; \
	  export PATH="$${tmpdir}/venv/bin:$${PATH}"; \
	  (cd "$${tmpdir}" && "$${tmpdir}/venv/bin/python" "$(CURDIR)/scripts/smoke_installed_wheel.py")

check: help lint typecheck test-all verify-dist wheel-smoke

release-check: check
	@printf '%s\n' 'Local release gates passed. Publication still requires a clean main commit, matching annotated tag, GitHub CI, PyPI and GitHub Release verification.'

# Publishing is an explicit maintainer action. The tag-push workflow performs
# OIDC publication; workflow_dispatch is recovery-only and does not republish.
release:
	@test -n "$(VERSION)" || (echo 'Usage: make release VERSION=x.y.z' >&2; exit 2)
	@$(PYTHON) -c 'import re,sys; sys.exit(0 if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", sys.argv[1]) else 2)' "$(VERSION)"
	@test "$(shell git branch --show-current)" = "main" || (echo 'Release must run from main.' >&2; exit 2)
	@test -z "$(shell git status --porcelain)" || (echo 'Working tree must be clean.' >&2; exit 2)
	@! git rev-parse -q --verify "refs/tags/v$(VERSION)" >/dev/null || (echo 'Release tag already exists.' >&2; exit 2)
	@git fetch origin main --quiet
	@test "$$(git rev-parse HEAD)" = "$$(git rev-parse origin/main)" || (echo 'Local main must equal origin/main.' >&2; exit 2)
	@test "$$($(PYTHON) -c 'import tomllib; print(tomllib.loads(open("pyproject.toml", "rb").read().decode())["project"]["version"])')" = "$(VERSION)" || (echo 'VERSION must match pyproject.toml.' >&2; exit 2)
	@grep -Fq '## [$(VERSION)]' CHANGELOG.md || (echo 'CHANGELOG.md must contain a section for VERSION.' >&2; exit 2)
	@$(MAKE) release-check
	@git tag -a "v$(VERSION)" -m "Release v$(VERSION)"
	@git push origin "v$(VERSION)"

# Recover a missing GitHub Release for a version already published to PyPI.
# This invokes workflow_dispatch, whose publish job is intentionally disabled.
release-recover:
	@test -n "$(TAG)" || (echo 'Usage: make release-recover TAG=vX.Y.Z' >&2; exit 2)
	@$(PYTHON) -c 'import re,sys; sys.exit(0 if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", sys.argv[1]) else 2)' "$(TAG)"
	@$(PYTHON) -c 'import sys,urllib.request; urllib.request.urlopen(f"https://pypi.org/pypi/data-to-decision-copilot/{sys.argv[1][1:]}/json", timeout=15).close()' "$(TAG)"
	gh workflow run publish.yml -f tag="$(TAG)" --repo mojtaba-arvin/data-to-decision-copilot
