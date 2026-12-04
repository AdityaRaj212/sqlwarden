# 0011. Per-data-source model policy and sample values

- Status: Approved
- Date: 2026-12-04

## Context

F16, S14, S15: prompts contain schema, questions and sample values, and some providers may train on them.

## Options considered

1. **Private-by-default model policy; sample values on for all sources, with a `public_only` setting.**
2. **Same policy; samples off for private sources.** Safer, with weaker results until changed.
3. **No samples.** The model has to guess how values are written.
4. **One chain for all data with a warning.** One mistake sends company data to a training tier.

## Decision

Option 1, chosen by the project owner for better results by default. Private sources may use `local` and `no_training` models; `may_train` models need an explicit opt-in. Excluded columns are never sampled, samples are truncated, and the setup command lists sampled columns.

## Consequences

- Real values, possibly personal data, leave the machine for hosted models without a team changing any setting. This must be stated in the onboarding documentation.
- Free tiers that may train on prompts are unavailable to private sources by default.
- `data_use` is declared in configuration and cannot be verified by the software.
