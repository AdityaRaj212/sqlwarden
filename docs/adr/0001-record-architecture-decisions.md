# 0001. Record architecture decisions

- Status: Proposed
- Date: 2026-10-31

## Context

sqlwarden involves many decisions that are easy to forget and hard to justify later (safety layer design, schema linking approach, evaluation methodology, technology choices). The project is built in phases, and the reasoning behind each decision needs to remain visible and reviewable.

## Options considered

1. **No formal record.** Decisions live in commit messages and memory. Cheapest, but reasoning is lost and hard to find.
2. **A single design document updated in place.** Easy to read, but history is overwritten and it is unclear when and why something changed.
3. **Architecture Decision Records (ADRs), one file per decision.** Small, numbered, reviewable in version control, and history is preserved.

## Decision

Use ADRs, following the structure in [0000-template.md](0000-template.md): Context, Options considered, Decision, Consequences.

- One ADR per significant decision, in `docs/adr/NNNN-title.md`, numbered sequentially.
- Once an ADR is Accepted it is never edited. A change of direction is a new ADR that supersedes the old one; the old ADR's status line is the only thing updated, to point to its replacement.
- Boring, well-understood technology is the default. Choosing otherwise requires an ADR.

## Consequences

- Reasoning for each major choice is preserved and can be reviewed alongside the code.
- Small overhead per decision. Only significant decisions need an ADR.
- The ADR directory becomes the index of why the system looks the way it does.
