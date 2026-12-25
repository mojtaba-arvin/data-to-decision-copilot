# Competitive Landscape

## Purpose and limits

This is a directional view of adjacent product categories, not an exhaustive feature audit, vendor ranking, benchmark, or claim of superiority. The products below overlap with parts of analytics exploration and AI-assisted business intelligence, but they are not exact substitutes for an embeddable Python analytics engine.

## Adjacent products

| Product | Public category and overlap | Product distinction to preserve | First-party reference |
|---|---|---|---|
| ThoughtSpot | Search-driven analytics and AI-assisted exploration of business data. | Data-to-Decision Copilot emphasizes an embeddable Python Engine, bounded read-only execution, verifiable evidence, and decision-trace contracts. | [ThoughtSpot](https://www.thoughtspot.com/) |
| Sigma | Cloud analytics and spreadsheet-like exploration over governed data. | Data-to-Decision Copilot is an engine and integration surface, not a hosted analytics workspace or spreadsheet-oriented BI environment. | [Sigma](https://www.sigmacomputing.com/) |
| Power BI Copilot | Natural-language assistance within the Power BI analytics ecosystem. | Data-to-Decision Copilot focuses on reusable Python integration, explicit execution bounds, source-linked evidence, and host-controlled decision authority. | [Power BI](https://www.microsoft.com/en-us/power-platform/products/power-bi) |

## Positioning implications

The clearest distinction is the product boundary rather than a feature checklist:

- The Engine is designed to be embedded in Python applications and used through optional host interfaces.
- Analytical execution is bounded and read-only; it is not an unrestricted natural-language SQL endpoint.
- Results are expected to retain verifiable query, schema, and evidence context.
- Decision traces preserve assumptions and review context without claiming autonomous approval.
- Self-hosted operation and host-owned trust boundaries are central product concerns.

These distinctions should be evaluated against real user workflows. They do not establish that the product matches every competitor feature or outperforms any listed product.

## Research follow-up

Revisit this landscape when target users and priority workflows are better understood. Compare concrete tasks such as data onboarding, metric definition, evidence inspection, query abstention, trace review, and embedding effort. Use current first-party documentation for any future feature-level comparison; product capabilities and packaging can change.
