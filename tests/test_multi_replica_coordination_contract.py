from pathlib import Path


def test_multi_replica_fencing_contract_covers_every_durable_mutation() -> None:
    document = Path("docs/operations/fencing-authority-evaluation.md").read_text(
        encoding="utf-8"
    )

    assert "no provider selected" in document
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