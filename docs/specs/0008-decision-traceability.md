# Spec 0008: evidence-to-decision traceability

## Scope

Create an immutable, verifiable record that links a user question, planner and policy versions, decision claims, and the exact executed evidence supporting those claims. This phase adds core contracts and deterministic construction/verification; it does not add an LLM planner, API, UI, or automatic actions.

## Trace contract

A decision trace contains:
- the original question and unique trace ID;
- planner and decision-policy version identifiers;
- a timezone-aware creation timestamp;
- the immutable decision contract;
- individually identified claims: evidence-backed claims require evidence IDs, while assumptions are explicitly typed and carry none;
- evidence bindings containing evidence ID, query/result digests, source ID, schema fingerprint, and optional data version;
- a canonical SHA-256 digest over the complete trace payload (excluding the digest field itself).

The union of non-assumption claim evidence references must exactly equal both the decision evidence IDs and trace evidence bindings. A non-assumption claim without evidence, an unreferenced binding, duplicate IDs, or an absent binding fails closed.

## Construction and verification

Construction first verifies the evidence journal, then resolves each decision evidence ID from the journal and captures its provenance. It never accepts model-authored query/result digests or source metadata.

Verification recomputes the trace digest, verifies the complete evidence journal, resolves every evidence binding, and compares all captured provenance fields. Callers may supply current schema fingerprints by source ID and expected planner/policy artifact references; missing or changed fingerprints and planner/policy references are treated as stale and invalidate replay of the selected trace.

## Trust boundaries and limitations

SHA-256 is an integrity checksum, not a signature or proof of who created the trace. The trace is an immutable data contract in application memory/serialized form; this phase does not persist decision traces, sign them, anchor them externally, or protect against a fully compromised process or database. Planner/policy version strings are caller-supplied identifiers and must be tied to immutable deployed artifacts by a future runtime registry. Schema freshness is only checked when the caller supplies current fingerprints. Evidence proves captured query execution metadata, not the semantic truth of a recommendation. Human review remains necessary for consequential decisions.


## Assumptions and review lifecycle (D2D-08)

Decision claims remain evidence-backed: every fact, inference, or recommendation claim references at least one evidence ID, and the union of claim evidence references must exactly match the decision and trace evidence bindings. Planning assumptions are represented separately as bounded `DecisionAssumption` entries; they are not claims and are never presented as verified facts. Decision constraints are recorded alongside those assumptions.

To preserve rollback compatibility with older supported images, assumptions and constraints are stored in an additive, versioned `decision_trace_extensions` table keyed by the immutable trace ID and base trace digest. The legacy `decision_trace_journal.payload` is unchanged and does not contain the new fields. Each extension has its own SHA-256 digest and append-only update/delete guards. Trace verification checks that every trace has exactly one valid extension and that its identity matches the base trace. Opening an older trace database installs the extension schema and backfills empty extensions without rewriting existing trace rows. A separate extension checkpoint allows a rolled-back legacy image to append ordinary trace rows; the next new image opening the database backfills only those post-checkpoint rows, while missing extensions inside the verified checkpoint remain a hard integrity failure.

Human review is a separate append-only event stream in the same SQLite database:

- Review events bind the trace ID, tenant ID, host-authenticated reviewer ID, status, timestamp, optional bounded comment, and re-evaluation conditions.
- The review journal is initialized for one tenant ID, persists that scope in its metadata, rejects cross-tenant appends/reopens, and is stored in the same SQLite database file as the DecisionTrace journal so existing trace backup/restore captures review history. It maintains a SHA-256 hash chain with append-only database guards and full-chain verification.
- The host review entry point accepts an authenticated session, rejects inactive/expired sessions and non-administrator roles, and derives reviewer and tenant identity from that session. Callers cannot supply or override reviewer identity.
- Supported outcomes are `approved`, `rejected`, `needs_changes`, and `withdrawn`. A review event never edits or re-signs the original trace.
- Review status is advisory workflow metadata. It does not execute source-system writes, approve purchases, or authorize autonomous actions.

The review store does not authenticate users itself. Its caller must be the authenticated host boundary and must provide the trace store already scoped to the session's tenant.
