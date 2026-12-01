# Redundant archive-copy verification

`d2d journal copies verify` performs read-only verification of the paired Evidence and DecisionTrace archive chains registered by an operator. It does not rotate journals, repair archives, prune segments, or delete data.

## Registry format

The registry is UTF-8 JSON with a versioned schema:

```json
{
  "schema_version": 1,
  "minimum_verified_copies": 2,
  "require_distinct_devices": true,
  "require_distinct_failure_domains": true,
  "copies": [
    {
      "copy_id": "primary",
      "archive_root": "/srv/d2d/archive",
      "failure_domain": "host-a-local-disk",
      "placement_claim": "primary"
    },
    {
      "copy_id": "secondary",
      "archive_root": "/mnt/backup/d2d-archive",
      "failure_domain": "host-b-backup",
      "placement_claim": "offsite_attested",
      "placement_attestation": "Operator ticket OPS-123 confirms host B and its storage boundary"
    }
  ]
}
```

Each copy root contains the paired archive layout produced by the journal backup/rotation tooling (the `evidence/` and `traces/` trees). Copy IDs must be unique and stable. Exactly one copy is marked `primary`; all other placement claims are `local` or `offsite_attested`.

The default policy requires distinct filesystem devices and distinct declared failure domains. A second directory on the same device is not an independent copy. Setting `require_distinct_devices` to false is an explicit operator exception; it does not make the copies independently durable. Failure-domain names and placement attestations are operator declarations, not facts the program can independently establish. An `offsite_attested` claim therefore remains an attested placement, not an independently proven off-site guarantee.

## Run verification

```sh
d2d journal copies verify \
  --registry /etc/d2d/archive-copies.json \
  --evidence-dir /var/lib/d2d/archive-copy-verification
```

Use absolute paths. The registry, archive roots, archive contents, and evidence directory must be real non-symlink paths and must not be group/other writable on POSIX systems. The evidence directory must be outside every archive root. The command fails closed for missing, incomplete, unsafe, corrupt, inconsistent, or unreadable copies.

The verifier runs the existing paired-journal chain verifier against each copy and requires matching segment inventories and digests across copies. It publishes a new immutable JSON evidence record with the registry digest, copy identity, declared failure domain and placement, per-segment manifest/artifact digests and sequence ranges, UTC verification time, and verifier version. Evidence publication uses a temporary file, fsync, no-overwrite link, and directory fsync.

Verification evidence does not establish that a remote host, storage account, or operator attestation is truthful. It records what was verified and what the operator declared. A successful result does not authorize retention or deletion.

## Safety boundary

- This command is read-only with respect to archive copies.
- No journal rows, manifests, checkpoints, or archive artifacts are modified.
- It does not implement retention policy, deletion-intent approval, or deletion recovery; those remain in issue #149.
- Do not enable retention or deletion until this verification contract and the separate retention state machine are accepted and tested.
- Do not claim off-site durability from path count, distinct directories, or an operator-provided label alone.
