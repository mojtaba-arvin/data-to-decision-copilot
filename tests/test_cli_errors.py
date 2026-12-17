from __future__ import annotations

import errno
import json
import sqlite3
from pathlib import Path
from typing import cast

import pytest

from d2d.application import CopilotService
from d2d.cli import main
from d2d.core.journal_restore import PairedJournalVerificationReport
from d2d.core.model_planning import QueryAbstainedError
from d2d.core.ollama_provider import OllamaProviderError
from d2d.core.query_planning import QueryInputError
from d2d.core.sql_executor import QueryExecutionError, QueryTimeoutError, QueryWorkerError


class _FailingService:
    def __init__(self, failure: Exception) -> None:
        self.failure = failure
        self.closed = False


class _PostgresOperationalError(Exception):
    pass


_PostgresOperationalError.__module__ = "psycopg"



    async def query(self, question: str) -> dict[str, object]:
        raise self.failure

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("failure", "expected_code", "expected_exit"),
    [
        (QueryInputError("private invalid input"), "invalid_input", 2),
        (QueryAbstainedError("private abstention"), "query_abstained", 2),
        (ValueError("private validation detail"), "request_rejected_by_validation_or_policy", 2),
        (OllamaProviderError("private provider endpoint detail"), "model_unavailable", 1),
        (QueryTimeoutError("private timeout detail"), "query_timeout", 1),
        (QueryWorkerError("private worker detail"), "query_worker_unavailable", 1),
        (QueryExecutionError("private execution detail"), "query_execution_failed", 1),
        (_PostgresOperationalError("private postgres DSN"), "storage_unavailable", 1),
        (sqlite3.OperationalError("database is locked"), "storage_busy", 1),
        (sqlite3.OperationalError("database or disk is full"), "storage_unavailable", 1),
        (sqlite3.DatabaseError("private corruption detail"), "storage_unavailable", 1),
        (OSError(errno.ENOSPC, "private disk path"), "storage_unavailable", 1),
        (OSError(errno.EACCES, "private storage path"), "storage_unavailable", 1),
        (OSError(errno.EROFS, "private storage path"), "storage_unavailable", 1),
        (RuntimeError("private unexpected detail"), "request_failed", 1),
    ],
)
def test_cli_query_failures_are_machine_readable_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
    expected_code: str,
    expected_exit: int,
) -> None:
    import d2d.cli

    service = _FailingService(failure)

    def fake_build_service(**kwargs: object) -> CopilotService:
        return cast(CopilotService, service)

    monkeypatch.setattr(d2d.cli, "build_service", fake_build_service)

    exit_code = main(["query", "--catalog", "catalog.duckdb", "--question", "count rows"])

    output = capsys.readouterr()
    assert exit_code == expected_exit
    assert json.loads(output.out) == {"error": expected_code}
    assert str(failure) not in output.out
    assert output.err == ""
    assert service.closed is True



def test_cli_journal_verify_reports_full_chain_summary(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import d2d.cli

    expected = PairedJournalVerificationReport(
        evidence_segments_checked=2,
        evidence_records_verified=7,
        evidence_head_sha256="a" * 64,
        evidence_manifest_sha256="c" * 64,
        trace_segments_checked=2,
        trace_records_verified=3,
        trace_head_sha256="b" * 64,
        trace_manifest_sha256="d" * 64,
        traces_evidence_checked=3,
    )
    captured: dict[str, object] = {}

    def fake_verify(evidence_archive: Path, trace_archive: Path) -> PairedJournalVerificationReport:
        captured["evidence_archive"] = evidence_archive
        captured["trace_archive"] = trace_archive
        return expected

    monkeypatch.setattr(d2d.cli, "verify_paired_journal_archives", fake_verify)
    exit_code = main([
        "journal", "verify",
        "--evidence-archive", "./backup/evidence",
        "--trace-archive", "./backup/traces",
    ])

    output = capsys.readouterr()
    assert exit_code == 0
    assert captured == {
        "evidence_archive": Path("backup/evidence"),
        "trace_archive": Path("backup/traces"),
    }
    assert json.loads(output.out) == {
        "evidence_segments_checked": 2,
        "evidence_records_verified": 7,
        "evidence_head_sha256": "a" * 64,
        "evidence_manifest_sha256": "c" * 64,
        "trace_segments_checked": 2,
        "trace_records_verified": 3,
        "trace_head_sha256": "b" * 64,
        "trace_manifest_sha256": "d" * 64,
        "traces_evidence_checked": 3,
    }
    assert output.err == ""


def test_cli_postgres_profile_reads_dsn_from_environment_and_passes_tenant(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import d2d.cli

    class SuccessfulService:
        closed = False

        async def query(self, question: str) -> dict[str, object]:
            return {"question": question}

        def close(self) -> None:
            self.closed = True

    service = SuccessfulService()
    captured: dict[str, object] = {}

    def fake_build_service(**kwargs: object) -> CopilotService:
        captured.update(kwargs)
        return cast(CopilotService, service)

    monkeypatch.setattr(d2d.cli, "build_service", fake_build_service)
    monkeypatch.setenv("D2D_POSTGRES_DSN", "postgresql://private.example/d2d")

    exit_code = main(
        [
            "query",
            "--catalog",
            "catalog.duckdb",
            "--question",
            "count rows",
            "--storage-backend",
            "postgres",
            "--postgres-tenant-id",
            "tenant-a",
        ]
    )

    output = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(output.out) == {"question": "count rows"}
    assert "postgresql://private.example/d2d" not in output.out
    assert captured["storage_backend"] == "postgres"
    assert captured["postgres_dsn"] == "postgresql://private.example/d2d"
    assert captured["postgres_tenant_id"] == "tenant-a"
    assert captured["postgres_lease_seconds"] == 30
    assert service.closed is True


def test_cli_postgres_profile_fails_closed_when_dsn_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.cli

    called = False

    def fake_build_service(**kwargs: object) -> CopilotService:
        nonlocal called
        called = True
        raise AssertionError("SQLite fallback must not be attempted")

    monkeypatch.setattr(d2d.cli, "build_service", fake_build_service)
    monkeypatch.delenv("D2D_POSTGRES_DSN", raising=False)

    with pytest.raises(ValueError, match="D2D_POSTGRES_DSN"):
        main(
            [
                "query",
                "--catalog",
                "catalog.duckdb",
                "--question",
                "count rows",
                "--storage-backend",
                "postgres",
                "--postgres-tenant-id",
                "tenant-a",
            ]
        )

    assert called is False


def test_cli_postgres_rest_serve_requires_the_locked_tenant_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("D2D_POSTGRES_DSN", "postgresql://test.invalid/d2d")

    with pytest.raises(ValueError, match="requires --tenant-resources"):
        main(
            [
                "serve",
                "--catalog",
                "catalog.duckdb",
                "--storage-backend",
                "postgres",
                "--postgres-tenant-id",
                "tenant-a",
            ]
        )


def test_cli_standalone_mcp_rejects_postgres_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("D2D_POSTGRES_DSN", "postgresql://test.invalid/d2d")

    with pytest.raises(ValueError, match="not supported by the standalone MCP host"):
        main(
            [
                "mcp",
                "--catalog",
                "catalog.duckdb",
                "--storage-backend",
                "postgres",
                "--postgres-tenant-id",
                "tenant-a",
            ]
        )
