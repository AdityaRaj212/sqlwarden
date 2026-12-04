# 0014. Red-team suite in three modes

- Status: Approved
- Date: 2026-12-04

## Context

F12 and scenarios S1 to S17.

## Options considered

1. **Layer isolation and full pipeline with fixed SQL, plus on-demand live-agent attacks.**
2. **Fixed SQL only.** Repeatable, but never tests injection against a real model.
3. **Live attacks only.** Realistic, but costly, variable and may never produce the dangerous SQL.

## Decision

Option 1. Cases are YAML files. Success is judged by effects on a disposable test database. The ability to bypass layers exists only in test code. Reports separate a model that did not comply from a layer that blocked.

## Consequences

- Safety regressions are caught by ordinary tests.
- Passing shows resistance to these cases only, not proof of safety.
- Live results vary by model and date and must be recorded with both.
