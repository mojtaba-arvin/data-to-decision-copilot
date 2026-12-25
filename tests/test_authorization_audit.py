from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from d2d.core.authorization_audit import (
    AuthorizationAuditEvent,
    AuthorizationAuditJournal,
)
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_lock import journal_write_lock


def _event(
    *,
    event_id: str | None = None,
    decision: str = "allow",
    subject_id: str = "subject-1",
) -> AuthorizationAuditEvent:
    return AuthorizationAuditEvent(
        event_id=event_id or str(uuid4()),
        tenant_id="tenant-1",
        subject_id=subject_id,
        presented_tenant_id="tenant-1",
        resource="query",
        action="query:execute",
        decision=decision,  # type: ignore[arg-type]
        reason_code="capability_granted" if decision == "allow" else "capability_missing",
    )


@pytest.mark.parametrize("subject_id", ("_opaque-user-id", "-opaque-user-id"))
def test_authorization_audit_accepts_urlsafe_user_identifiers(subject_id: str) -> None:
    event = _event(subject_id=subject_id)
    assert event.subject_id == subject_id


def test_authorization_audit_journal_appends_verifies_and_is_idempotent(tmp_path: Path) -> None:
    journal = AuthorizationAuditJournal(tmp_path / "authorization.sqlite")
    first = _event()
    second = _event(decision="deny")

    one = journal.append(first)
    repeated = journal.append(first)
    two = journal.append(second)

    assert one.sequence == 1
    assert repeated == one
    assert two.sequence == 2
    assert two.previous_hash == one.entry_hash
    report = journal.verify()
    assert report.valid
    assert report.records_checked == 2
    assert report.last_hash == two.entry_hash
    assert [item.event.event_id for item in journal.records()] == [
        first.event_id,
        second.event_id,
    ]


def test_authorization_audit_rejects_event_id_reuse_with_different_content(tmp_path: Path) -> None:
    journal = AuthorizationAuditJournal(tmp_path / "authorization.sqlite")
    event_id = str(uuid4())
    journal.append(_event(event_id=event_id))

    with pytest.raises(ValueError, match="reused with different content"):
        journal.append(_event(event_id=event_id, decision="deny"))


def test_authorization_audit_is_append_only_and_detects_schema_tampering(tmp_path: Path) -> None:
    path = tmp_path / "authorization.sqlite"
    journal = AuthorizationAuditJournal(path)
    journal.append(_event())

    connection = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE authorization_audit_records SET payload_json = '{}' WHERE sequence = 1"
            )
        connection.execute("DROP TRIGGER authorization_audit_no_update")
        connection.commit()
    finally:
        connection.close()

    report = journal.verify()
    assert not report.valid
    assert report.error is not None
    assert "triggers are missing" in report.error




def test_evidence_verification_does_not_reacquire_rotation_writer_lock(
    tmp_path: Path,
) -> None:
    path = tmp_path / "evidence.sqlite"
    store = SQLiteEvidenceStore(path)
    journal = AuthorizationAuditJournal(path)
    journal.append(_event())

    # Rotation callers already hold the paired journal writer lock when they
    # initialize checkpoint metadata; read-only audit verification must not
    # attempt to acquire that non-reentrant lock again.
    with journal_write_lock(path):
        report = store.verify()

    assert report.valid is True
    assert report.authorization_audit_checked == 1

def test_authorization_audit_rejects_non_persistent_and_untrusted_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="persistent SQLite path"):
        AuthorizationAuditJournal(":memory:")

    with pytest.raises(ValueError, match="opaque safe identifier"):
        AuthorizationAuditEvent(
            tenant_id="tenant with spaces",
            subject_id="subject-1",
            presented_tenant_id="tenant-1",
            resource="query",
            action="query:execute",
            decision="allow",
            reason_code="capability_granted",
        )

    document = _event().to_document()
    document["raw_customer_record"] = "must-not-be-accepted"
    with pytest.raises(ValueError, match="unexpected schema"):
        AuthorizationAuditEvent.from_document(document)


@pytest.mark.parametrize(
    "sensitive_field",
    (
        "access_token",
        "api_key",
        "password",
        "private_key",
        "query_text",
        "raw_customer_record",
        "source_row",
    ),
)
def test_authorization_audit_rejects_secret_and_source_data_fields(
    sensitive_field: str,
) -> None:
    event = _event()
    document = event.to_document()
    document[sensitive_field] = "SENTINEL-DO-NOT-PERSIST-9f4d2a"
    with pytest.raises(ValueError, match="unexpected schema"):
        AuthorizationAuditEvent.from_document(document)


def test_authorization_audit_serialization_is_an_allowlisted_privacy_projection() -> None:
    event = _event()
    document = event.to_document()
    encoded = json.dumps(document, sort_keys=True)

    assert set(document) == {
        "event_id",
        "occurred_at_utc",
        "tenant_id",
        "subject_id",
        "presented_tenant_id",
        "resource",
        "action",
        "decision",
        "reason_code",
        "policy_version",
    }
    for sentinel in (
        "SENTINEL-ACCESS-TOKEN",
        "SENTINEL-PRIVATE-KEY",
        "SENTINEL-QUERY-TEXT",
        "SENTINEL-CUSTOMER-ROW",
    ):
        assert sentinel not in encoded
