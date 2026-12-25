# Product Overview

## Product intent

Data-to-Decision Copilot is an embeddable, evidence-first Python analytics and decision-support engine. It helps teams turn questions about governed business data into bounded, read-only analytical results that can be inspected, reproduced, and connected to explicit decision traces.

The product is intended to make analytical answers explainable: a reported value should be connected to the query or calculation that produced it, the relevant data and schema context, and the evidence needed to verify the result. When the data, semantics, authorization, or evidence are insufficient, the system should state the limitation rather than invent an answer.

## Intended users

- **Analysts and decision owners** who need to inspect business metrics, comparisons, assumptions, and supporting evidence.
- **Data engineers** who prepare governed datasets, understand schemas, and maintain data-quality expectations.
- **Product and application engineers** who embed the Python Engine or its optional host interfaces into a larger workflow.
- **Reviewers and operators** who need to verify provenance, tenant boundaries, data lifecycle behavior, and operational limitations.

These are intended roles, not claims of customer validation or market adoption.

## Core workflow

1. Bring authorized data into a private, governed catalog.
2. Discover schemas and make relevant entities, fields, units, and time semantics understandable.
3. Evaluate data quality and identify missing, stale, ambiguous, or inconsistent information.
4. Define or select versioned business metrics with explicit units, grain, and evaluation population.
5. Turn a natural-language question into a typed, bounded plan and a validated read-only query.
6. Execute within configured resource limits and retain verifiable evidence and provenance.
7. Compare results, inspect contributions or anomalies, and assemble a decision trace with assumptions, alternatives, trade-offs, and review state.

The workflow describes the product intent. The current implementation, release support matrix, and open capability gates remain defined by the [capability execution specification](EXECUTION-SPECIFICATION.md), [Python Engine roadmap](roadmap/python-engine-roadmap.md), and [first-release scope](support/first-release-scope.md).

## Product principles

- **Evidence before answers:** claims should be traceable to executed queries or recorded deterministic calculations.
- **Bounded access:** analytical execution is read-only and constrained by explicit resource limits.
- **Honest uncertainty:** ambiguity, missing semantics, and insufficient evidence lead to abstention or an explicit limitation.
- **Inspectable semantics:** metric definitions, units, populations, and transformations must be understandable.
- **Human authority:** the product supports decisions; it does not autonomously approve or execute operational actions.
- **Privacy and tenant boundaries:** host identity, authorization, data lifecycle, and tenant isolation remain explicit trust boundaries.
- **Embeddability:** the Python Engine is the product center; CLI, REST, MCP, browser, and Docker interfaces are optional consumers or reference hosts.

## Product boundaries

Data-to-Decision Copilot is not a general-purpose autonomous agent, an unbounded SQL proxy, a hosted multi-user data workspace, a replacement for every BI platform, or a domain-specific forecasting and operational-optimization system. It does not own authentication providers, user lifecycle, billing, or deployment control planes.

Product-level scope and ownership boundaries are summarized in [Product Scope](product-scope.md). Existing architecture and engineering decisions remain in the repository's accepted ADRs and architecture records; this overview does not add or replace those decisions.
