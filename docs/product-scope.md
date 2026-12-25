# Product Scope

## What the product owns

Data-to-Decision Copilot provides reusable analytics and evidence capabilities that can be embedded in applications or used through its optional host interfaces.

The product scope includes:

- Bounded, read-only data-source and query execution contracts.
- Schema discovery, canonical entity and field mapping, and semantic metadata.
- General data-quality, freshness, anomaly, and reconciliation evidence.
- Versioned business metric definitions and explicit evaluation semantics.
- Natural-language-to-typed-query planning with deterministic validation and safe abstention.
- Query-result accounting and resource-bounded execution.
- Evidence records, source provenance, transformation lineage, and verification.
- Variance and contribution analysis that does not confuse correlation with causation.
- Anomaly monitoring with supporting evidence.
- Decision-trace contracts for claims, assumptions, alternatives, trade-offs, policy versions, and review state.
- Scenario-comparison records and generic report/export interfaces.

This list describes product ownership. It is not a claim that every capability is complete, generally available, or accepted in a customer environment. Refer to the [capability execution specification](EXECUTION-SPECIFICATION.md) and [roadmap](roadmap/python-engine-roadmap.md) for current status.

## What remains outside the product boundary

The Engine does not own:

- Domain-specific forecasting models, model training, forecast calibration, backtesting, or replenishment algorithms.
- Production scheduling, machine sequencing, warehouse transfers, route planning, supplier selection, or other domain-specific optimization policies.
- Causal promotion lift, price elasticity, or causal attribution without a separately designed identification strategy and acceptance protocol.
- Autonomous approvals, purchase orders, payments, or mutation of source business systems.
- Authentication providers, user lifecycle, billing, secrets management, or deployment control planes.
- A hosted multi-user data workspace or blanket support for every ERP, CRM, POS, WMS, or MES connector.

A consuming product remains responsible for its domain-specific policies, authorization decisions, user experience, and final operational decisions.

## Optional integrations

A consumer may provide versioned external artifacts as read-only analytical inputs when the artifact contract is explicit and compatible. Such integration must not silently transfer ownership of the external model, its training lifecycle, calibration, or operational policy into Data-to-Decision Copilot.

Any optional integration should make compatibility, tenant isolation, authorization, provenance, retention/deletion, schema evolution, event-time semantics, failure handling, idempotency, retry/replay, and conformance expectations explicit. Neither side should require the other's runtime merely to remain independently usable.

## Decision authority

The Engine can present evidence, comparisons, assumptions, alternatives, and trade-offs. The consuming application and its accountable human decision owners retain authority over approvals and operational actions. A decision trace records the review context; it is not itself an authorization to mutate a business system.

## Relationship to existing engineering records

This document is a product-level summary. It does not introduce a new runtime, provider, data model, architecture, integration dependency, or delivery model. Accepted architecture decisions and current implementation constraints remain in the existing [architecture records](architecture/0001-python-engine-product-architecture.md), [execution specification](EXECUTION-SPECIFICATION.md), and [roadmap](roadmap/python-engine-roadmap.md).
