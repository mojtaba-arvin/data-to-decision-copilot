-- PostgreSQL-authoritative relational storage schema, versions 1 through 5.
-- This schema is opt-in. The embedded DuckDB + SQLite profile is unchanged.

CREATE TABLE IF NOT EXISTS d2d_schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS d2d_tenant_fence (
    tenant_id TEXT PRIMARY KEY,
    token_version INTEGER NOT NULL CHECK (token_version = 1),
    authority_epoch UUID NOT NULL,
    generation BIGINT NOT NULL CHECK (generation > 0),
    owner_id UUID NOT NULL,
    lease_expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS d2d_tenant_storage_counters (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    stream_name TEXT NOT NULL CHECK (stream_name IN ('evidence', 'decision_trace', 'query_history')),
    next_sequence BIGINT NOT NULL DEFAULT 0 CHECK (next_sequence >= 0),
    PRIMARY KEY (tenant_id, stream_name)
);

CREATE TABLE IF NOT EXISTS d2d_evidence_records (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    evidence_id TEXT NOT NULL,
    payload JSONB NOT NULL,
    record_sha256 TEXT NOT NULL CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    previous_sha256 TEXT,
    entry_sha256 TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, sequence),
    UNIQUE (tenant_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS d2d_decision_trace_records (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    trace_id TEXT NOT NULL,
    payload JSONB NOT NULL,
    record_sha256 TEXT NOT NULL CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    previous_sha256 TEXT,
    entry_sha256 TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, sequence),
    UNIQUE (tenant_id, trace_id)
);

ALTER TABLE d2d_evidence_records ADD COLUMN IF NOT EXISTS previous_sha256 TEXT;
ALTER TABLE d2d_evidence_records ADD COLUMN IF NOT EXISTS entry_sha256 TEXT;
ALTER TABLE d2d_decision_trace_records ADD COLUMN IF NOT EXISTS previous_sha256 TEXT;
ALTER TABLE d2d_decision_trace_records ADD COLUMN IF NOT EXISTS entry_sha256 TEXT;

CREATE TABLE IF NOT EXISTS d2d_query_history_records (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    evidence_id TEXT NOT NULL,
    payload JSONB NOT NULL,
    record_sha256 TEXT NOT NULL CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, sequence)
);

CREATE TABLE IF NOT EXISTS d2d_journal_checkpoints (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    stream_name TEXT NOT NULL CHECK (stream_name IN ('evidence', 'decision_trace')),
    checkpoint_sequence BIGINT NOT NULL CHECK (checkpoint_sequence >= 0),
    checkpoint_sha256 TEXT NOT NULL CHECK (checkpoint_sha256 ~ '^[0-9a-f]{64}$'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, stream_name)
);

CREATE TABLE IF NOT EXISTS d2d_migration_manifests (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    source_sha256 TEXT NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    manifest JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, source_sha256)
);

CREATE INDEX IF NOT EXISTS d2d_query_history_tenant_created_idx
    ON d2d_query_history_records (tenant_id, created_at DESC, sequence DESC);

CREATE TABLE IF NOT EXISTS d2d_artifact_outbox (
    event_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    authority_epoch UUID NOT NULL,
    generation BIGINT NOT NULL CHECK (generation > 0),
    owner_id UUID NOT NULL,
    expected_prior_head TEXT NOT NULL CHECK (expected_prior_head ~ '^[0-9a-f]{64}$'),
    artifact_sha256 TEXT NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    status TEXT NOT NULL CHECK (status IN ('pending', 'published')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    published_at TIMESTAMPTZ
);

CREATE OR REPLACE FUNCTION d2d_reject_immutable_record_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$function$;

DROP TRIGGER IF EXISTS d2d_evidence_no_update_delete ON d2d_evidence_records;
CREATE TRIGGER d2d_evidence_no_update_delete
BEFORE UPDATE OR DELETE ON d2d_evidence_records
FOR EACH ROW EXECUTE FUNCTION d2d_reject_immutable_record_mutation();

DROP TRIGGER IF EXISTS d2d_trace_no_update_delete ON d2d_decision_trace_records;
CREATE TRIGGER d2d_trace_no_update_delete
BEFORE UPDATE OR DELETE ON d2d_decision_trace_records
FOR EACH ROW EXECUTE FUNCTION d2d_reject_immutable_record_mutation();

INSERT INTO d2d_schema_migrations(version)
VALUES (1), (2)
ON CONFLICT (version) DO NOTHING;

-- Version 3: immutable artifact identity, retry state, and authoritative archive heads.
ALTER TABLE d2d_artifact_outbox
    ADD COLUMN IF NOT EXISTS artifact_key TEXT NOT NULL DEFAULT '';
ALTER TABLE d2d_artifact_outbox
    ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0
    CHECK (attempt_count >= 0);
ALTER TABLE d2d_artifact_outbox
    ADD COLUMN IF NOT EXISTS last_error_code TEXT;
ALTER TABLE d2d_artifact_outbox
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp();

ALTER TABLE d2d_artifact_outbox
    DROP CONSTRAINT IF EXISTS d2d_artifact_outbox_status_check;
ALTER TABLE d2d_artifact_outbox
    ADD CONSTRAINT d2d_artifact_outbox_status_check
    CHECK (status IN ('pending', 'published', 'superseded', 'failed'));

CREATE INDEX IF NOT EXISTS d2d_artifact_outbox_pending_idx
    ON d2d_artifact_outbox (tenant_id, created_at)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS d2d_artifact_outbox_artifact_key_idx
    ON d2d_artifact_outbox (tenant_id, artifact_key);

-- Legacy pending intents without an immutable artifact key cannot be guessed.
UPDATE d2d_artifact_outbox
SET status = 'failed',
    last_error_code = 'artifact_key_missing',
    updated_at = clock_timestamp()
WHERE status = 'pending' AND artifact_key = '';

CREATE TABLE IF NOT EXISTS d2d_archive_heads (
    tenant_id TEXT PRIMARY KEY REFERENCES d2d_tenant_fence(tenant_id),
    head_sha256 TEXT NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        CHECK (head_sha256 ~ '^[0-9a-f]{64}$'),
    head_event_id TEXT REFERENCES d2d_artifact_outbox(event_id),
    pending_event_id TEXT REFERENCES d2d_artifact_outbox(event_id),
    pending_artifact_sha256 TEXT CHECK (
        pending_artifact_sha256 IS NULL OR pending_artifact_sha256 ~ '^[0-9a-f]{64}$'
    ),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ((pending_event_id IS NULL) = (pending_artifact_sha256 IS NULL))
);

INSERT INTO d2d_archive_heads (tenant_id)
SELECT tenant_id FROM d2d_tenant_fence
ON CONFLICT (tenant_id) DO NOTHING;

CREATE OR REPLACE FUNCTION d2d_reject_artifact_outbox_identity_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'd2d_artifact_outbox records are retained for reconciliation';
    END IF;
    IF NEW.event_id IS DISTINCT FROM OLD.event_id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.authority_epoch IS DISTINCT FROM OLD.authority_epoch
       OR NEW.generation IS DISTINCT FROM OLD.generation
       OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
       OR NEW.expected_prior_head IS DISTINCT FROM OLD.expected_prior_head
       OR NEW.artifact_sha256 IS DISTINCT FROM OLD.artifact_sha256
       OR NEW.artifact_key IS DISTINCT FROM OLD.artifact_key
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'd2d_artifact_outbox identity fields are immutable';
    END IF;
    IF OLD.status <> 'pending' AND (
        NEW.status IS DISTINCT FROM OLD.status
        OR NEW.attempt_count IS DISTINCT FROM OLD.attempt_count
        OR NEW.last_error_code IS DISTINCT FROM OLD.last_error_code
        OR NEW.updated_at IS DISTINCT FROM OLD.updated_at
        OR NEW.published_at IS DISTINCT FROM OLD.published_at
    ) THEN
        RAISE EXCEPTION 'terminal artifact outbox records are immutable';
    END IF;
    IF NEW.attempt_count < OLD.attempt_count THEN
        RAISE EXCEPTION 'artifact outbox attempt_count cannot decrease';
    END IF;
    IF OLD.published_at IS NOT NULL AND NEW.published_at IS DISTINCT FROM OLD.published_at THEN
        RAISE EXCEPTION 'artifact outbox published_at is immutable once set';
    END IF;
    RETURN NEW;
END;
$function$;

DROP TRIGGER IF EXISTS d2d_artifact_outbox_identity_immutable ON d2d_artifact_outbox;
CREATE TRIGGER d2d_artifact_outbox_identity_immutable
BEFORE UPDATE OR DELETE ON d2d_artifact_outbox
FOR EACH ROW EXECUTE FUNCTION d2d_reject_artifact_outbox_identity_mutation();

INSERT INTO d2d_schema_migrations(version)
VALUES (3)
ON CONFLICT (version) DO NOTHING;

-- Version 4: immutable recovery records and authority-epoch transitions.
CREATE TABLE IF NOT EXISTS d2d_recovery_operations (
    recovery_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    manifest_sha256 TEXT NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    snapshot_sha256 TEXT NOT NULL CHECK (snapshot_sha256 ~ '^[0-9a-f]{64}$'),
    manifest JSONB NOT NULL,
    prior_epoch UUID NOT NULL,
    target_epoch UUID NOT NULL,
    prior_generation BIGINT NOT NULL CHECK (prior_generation > 0),
    target_generation BIGINT NOT NULL CHECK (target_generation > prior_generation),
    target_owner_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS d2d_recovery_operations_tenant_created_idx
    ON d2d_recovery_operations (tenant_id, created_at DESC);

CREATE OR REPLACE FUNCTION d2d_reject_recovery_operation_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    RAISE EXCEPTION 'd2d_recovery_operations are immutable';
END;
$function$;

DROP TRIGGER IF EXISTS d2d_recovery_operations_immutable ON d2d_recovery_operations;
CREATE TRIGGER d2d_recovery_operations_immutable
BEFORE UPDATE OR DELETE ON d2d_recovery_operations
FOR EACH ROW EXECUTE FUNCTION d2d_reject_recovery_operation_mutation();

INSERT INTO d2d_schema_migrations(version)
VALUES (4)
ON CONFLICT (version) DO NOTHING;


-- Version 5: durable idempotency identities for ambiguous commit retries.
CREATE TABLE IF NOT EXISTS d2d_write_idempotency (
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    stream_name TEXT NOT NULL CHECK (stream_name IN ('evidence', 'decision_trace', 'query_history')),
    record_id TEXT NOT NULL,
    record_sha256 TEXT NOT NULL CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, stream_name, record_id)
);

CREATE OR REPLACE FUNCTION d2d_reject_write_idempotency_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    RAISE EXCEPTION 'd2d_write_idempotency records are immutable';
END;
$function$;

DROP TRIGGER IF EXISTS d2d_write_idempotency_immutable ON d2d_write_idempotency;
CREATE TRIGGER d2d_write_idempotency_immutable
BEFORE UPDATE OR DELETE ON d2d_write_idempotency
FOR EACH ROW EXECUTE FUNCTION d2d_reject_write_idempotency_mutation();

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM d2d_schema_migrations WHERE version = 5
    ) THEN
        IF EXISTS (
            SELECT tenant_id, evidence_id, payload->>'created_at'
            FROM d2d_query_history_records
            GROUP BY tenant_id, evidence_id, payload->>'created_at'
            HAVING COUNT(DISTINCT record_sha256) > 1
        ) THEN
            RAISE EXCEPTION 'query-history contains conflicting payloads for one source identity';
        END IF;

        INSERT INTO d2d_write_idempotency (
            tenant_id, stream_name, record_id, record_sha256, sequence
        )
        SELECT tenant_id, 'evidence', evidence_id, record_sha256, sequence
        FROM d2d_evidence_records
        UNION ALL
        SELECT tenant_id, 'decision_trace', trace_id, record_sha256, sequence
        FROM d2d_decision_trace_records
        UNION ALL
        SELECT tenant_id, 'query_history',
            length(evidence_id)::text || ':' || evidence_id || ':' ||
                (payload->>'created_at'),
            record_sha256, sequence
        FROM (
            SELECT DISTINCT ON (
                tenant_id, evidence_id, payload->>'created_at'
            )
                tenant_id, evidence_id, payload, record_sha256, sequence
            FROM d2d_query_history_records
            ORDER BY tenant_id, evidence_id, payload->>'created_at', sequence
        ) AS retained_history
        ON CONFLICT (tenant_id, stream_name, record_id) DO NOTHING;

        INSERT INTO d2d_schema_migrations(version)
        VALUES (5)
        ON CONFLICT (version) DO NOTHING;
    END IF;
END;
$migration$;


-- Version 6: one fenced reservation and authoritative checkpoint pair for journal rotation.
CREATE TABLE IF NOT EXISTS d2d_paired_rotation_intents (
    rotation_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES d2d_tenant_fence(tenant_id),
    authority_epoch UUID NOT NULL,
    generation BIGINT NOT NULL CHECK (generation > 0),
    owner_id UUID NOT NULL,
    expected_prior_head_sha256 TEXT NOT NULL CHECK (expected_prior_head_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_prior_sequence BIGINT NOT NULL CHECK (evidence_prior_sequence >= 0),
    evidence_prior_sha256 TEXT NOT NULL CHECK (evidence_prior_sha256 ~ '^[0-9a-f]{64}$'),
    trace_prior_sequence BIGINT NOT NULL CHECK (trace_prior_sequence >= 0),
    trace_prior_sha256 TEXT NOT NULL CHECK (trace_prior_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_target_sequence BIGINT NOT NULL CHECK (evidence_target_sequence >= evidence_prior_sequence),
    evidence_target_sha256 TEXT NOT NULL CHECK (evidence_target_sha256 ~ '^[0-9a-f]{64}$'),
    trace_target_sequence BIGINT NOT NULL CHECK (trace_target_sequence >= trace_prior_sequence),
    trace_target_sha256 TEXT NOT NULL CHECK (trace_target_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_artifact_sha256 TEXT NOT NULL CHECK (evidence_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_artifact_key TEXT NOT NULL,
    trace_artifact_sha256 TEXT NOT NULL CHECK (trace_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    trace_artifact_key TEXT NOT NULL,
    pair_manifest_sha256 TEXT NOT NULL CHECK (pair_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    status TEXT NOT NULL CHECK (status IN ('pending', 'published', 'failed', 'superseded')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    published_at TIMESTAMPTZ,
    CHECK (evidence_artifact_key <> trace_artifact_key),
    UNIQUE (tenant_id, evidence_artifact_key),
    UNIQUE (tenant_id, trace_artifact_key)
);

CREATE INDEX IF NOT EXISTS d2d_paired_rotation_pending_idx
    ON d2d_paired_rotation_intents (tenant_id, created_at)
    WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS d2d_paired_rotation_heads (
    tenant_id TEXT PRIMARY KEY REFERENCES d2d_tenant_fence(tenant_id),
    paired_head_sha256 TEXT NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        CHECK (paired_head_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_checkpoint_sequence BIGINT NOT NULL DEFAULT 0 CHECK (evidence_checkpoint_sequence >= 0),
    evidence_checkpoint_sha256 TEXT NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        CHECK (evidence_checkpoint_sha256 ~ '^[0-9a-f]{64}$'),
    trace_checkpoint_sequence BIGINT NOT NULL DEFAULT 0 CHECK (trace_checkpoint_sequence >= 0),
    trace_checkpoint_sha256 TEXT NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        CHECK (trace_checkpoint_sha256 ~ '^[0-9a-f]{64}$'),
    last_rotation_id TEXT REFERENCES d2d_paired_rotation_intents(rotation_id),
    pending_rotation_id TEXT REFERENCES d2d_paired_rotation_intents(rotation_id),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ((pending_rotation_id IS NULL) OR (last_rotation_id IS NULL OR pending_rotation_id <> last_rotation_id))
);

CREATE OR REPLACE FUNCTION d2d_reject_paired_rotation_intent_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'paired rotation intents are retained for reconciliation';
    END IF;
    IF NEW.rotation_id IS DISTINCT FROM OLD.rotation_id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.authority_epoch IS DISTINCT FROM OLD.authority_epoch
       OR NEW.generation IS DISTINCT FROM OLD.generation
       OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
       OR NEW.expected_prior_head_sha256 IS DISTINCT FROM OLD.expected_prior_head_sha256
       OR NEW.evidence_prior_sequence IS DISTINCT FROM OLD.evidence_prior_sequence
       OR NEW.evidence_prior_sha256 IS DISTINCT FROM OLD.evidence_prior_sha256
       OR NEW.trace_prior_sequence IS DISTINCT FROM OLD.trace_prior_sequence
       OR NEW.trace_prior_sha256 IS DISTINCT FROM OLD.trace_prior_sha256
       OR NEW.evidence_target_sequence IS DISTINCT FROM OLD.evidence_target_sequence
       OR NEW.evidence_target_sha256 IS DISTINCT FROM OLD.evidence_target_sha256
       OR NEW.trace_target_sequence IS DISTINCT FROM OLD.trace_target_sequence
       OR NEW.trace_target_sha256 IS DISTINCT FROM OLD.trace_target_sha256
       OR NEW.evidence_artifact_sha256 IS DISTINCT FROM OLD.evidence_artifact_sha256
       OR NEW.evidence_artifact_key IS DISTINCT FROM OLD.evidence_artifact_key
       OR NEW.trace_artifact_sha256 IS DISTINCT FROM OLD.trace_artifact_sha256
       OR NEW.trace_artifact_key IS DISTINCT FROM OLD.trace_artifact_key
       OR NEW.pair_manifest_sha256 IS DISTINCT FROM OLD.pair_manifest_sha256
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'paired rotation intent identity fields are immutable';
    END IF;
    IF OLD.status <> 'pending' AND (
        NEW.status IS DISTINCT FROM OLD.status
        OR NEW.attempt_count IS DISTINCT FROM OLD.attempt_count
        OR NEW.last_error_code IS DISTINCT FROM OLD.last_error_code
        OR NEW.updated_at IS DISTINCT FROM OLD.updated_at
        OR NEW.published_at IS DISTINCT FROM OLD.published_at
    ) THEN
        RAISE EXCEPTION 'terminal paired rotation intents are immutable';
    END IF;
    IF NEW.attempt_count < OLD.attempt_count THEN
        RAISE EXCEPTION 'paired rotation attempt_count cannot decrease';
    END IF;
    IF OLD.published_at IS NOT NULL AND NEW.published_at IS DISTINCT FROM OLD.published_at THEN
        RAISE EXCEPTION 'paired rotation published_at is immutable once set';
    END IF;
    RETURN NEW;
END;
$function$;

DROP TRIGGER IF EXISTS d2d_paired_rotation_intent_immutable ON d2d_paired_rotation_intents;
CREATE TRIGGER d2d_paired_rotation_intent_immutable
BEFORE UPDATE OR DELETE ON d2d_paired_rotation_intents
FOR EACH ROW EXECUTE FUNCTION d2d_reject_paired_rotation_intent_mutation();

INSERT INTO d2d_paired_rotation_heads (tenant_id)
SELECT tenant_id FROM d2d_tenant_fence
ON CONFLICT (tenant_id) DO NOTHING;

INSERT INTO d2d_schema_migrations(version)
VALUES (6)
ON CONFLICT (version) DO NOTHING;
