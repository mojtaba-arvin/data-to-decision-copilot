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

Decision claims distinguish evidence-backed statements from explicit assumptions:

- A claim with kind `assumption` has no evidence IDs. It is not presented as a verified fact.
- Every fact, inference, or recommendation claim must reference at least one evidence ID.
- The union of non-assumption claim evidence IDs must still exactly match the decision and trace evidence bindings.
- Decision constraints are bounded, immutable inputs included in the trace digest. Existing serialized traces without the additive constraints field retain their original digest representation.

Human review is an append-only event stream separate from the immutable DecisionTrace:

- Review events bind the trace ID, tenant ID, host-authenticated reviewer ID, status, timestamp, optional bounded comment, and re-evaluation conditions.
- The review journal is initialized for one tenant ID, persists that scope in its metadata, rejects cross-tenant appends/reopens, and is stored in the same SQLite database file as the DecisionTrace journal so existing trace backup/restore captures review history. It maintains a SHA-256 hash chain with append-only database guards and full-chain verification.
- The host review entry point accepts an authenticated session, rejects inactive/expired sessions and non-administrator roles, and derives reviewer and tenant identity from that session. Callers cannot supply or override reviewer identity.
- Supported outcomes are `approved`, `rejected`, `needs_changes`, and `withdrawn`. A review event never edits or re-signs the original trace.
- Review status is advisory workflow metadata. It does not execute source-system writes, approve purchases, or authorize autonomous actions.

The review store does not authenticate users itself. Its caller must be the authenticated host boundary and must provide the trace store already scoped to the session's tenant.
