"""Optional durable storage adapters."""

from d2d.storage.postgres import FencingToken, PostgresFencedStore, StaleOwnerError
from d2d.storage.postgres_adapters import (
    PostgresDecisionTraceStore,
    PostgresEvidenceStore,
    PostgresLeaseKeeper,
    PostgresQueryHistoryStore,
    PostgresStorageAdapters,
    create_postgres_storage_adapters,
)
from d2d.storage.postgres_migration import (
    PostgresMigrationReport,
    migrate_sqlite_journals_to_postgres,
)
from d2d.storage.postgres_paired_rotation import (
    PairedRotationReconciliationReport,
    PostgresPairedRotationCoordinator,
    PostgresPairedRotationPublisher,
    PostgresPairedRotationReport,
)
from d2d.storage.postgres_recovery import (
    PostgresRecoveryBundleReport,
    create_postgres_recovery_bundle,
    restore_postgres_recovery_bundle,
    verify_postgres_recovery_bundle,
)

__all__ = [
    "FencingToken",
    "PostgresDecisionTraceStore",
    "PostgresEvidenceStore",
    "PostgresFencedStore",
    "PostgresLeaseKeeper",
    "PairedRotationReconciliationReport",
    "PostgresMigrationReport",
    "PostgresPairedRotationCoordinator",
    "PostgresPairedRotationPublisher",
    "PostgresPairedRotationReport",
    "PostgresQueryHistoryStore",
    "PostgresRecoveryBundleReport",
    "PostgresStorageAdapters",
    "StaleOwnerError",
    "create_postgres_recovery_bundle",
    "create_postgres_storage_adapters",
    "migrate_sqlite_journals_to_postgres",
    "restore_postgres_recovery_bundle",
    "verify_postgres_recovery_bundle",
]
