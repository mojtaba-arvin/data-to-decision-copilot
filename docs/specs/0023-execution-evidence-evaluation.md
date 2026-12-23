# Execution Evidence and Language Evaluation — Contract

**Status:** Deterministic qualification contract for Issue #528  
**Scope:** Extend typed-plan evaluation through the bounded read-only query runtime and immutable Evidence journal. No second planner or hosted model is required.

## 1. Evaluation stages

Each golden case binds a stable case ID, question, declared language, expected typed QueryPlan (or expected abstention), source ID, and required Evidence fields.

1. Capture the current source schema snapshot.
2. Ask the configured deterministic fixture planner for a typed plan.
3. For an expected abstention, require a safe planning rejection and prove the Evidence journal record count did not change.
4. For a supported case, compare the actual plan to the exact expected plan before execution.
5. Execute only an exact matching plan through QueryPlanningRuntime, which retains the read-only SQL AST guard and configured row/output/time budgets.
6. Read back the Evidence by its returned ID, validate required fields, verify source/schema binding and the exact plan digest marker, and verify the journal hash chain.
7. Optionally render a deterministic response fixture and measure its requested language script.

An incorrect plan, unexpected plan for an abstention case, missing Evidence, stale fingerprint, digest mismatch, or invalid journal is a failed case and cannot be scored as grounded.

## 2. Evidence completeness

The default Evidence completeness contract requires source ID, schema fingerprint, stored SQL, query digest, result digest, query-plan digest, execution timestamp, row count, columns, and rows. The plan digest is recomputed from canonical typed-plan JSON and must match both the Evidence field and the inert SQL marker. The query digest must match the exact stored SQL, including that marker.

Evidence verification is a separate metric: the append-only Evidence journal must verify and the record count must advance for each expected execution. A valid journal without the expected record is not complete Evidence. A record that exists but fails chain verification is not verified Evidence.

The evaluation report contains case IDs and aggregate outcomes only. It never contains the question text, SQL, result rows, source paths, or rendered response text.

## 3. Abstention and false-answer metrics

- Expected unsupported-language and ambiguous cases must abstain before query execution and must not append Evidence.
- A supported case that is rejected is a false rejection.
- An expected-abstention case that produces a plan is a false answer; that plan is not executed by the evaluator.
- A supported case with a non-matching plan is an incorrect plan; it is not executed.
- Exact-plan accuracy, safe-abstention rate, and false-answer rate are reported independently from Evidence completeness and journal verification.

## 4. English and Persian response-script fixtures

The evaluator accepts an optional deterministic response renderer. English and Persian fixtures verify that the rendered output retains the case's declared language script. The script detector is deliberately conservative: it recognizes Latin-script English and Persian-script output with Persian-specific characters, and rejects mixed or ambiguous script.

This is a script-level preservation check, not semantic language identification, translation-quality scoring, or proof that a natural-language answer is factually correct. The current query runtime returns typed query results, not a natural-language answer. Therefore the metric qualifies a deterministic renderer/adapter fixture; it does not claim that a production LLM response layer exists or is validated. Any future natural-language response layer requires its own semantic language and answer-grounding evaluation.

Unsupported languages and ambiguous questions have no response-language target because they must abstain.

## 5. Offline and privacy constraints

All golden fixtures use synthetic local DuckDB data and SQLite Evidence. No hosted API, customer data, retail dataset, autonomous recommendation, decision approval, or causal claim is introduced. Optional model/provider evaluation remains a separate offline/opt-in lane and cannot supply raw SQL.

The report stores no question, SQL, row values, raw identifiers, credentials, or response text. Evidence remains immutable and hash-chain verified.
