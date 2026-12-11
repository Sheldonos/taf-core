# Increment 3: operator-reported audit runs

TAF tracks a finite audit and its recorded gates. It does not inspect source, execute tests, make product decisions, assess evidence freshness, or compute readiness. A final Go, Go With Conditions, or No-Go is an operator's recorded recommendation, not a TAF-computed verdict.

An active scope and an existing baseline are required to start. The run pins their exact revisions. A material scope change requires a new run; `--continues RUN-001` links it to an earlier run. An initialized default scope is draft: update it with an objective, `purpose_kind` (`discovery` or `use_case_assessment`), and target environments, then transition it to `active` before starting.

```sh
taf run start --profile full_baseline --scope SCP-001 --baseline BASE-001 \
  --objective 'Assess release preparation' --environment local --json
taf run status RUN-001 --json
taf run list --scope SCP-001 --json
```

Profiles are `full_baseline`, `scoped_assessment`, and `change_reassessment`. The latter requires `--details` pointing to JSON with `description`, `selection_rationale`, and `excluded_areas`. Optional `change_refs` and `reused_evidence_refs` are pinned; reuse requires `reuse_rationale` and a freshness limitation in the final report. The operator selects affected scope; TAF does not infer impact.

## Gates and audit coverage

The run starts with `initiate` passed and these other gates `not_run`:

| Phase | Gate keys |
| --- | --- |
| Audit and discover | `repository_discovery`, `technical_audit` |
| Define scope | `product_decisions`, `scope_definition` |
| Analyze gaps | `gap_analysis` |
| Design | `design` |
| Implement | `remediation` |
| Verify | `independent_verification` |
| Validate journeys | `validation`, `user_journeys` |
| Assess | `triage`, `release_report` |

These include the nine engineering-audit stages. A gate state is `not_run`, `in_progress`, `pass`, `fail`, `blocked`, `not_applicable`, or `omitted`. Updates require an expected run version. Passing requires the applicable prerequisites and typed references; a failed gate requires a finding or verification; a blocked gate requires a finding/decision blocker and next action. Repository discovery additionally requires `architecture_map_ref`. Product decision pass or N/A requires `inspection_basis` describing the declared finding inventory.

```sh
taf run gate set RUN-001 --gate repository_discovery --state pass \
  --reason 'Operator recorded discovery' --expected-version 1 --file discovery.json --json
```

`discovery.json` example:

```json
{"evidence_refs":["EVD-001"],"architecture_map_ref":"EVD-001"}
```

For technical audit, first record the operator-supplied checklist identity and area inventory:

```sh
taf run audit-inventory RUN-001 --file inventory.json --expected-version 2 --json
taf run audit-area RUN-001 --area authentication --file area.json --expected-version 3 --json
```

```json
{"checklist":{"name":"audit-checklist.md","version_or_digest":"sha256:...","availability":"available"},"declared_areas":["authentication"]}
```

An area disposition is `finding`, `no_issue_found`, `not_applicable`, `blocked`, or `not_run`. A finding requires finding and evidence refs; `no_issue_found` requires `inspection_basis`; N/A and blocked require a reason. The inventory is supplied by the operator: TAF cannot establish that it includes every section of an external checklist.

`taf run link RUN-001 --record FND-001 --expected-version N` pins findings and other records to the run. Findings referenced by audit coverage are linked automatically. Relink a changed finding before the product-decision gate. Reopen the technical-audit gate before changing passed coverage; reopen passed downstream gates first.

For work independent of a blocked branch, add a named gate:

```sh
taf run gate add RUN-001 --gate custom_docs --depends-on technical_audit --expected-version N
taf run gate set RUN-001 --gate custom_docs --state pass --reason 'Recorded' --expected-version N --file result.json
```

An omission requires `operator_attestation`, `instruction_reference`, `prior_evidence_refs`, and `limitation`. These are recorded operator claims, not authenticated approval. A gate that depends on an omitted stage cannot pass on that basis.

## Pause, resume, and completion

```sh
taf run checkpoint RUN-001 --file checkpoint.json --expected-version N
taf run pause RUN-001 --reason 'Waiting' --expected-version N
taf run resume RUN-001 --expected-version N
taf run context-disposition RUN-001 --reason 'Operator review' --expected-version N
```

Resume compares the pinned repository fingerprint with a fresh best-effort capture. It reports `repository_match`, `repository_changed`, or `comparison_indeterminate`; it does not assess external services or evidence freshness. For changed or indeterminate context, a passing standard gate requires a recorded operator disposition. A custom independent gate can proceed with `context_independent: true` and an `independence_rationale` attestation.

Finalization is atomic with the run revision. All other gates must have terminal dispositions; `release_report` is recorded as passed as the final report is embedded. Failed and blocked gates, and any omissions, remain visible in the report. A run with unresolved or omitted gates records No-Go for its stated scope. It can still be a completed tracking run.

```sh
taf run complete RUN-001 --file report.json --expected-version N --json
```

A report requires `recorded_recommendation` (`value`, `recommended_by`, `rationale`; `go_with_conditions` also requires a nonempty `conditions` array), arrays `open_findings`, `unresolved_gates`, `omissions`, `limitations`, and `reviewed_records`. Each unresolved gate needs its `gate`, `next_action`, and `owner` or `owner_unknown_reason`. Each open finding needs `finding_ref`, `priority`, `impact`, `next_action`, and owner information. `must_fix_before_beta` additionally needs an effort estimate or unknown reason, technical risk, and dependencies. The report pins exact record revisions; later changes do not rewrite the historical report.

`taf run state RUN-001 --to blocked|failed|cancelled --reason TEXT --expected-version N` records a run state. Blocking is rejected while independent runnable gates remain. Completed, failed, and cancelled runs are terminal.
