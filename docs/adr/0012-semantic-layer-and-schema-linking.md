# 0012. YAML semantic layer and LLM schema linking

- Status: Approved
- Date: 2026-12-04

## Context

F1, F2, open questions 5 and 6.

## Options considered

1. **Generated YAML plus a hand-edited override file; LLM-based table selection with foreign-key expansion and full-schema fallback.**
2. **Hand-written only.** Heavy, and tempting to tune to the benchmark.
3. **SQL views or Python definitions.** Tied to database objects, or code where data suffices.
4. **Embedding retrieval.** Needs a vector store, a v1 non-goal.
5. **Lexical matching.** No model call, but brittle with synonyms.

## Decision

Option 1. The table list is also the allowlist scope. A source whose files do not match the database is disabled; new tables are not queryable until added.

## Consequences

- Regeneration never loses hand edits.
- Linking costs an extra model call; its value is measured by ablation.
- Very large schemas may not fit; retrieval is the intended v2 answer behind the context boundary.
