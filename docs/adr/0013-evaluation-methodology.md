# 0013. Evaluate on BIRD Mini-Dev PostgreSQL

- Status: Approved
- Date: 2026-12-04

## Context

F11, F13 and the honesty requirements.

## Options considered

1. **Mini-Dev PostgreSQL with execution accuracy, a fixed tuning/held-out split and ablations.**
2. **Port the full dev set.** Larger, but conversion errors would distort scores.
3. **Tune and report on the same questions.** Simpler, but results would overstate quality.

## Decision

Option 1.

- Pin the dataset revision. Fix the split, stratified by database and difficulty, with a recorded seed, before any tuning.
- Baseline: raw schema, question and evidence, one call. Agent runs use the same pinned model and safety pipeline. The fallback chain is measured separately.
- The scorer must match the official evaluation's semantics.
- Report held-out and full-set results separately, only from harness output.

## Consequences

- Comparable only with Mini-Dev PostgreSQL results on the same revision.
- A small held-out set means small differences may be noise; runs are repeated where cost allows.
- Free-tier rate limits may make full runs slow; paid runs need a budget agreed beforehand.
- Dataset files are not committed, and license duties are checked before committing derived files.
