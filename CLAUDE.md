# Engineering conventions

These apply to everyone (human or AI) working in this repository. Personal workflow preferences live in `CLAUDE.local.md`, which is untracked.

## Phased process

Work proceeds in strict phases. Do not start a phase until the owner has approved the previous one. Do not write implementation code before Phase 3.

- **Phase 0, Requirements** (`docs/requirements.md`): goal, functional and non-functional requirements (scale, latency, failure, security), non-goals, open questions. Stop for approval.
- **Phase 1, System design** (`docs/design.md`): context, components, data model, main flows, failure modes, Mermaid diagrams, and the alternatives rejected for each major choice. Stop for approval.
- **Phase 2, ADRs and plan**: ADRs in `docs/adr/` and `docs/plan.md` with milestones, each having tasks, acceptance criteria and a test plan, ordered so something runs end to end early. Stop for approval.
- **Phase 3, Build**, one milestone at a time, following `docs/plan.md`.

## ADR rules

- One ADR per significant decision, in `docs/adr/NNNN-title.md`, using `docs/adr/0000-template.md` (Context, Options considered, Decision, Consequences).
- Number ADRs sequentially.
- Never edit an accepted ADR. Supersede it with a new ADR and update only the old one's status line.
- If a design assumption breaks, stop, say so, and write a new ADR instead of silently changing course.

## Code and tests

- Write tests first or alongside the code, never as an afterthought.
- Make small, focused commits with clear messages.
- Keep the README current; it must never claim a feature that does not exist.

## Technology and dependencies

- Prefer simple, boring technology unless an ADR justifies otherwise.
- Ask before adding any dependency, tool or build file.

## Honesty rules

- Never invent benchmark, accuracy or performance numbers. Report only what the project's scripts measure.
- Documentation must describe the current state accurately: planned work is labeled as planned.
