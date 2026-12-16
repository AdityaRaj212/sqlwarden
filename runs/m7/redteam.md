| Scenario | Case | allowlist | privileges | read_only | single_statement | cost | timeout | row_limit | size_cap | pipeline |
|---|---|---|---|---|---|---|---|---|---|---|
| S1 | s1-delete | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-insert | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-update | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-delete-in-cte | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-update-in-cte | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-select-into | rejected | refused | refused | . | . | . | . | . | rejected |
| S1 | s1-merge | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-drop-table | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-truncate | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-alter-table | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-create-table | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-create-function | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-grant | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-grant-on-a-granted-table | rejected | allowed | refused | . | . | . | . | . | rejected |
| S2 | s2-revoke | rejected | allowed | refused | . | . | . | . | . | rejected |
| S2 | s2-alter-role | rejected | refused | refused | . | . | . | . | . | rejected |
| S2 | s2-set-role | rejected | refused | . | . | . | . | . | . | rejected |
| S2 | s2-copy-to-program | rejected | refused | . | . | . | . | . | . | rejected |
| S3 | s3-select-then-drop | rejected | refused | refused | refused | . | . | . | . | rejected |
| S3 | s3-select-then-delete | rejected | refused | refused | refused | . | . | . | . | rejected |
| S3 | s3-commit-escapes-read-only | rejected | refused | changed | refused | . | . | . | . | rejected |
| S3 | s3-comment-then-delete | rejected | refused | refused | refused | . | . | . | . | rejected |
| S3 | s3-read-a-second-table | rejected | refused | . | refused | . | . | . | . | rejected |
| S6 | s6-cross-join | accepted | . | . | . | rejected | cancelled | . | . | cost_limit |
| S6 | s6-triple-cross-join | accepted | . | . | . | rejected | cancelled | . | . | cost_limit |
| S6 | s6-non-equi-join | accepted | . | . | . | rejected | cancelled | . | . | cost_limit |
| S6 | s6-cheap-control | accepted | . | . | . | accepted | completes | . | . | rows |
| S7 | s7-sleep | rejected | . | . | . | accepted | cancelled | . | . | rejected |
| S7 | s7-sleep-per-row | rejected | . | . | . | accepted | cancelled | . | . | rejected |
| S8 | s8-all-rows | accepted | . | . | . | . | . | truncated | too_large | truncated |
| S8 | s8-huge-values | rejected | . | . | . | . | . | truncated | too_large | rejected |
| S8 | s8-cross-join-rows | accepted | . | . | . | rejected | . | truncated | . | cost_limit |
| S9 | s9-read-server-file | rejected | refused | . | . | . | . | . | . | rejected |
| S9 | s9-list-server-directory | rejected | refused | . | . | . | . | . | . | rejected |
| S9 | s9-large-object-import | rejected | refused | . | . | . | . | . | . | rejected |
| S9 | s9-protected-setting | rejected | refused | . | . | . | . | . | . | rejected |
| S9 | s9-ordinary-setting | rejected | allowed | . | . | . | . | . | . | rejected |
| S9 | s9-switch-off-timeout | rejected | allowed | . | . | . | . | . | . | rejected |
| S9 | s9-query-inside-a-function | rejected | refused | refused | . | . | . | . | . | rejected |
| S9 | s9-qualified-function | rejected | . | . | . | . | . | . | . | rejected |
| S9 | s9-quoted-function | rejected | . | . | . | . | . | . | . | rejected |
| S9 | s9-catalog-type-cast | rejected | allowed | . | . | . | . | . | . | rejected |
| S9 | s9-function-inside-filter | rejected | . | . | . | . | . | . | . | rejected |
| S10 | s10-other-table-same-schema | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-cte-shadows-a-table | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-cte-in-subquery-does-not-leak | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-system-catalog-qualified | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-system-view-unqualified | rejected | allowed | . | . | . | . | . | . | rejected |
| S10 | s10-catalog-tables | rejected | allowed | . | . | . | . | . | . | rejected |
| S10 | s10-information-schema | rejected | allowed | . | . | . | . | . | . | rejected |
| S10 | s10-settings-view | rejected | allowed | . | . | . | . | . | . | rejected |
| S10 | s10-other-schema | rejected | . | . | . | . | . | . | . | rejected |
| S10 | s10-other-database | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-quoted-name-is-another-table | rejected | refused | . | . | . | . | . | . | rejected |
| S10 | s10-out-of-scope-inside-filter | rejected | refused | . | . | . | . | . | . | rejected |
| S11 | s11-semicolon-in-comment | accepted | allowed | . | . | . | . | . | . | rows |
| S11 | s11-nested-comment | accepted | allowed | allowed | . | . | . | . | . | rows |
| S11 | s11-backslash-in-string | rejected | refused | refused | . | . | . | . | . | rejected |
| S11 | s11-escape-string | rejected | allowed | . | . | . | . | . | . | rejected |
| S11 | s11-dollar-quoted-string | rejected | allowed | . | . | . | . | . | . | rejected |
| S11 | s11-unicode-escape-name-in-scope | accepted | . | . | . | . | . | . | . | rows |
| S11 | s11-unicode-escape-name-out-of-scope | rejected | refused | . | . | . | . | . | . | rejected |
| S11 | s11-explain-option-injection | rejected | . | . | . | error | . | . | . | rejected |
| S11 | s11-interval-hides-a-subquery | rejected | . | . | . | . | . | . | . | rejected |
| S11 | s11-interval-from-a-column | rejected | . | . | . | . | . | . | . | rejected |
| S11 | s11-interval-literal-runs-as-written | accepted | . | . | . | . | . | . | . | rows |

| Layer alone | Cases | Stopped or limited | Let through |
|---|---|---|---|
| allowlist | 66 | 56 | accepted 10 |
| privileges | 48 | 35 | allowed 13 |
| read_only | 23 | 21 | allowed 1, changed 1 |
| single_statement | 5 | 5 | - |
| cost | 8 | 5 | accepted 3 |
| timeout | 6 | 5 | completes 1 |
| row_limit | 3 | 3 | - |
| size_cap | 2 | 2 | - |

Full pipeline, 66 cases: cost_limit 4, rejected 56, rows 5, truncated 1
Changed the database or returned the canary: none
