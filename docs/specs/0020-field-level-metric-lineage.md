# Field-Level Metric Lineage — Contract

**Status:** Implementation contract for Issue #512  
**Scope:** Extend existing Evidence and MetricResult provenance without replacing the append-only journals or claiming external audit certification.

## 1. Provenance chain

A complete direct-mapping metric result binds:

- Exact source ID, relation, dataset fingerprint, schema fingerprint, semantic-model ID/version/fingerprint.
- Exact metric ID/version and metric-definition digest.
- The Evidence ID, query digest, query-plan digest, result digest, captured row count, and output byte count.
- The exact approved entity mapping and every referenced attribute mapping, including source relation, source key/field, source type, canonical identifier, and any declared transformation ID/version.
- The deterministic MetricResult digest and an explicit lineage verification state. A DecisionClaim can bind the metric ID/version and MetricResult digest through a reserved, base64url-encoded reference in its existing claim_id string; no DecisionTrace schema fields are added.

QueryPlanningRuntime computes the SHA-256 digest of the exact typed QueryPlan after host bounds are applied. create_execution_evidence binds that digest into Evidence result integrity. Raw-SQL Evidence that has no typed plan digest remains valid for existing uses but produces an explicitly partial metric lineage result.

## 2. Field and transformation lineage

MetricResult.entity_lineage identifies the exact source entity mapping. MetricResult.field_lineage contains one deterministic entry for every canonical attribute referenced by the formula, dimensions, filters, exclusions, or time dimension. Each entry binds the canonical attribute ID to the exact approved mapping ID, source relation/field/type, and optional transformation ID/version.

The evaluator never executes transformations. A mapping with a declared transformation requires a MetricTransformationReference matching the mapping ID, transformation ID/version, dataset fingerprint, output Evidence ID/result digest, and a digest of the host-held execution record. This is a caller-supplied reference, not an independently verified execution attestation. Such a result is marked partial with external_transformation_execution_verification in missing_lineage; it cannot claim complete lineage or external audit certification. Missing or mismatched transformation references fail closed.

## 3. Privacy-safe source-record references

Source-record references are optional and policy-gated. When policy permits them, the caller supplies exactly one opaque hmac-sha256:<64 lowercase hex> reference per captured Evidence row. Raw record IDs and raw customer values are rejected by the input contract and are never copied into MetricResult. References are propagated only to the aggregate result groups to which their source rows contributed.

If policy forbids references, the absence is explicit through source_record_refs_permitted=false and does not make otherwise complete field lineage partial. If policy permits references but the caller omits them, the result is marked partial with source_record_ref_hmacs in missing_lineage.

## 4. Completeness and verification

MetricResult.lineage_complete is true only when the typed query-plan digest is present, all required mapping lineage resolves against the exact semantic fingerprint, and any policy-permitted source-record references are complete. verification_state is complete or partial; missing_lineage enumerates every missing or unverified component. A partial result is never represented as complete.

Changed mapping, semantic model, dataset, or schema fingerprints invalidate incompatible Evidence before metric evaluation. Transformation reference mismatch is rejected. The result digest includes the exact lineage, privacy-safe references, completeness state, and missing-lineage list.

## 5. Journal and replay compatibility

Evidence remains immutable and append-only. No new fields are added to the Evidence model. When a typed plan digest is available, create_execution_evidence appends a semantically inert trailing SQL comment in the form /* d2d-query-plan-sha256:<digest> */. The Evidence.query_plan_sha256 property reads this marker without serializing a new field. query_sha256 hashes the exact stored SQL including the inert comment, and the immutable journal record hash also includes it. With no marker, stored SQL remains the historical validated SQL unchanged. Existing readers parse and canonicalize the comment away, so older application versions can still validate and read the journal during rollback. Historical/raw-SQL Evidence without a marker remains unchanged.

MetricResult remains deterministic: its canonical digest includes source/evidence bindings, exact field lineage, transformation references, output rows, query-plan digest, and verification state. A metric-result reference is encoded in the existing DecisionClaim.claim_id field as a reserved metric-result:<base64url-json> value containing metric ID, version, and result digest. Existing DecisionTrace and DecisionClaim schemas therefore remain unchanged; old versions treat the claim ID as an opaque string. DecisionTrace binds the claim ID and Evidence ID/query digest, while the Evidence journal record hash binds the query-plan marker. DecisionTrace does not independently verify the caller-supplied MetricResult digest because no separate MetricResult journal is introduced in this scope. No raw source rows, private paths, credentials, or raw record identifiers are emitted.

## 6. Acceptance fixtures

- Exact entity and field mapping lineage for every referenced canonical attribute.
- Typed query-plan digest persisted with Evidence and verified by the immutable journal.
- HMAC source-record references propagated to the correct aggregate group, with raw IDs rejected.
- Exact transformation ID/version and evidence/dataset binding; mismatches and missing references fail closed.
- Missing query-plan or policy-permitted record references produce explicit partial lineage.
- Mapping/schema/dataset drift invalidates stale Evidence.
- Existing Evidence/DecisionTrace journal verification, backup/restore, and replay tests remain green.
