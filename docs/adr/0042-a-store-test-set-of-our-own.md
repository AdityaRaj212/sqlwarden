# 0042. A store test set of our own, frozen before it is used

- Status: Accepted (2026-12-22)
- Date: 2026-12-22

## Context

Every version 2 addition was measured on BIRD Mini-Dev, and none made a measurable difference ([verification](../verification.md#run-d)). BIRD is a weak test for these additions in particular:

- version 1 is already handed each question's hint, so knowledge search can at best match it;
- it has no business terms of the kind a company defines, such as "active customer";
- a 2026 audit flagged annotation errors in 52.8% of an earlier Mini-Dev release, and its answer key accepts one reading of each question;
- its databases were seen throughout development, and its semantic files come from BIRD's own description files, not from `sqlwarden init`.

The owner asked on 2026-12-22 for a second, generic test set: a small online store, about 100 questions, not tuned to how sqlwarden works.

## Options considered

1. **BIRD only.** No new work, but the doubt stays.
2. **Another public benchmark**, such as Spider 2.0. Its databases are far larger than the 5-day plan allows, and the same audit flagged 62.8% to 66.1% of its examples.
3. **A store test set written for this project.** Small and generic, with a few business terms. The risk: whoever writes it knows sqlwarden.

## Decision

Option 3, with rules that keep it from being tuned to sqlwarden:

- **The data** is a generic online store (9 tables) made by `scripts/store_setup.py` from a fixed seed with Python's standard library, so anyone gets the same rows. It is messy in common ways: missing values, cancelled and returned orders, split and refunded payments, and prices that changed after an order. The store is fictional; no real company's name or data is used.
- **The semantic files** come from `sqlwarden init`, as for any user's database, plus the table and column comments in the database. They are not edited by hand.
- **The questions** are written as a business user would ask them, without hints, and without reading sqlwarden's prompts. Each states what it wants back, in which column order and to what precision, because the scorer compares results exactly (BIRD's rule). About 15 use business terms (such as GMV or "active customer") that a short knowledge file defines, written at the same time.
- **The gold SQL** of every question runs, returns the same rows twice, and is non-empty.
- **The owner reviews** the questions and may rewrite or add any. Then the set is **frozen**: the SHA-256 of the question file and the knowledge file is recorded, and `evaluate.py --dataset store` refuses to run on anything else.
- **It is a test set only.** No prompt, code or setting of version 2 changes because of its results, and its questions are never used for tuning.

**Runs**, each on all 100 questions: version 1's setup (knowledge off, no reviewer), version 2's default (knowledge on, hybrid search), and version 2 with the reviewer on. Compared with [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)'s rule.

## Consequences

- A second opinion on every version 2 claim, from data no part of sqlwarden was developed on.
- Its limits are published with the results: an AI wrote it, so the owner's review and the freeze are the guard against bias; generated data is cleaner than real data; 100 questions show only large differences.
- About 5 hours of work and about $1 of runs, before M12.
