# Changelog

All notable changes are recorded here. This project follows Keep a Changelog
principles and Semantic Versioning. Version 0.0.1 is the initial public alpha
baseline; it is not a production-readiness claim.

## [0.0.1] - 2026-12-03

### Added
- Initial public alpha distribution of the existing Data-to-Decision Copilot.
- Read-only natural-language analytics with typed query planning and bounded DuckDB execution.
- Execution-derived evidence, SQLite evidence and decision-trace journals, integrity verification, and historical replay.
- Deterministic Persian/English planning and an optional local Ollama structured-plan provider.
- CLI, REST, MCP stdio, browser interface, and Docker Compose reference deployment.

### Known limitations
- The public Python Engine facade and stable third-party adapter contracts are not yet complete; current internal APIs may change.
- Remote REST is for trusted single-tenant deployments only. Multi-tenant isolation is not yet qualified.
- Autonomous decision generation remains disabled pending the independent verification gates tracked by Issue #31.
- Process isolation and Docker execution have deployment-specific trust limitations; see SECURITY.md and the operations documentation.
- Python 3.13 or newer is required for this initial distribution.
