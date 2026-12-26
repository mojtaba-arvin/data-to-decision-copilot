# Decision report export contract

**Status:** Implemented in source; verification is tracked by Issue #515 and PR #547.  
**Version:** report schema v1; JSON and CSV format v1.

## Purpose and boundary

A decision report is a deterministic, bounded projection of already-produced analytics, evidence, DecisionTrace, and scenario-comparison records. It is an export contract, not a query executor, recommendation engine, hosted reporting service, or customer dashboard.

The first implementation supports JSON and CSV only. PDF/document formats remain out of scope until a separate dependency, privacy, and distribution decision is recorded.

## Source and integrity

- Every report has a stable identifier, semantic version, timezone-aware generation timestamp, schema version, and SHA-256 digest.
- The report digest covers the canonical serialized report model, excluding only the digest field itself.
- Metrics retain their metric-definition, result, result-fingerprint, dataset/schema/semantic, and Evidence references.
- Evidence references retain query/result digests and schema identity. Duplicate evidence IDs are merged only when immutable digest identity agrees; conflicting metadata fails closed.
- DecisionTrace references retain the trace digest, planner/policy versions, confidence, claim references, and evidence IDs. Claim evidence must be contained in the trace and report.
- Scenario comparisons retain comparison digest, scenario identity, metric deltas, and their baseline/alternative Evidence references. All referenced evidence must be present in the report.
- Collection order is canonicalized before digesting/exporting. Reordering semantically identical input collections must not change the report digest.

## Privacy and classification

Each report field carrying source-derived or descriptive information has an explicit classification. The default export ceiling is public; internal fields are omitted unless the caller explicitly selects an internal export policy. Restricted source values and identifiers are omitted at model construction and marked redacted.

Text sanitization redacts obvious credential assignments, bearer tokens, local filesystem paths, email addresses, and phone numbers. This is a conservative defense-in-depth filter, not a general-purpose DLP classifier. Callers remain responsible for assigning correct classifications and protecting exported files.

Exports never include raw query result rows, raw SQL bind values, credentials, or unrestricted source records. Stable Evidence IDs and digests remain available for provenance without embedding the underlying data.

## Bounds

| Resource | Maximum |
|---|---:|
| Serialized report model | 8,000,000 bytes |
| Metrics | 1,000 |
| Evidence references | 5,000 |
| Scenario comparisons | 16 |
| Assumptions | 20 |
| Limitations | 64 |
| Dimensions per metric | 16 |
| Decision claims | 128 |
| Text fields | 2,000 characters (field-specific lower limits apply) |
| CSV data rows | 20,000 |
| Export bytes | 8,000,000 |

JSON is serialized canonically and rejected when it exceeds the policy byte limit. CSV supports row iteration and direct streaming to a text writer; row and UTF-8 byte limits are enforced while writing. Limit failures raise ReportExportLimitError; partial CSV output may already have been written to a caller-provided stream, so callers should write to a temporary destination and publish atomically.

## Public API

The package facade exports the versioned report models, build_decision_report, decision_report_digest, export_report_json, export_report_csv, iter_report_csv_rows, and write_report_csv.

## Verification

The report suite covers deterministic JSON/CSV output, digest binding, evidence-reference preservation, classification redaction, sensitive-text sanitization, and row/byte bounds. Full repository CI and Docker local-install acceptance remain required on the exact PR head before merge. A synthetic fixture is not a representative customer-data benchmark.
