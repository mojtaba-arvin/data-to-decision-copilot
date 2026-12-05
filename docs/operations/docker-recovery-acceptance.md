# Docker recovery acceptance

The Docker local-install workflow exercises a stopped, single-tenant runtime.
It creates a full recovery bundle containing the catalog, Evidence journal,
DecisionTrace journal, and query history; restores the bundle to a fresh
directory; verifies every artifact and journal head; and executes a query with
the public Engine against the restored files.

The workflow publishes `recovery-acceptance.json` and
`recovery-acceptance.log` with each Docker acceptance run.

## Measurements

- `backup_duration_ms`: measured duration of the full runtime backup command.
- `restore_to_engine_ready_ms`: measured duration from restore start until the
  restored Engine completes its query and verifies the Evidence and
  DecisionTrace journals. This is the measured RTO for this controlled
  Docker scenario, not a production SLA.
- `observed_rpo_lost_records`: zero only when the restored Evidence,
  DecisionTrace, and query-history record counts and the Evidence/DecisionTrace
  journal heads exactly match the backup report.
- `verified_artifacts`: must equal four.

The service is stopped before the drill and the source is not mutated during
the backup/restore interval. The measured data-loss boundary therefore applies
to this controlled quiesced fixture. It must not be extrapolated to a live
deployment with concurrent writes or to a customer RPO commitment.

The Docker workflow also fails if an artifact is missing or corrupt, a journal
head changes, restore publication fails, or the restored Engine cannot execute
and verify its query. This is the repository's completion evidence; no customer
approval or production deployment is needed.
