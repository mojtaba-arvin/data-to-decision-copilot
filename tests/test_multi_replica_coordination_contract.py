from pathlib import Path


def test_multi_replica_fencing_contract_covers_every_durable_mutation() -> None:
    document = Path("docs/operations/fencing-authority-evaluation.md").read_text(
        encoding="utf-8"
    )

    assert "PostgreSQL is the selected optional durable authority" in document
    assert "PostgreSQL-native paired journal rotation" in document
    assert "#479 / PR #499" in document
    assert (
        "external failover qualification remains target-specific under #276"
        in document
    )
    assert "multi-replica/active-active remains unqualified" in document
    assert "one active process per tenant storage root" in document
    assert "time-of-check/time-of-use race" in document

    required_mutations = (
        "Catalog mutation / metadata publication",
        "Evidence append",
        "DecisionTrace append",
        "Query-history update",
        "Journal rotation / checkpoint",
        "Backup",
        "Restore",
        "Archive publication",
        "Recovery",
    )
    for mutation in required_mutations:
        assert mutation in document

    assert "same transaction" in document
    assert "stale generation" in document
    assert "Do not enable active/active" in document

    coordination = Path("docs/operations/multi-replica-coordination.md").read_text(
        encoding="utf-8"
    )
    mutation_inventory = Path(
        "docs/operations/fencing-mutation-path-inventory.md"
    ).read_text(encoding="utf-8")
    postgres_adapter = Path("docs/operations/postgresql-storage-adapter.md").read_text(
        encoding="utf-8"
    )

    # Keep the self-contained software proof distinct from deployment-specific
    # physical cross-host and managed-service qualification.
    assert "postgres-ha-self-contained.yml" in coordination
    assert "same-runner software qualification" in coordination
    assert "physical cross-host firewall partition unqualified" in coordination
    assert (
        "PostgreSQL 17 standby promotion and former-primary read-only fencing"
        in coordination
    )
    assert "self-contained HA run" in mutation_inventory
    assert "PR #551" in mutation_inventory
    assert "paired rotation plus verified PostgreSQL backup/restore" in postgres_adapter
    assert "does not yet provide:" not in postgres_adapter
    assert "remaining #479 lifecycle integration" not in postgres_adapter


def test_postgres_ha_qualification_fails_closed_without_old_primary_fencing() -> None:
    adr = Path("docs/adr/0026-postgresql-transactional-fencing.md").read_text(
        encoding="utf-8"
    )
    operations = Path("docs/operations/postgresql-ha-qualification.md").read_text(
        encoding="utf-8"
    )
    promotion = Path("scripts/postgres_standby_promotion_qualification.py").read_text(
        encoding="utf-8"
    )
    cross_host = Path("scripts/postgres_cross_host_partition.py").read_text(
        encoding="utf-8"
    )
    workflow = Path(".github/workflows/postgres-ha-qualification.yml").read_text(
        encoding="utf-8"
    )

    assert "Status: Accepted" in adr
    assert "does not authorize multi-replica/active-active deployment" in adr
    assert "pg_promote()" in operations
    assert "sets `default_transaction_read_only=on`" in operations
    assert "old primary is still writable" in promotion
    assert promotion.index("    _fence_old_primary()") < promotion.index(
        'SELECT pg_promote(true, 30)'
    )
    assert "iptables" in cross_host
    assert "stale_rejected" in cross_host
    assert "matrix:" in workflow
    assert "role: [owner, takeover]" in workflow
    assert "confirm_isolated_test_infrastructure" in workflow
