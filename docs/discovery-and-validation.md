# Product Discovery and Validation

## Intended users and jobs

The product is intended for analysts, data engineers, application developers embedding the Engine, and decision owners reviewing analytical evidence. Discovery should establish which of their workflows benefit most from bounded execution and verifiable results.

Representative jobs include:

- Understand an unfamiliar but authorized dataset and its schema.
- Identify data-quality issues before relying on a metric.
- Define a business metric with an explicit unit, grain, and population.
- Ask a question and inspect the resulting typed plan, query, and evidence.
- Understand a variance or anomaly without overstating causation.
- Compare scenarios while keeping assumptions and inputs visible.
- Review a decision trace and determine whether the evidence is sufficient for a human decision.

These are candidate workflows, not claims that a validated customer segment or preferred workflow has been selected.

## Discovery questions

### Users and context

- Which roles initiate analytical questions, maintain data definitions, and approve decisions?
- Which recurring decisions currently require manual data preparation or reconciliation?
- Which tasks are frequent and important enough to justify embedding a reusable Engine?
- What level of technical expertise is available to configure and operate a self-hosted product?

### Data and semantics

- Which source types and file formats are actually used in the target workflows?
- Which entities, dimensions, units, currencies, and time semantics are commonly ambiguous?
- How are metric definitions, reporting populations, and data-quality expectations currently governed?
- What evidence is needed to reproduce a reported number or explain a change?

### Analytical experience

- Which question types are sufficiently well-defined for bounded query planning?
- When should the system ask for clarification, abstain, or return a partial result?
- Which comparisons and contribution analyses are useful without implying causal proof?
- What makes a decision trace understandable and useful to its reviewer?

### Trust and operations

- Which identity, tenant, and authorization boundaries must the host enforce?
- What data-retention, deletion, redaction, backup, and recovery obligations apply?
- Which resource limits and operational signals are needed for safe self-hosting?
- What evidence is required before a deployment can be accepted in a real environment?

## Validation dimensions

Validation should distinguish several independent properties:

1. **Task usefulness:** whether the workflow helps the intended user complete a real analytical task.
2. **Plan correctness:** whether the typed plan matches the declared question and available schema.
3. **Safe abstention:** whether ambiguity, unsupported semantics, or insufficient evidence are rejected before execution.
4. **Evidence completeness:** whether the result retains the required query, schema, provenance, digest, and verification context.
5. **Reproducibility:** whether the same declared inputs and versions can reproduce the relevant result.
6. **Decision clarity:** whether assumptions, alternatives, trade-offs, and review state are understandable without implying approval.
7. **Trust boundaries:** whether read-only access, tenant isolation, privacy, retention, and recovery behavior match the host's obligations.
8. **Language handling:** whether declared English and Persian output contexts are preserved by the relevant deterministic fixtures; script checks alone do not prove semantic translation quality.

The repository's existing specifications and tests define current technical acceptance evidence. User and customer validation remains separate from unit tests, benchmarks, or a successful release.

## Open questions

- Which user roles and workflows should receive the next round of direct validation?
- Which dataset shapes and metric definitions best represent those workflows without exposing customer data?
- What level of explanation and evidence is sufficient for analysts and decision owners?
- Which limitations cause users to abandon a task or distrust a result?
- What deployment and operational constraints are present in the environments where the Engine would be embedded?

This document records discovery questions only. It does not establish a new implementation order, release commitment, architecture decision, or customer acceptance claim.
