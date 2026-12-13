# Evidence, change impact and release decisions

Use these commands after the [engineering audit](runs.md) has identified the use cases, implementation, findings and evidence in scope. The [runnable example](../examples/release_journey.py) creates all inputs in isolation. The IDs below illustrate one project. Use the IDs returned by your own commands.

## 1. Declare what must pass

Edit the scope with `taf record update` and optimistic version checking. The following fields are optional additions to an existing scope. Define them before recording checks.

```json
{
  "required_gates": [
    {"key": "exit-status", "target_ref": "REQ-001"},
    {"key": "deployment", "not_applicable_reason": "This scope covers local CLI use only."}
  ],
  "freshness_policy": {
    "expiration_rules": [{"evidence_kind": "test_output", "max_age_seconds": 86400}]
  }
}
```

An active use case requires a defined journey, implemented capabilities with active assets, and either a verified recovery path or an explicit reason recovery does not apply. Declare recovery checks with a [coverage assertion](trace-and-coverage.md#scoped-assertions). Each verified fix needs a current passing check. Extra gates can target a use case, requirement, capability, asset or finding. A gate can specify `verification_refs` for particular checks. A reason for non-applicability applies only to that additional gate.

Set an asset's `location` to `{"kind":"repository_path","path":"release.py"}`. Use `"match":"directory"` for a directory and its descendants. Use `dependency_refs` on an asset for other assets it consumes. Arbitrary metadata never creates an impact relationship.

## 2. Record what was tested

Capture the intended checkout after changes, including relevant configuration files. The optional manifest stores per-path hashes, index identities, modes, submodule observations and pinned model revisions. This can be large on a big repository.

```sh
taf baseline capture --with-impact --json
taf record add --file /tmp/observation.json --json
taf verify record --scope SCP-001 --file /tmp/check.json --json
taf validate --freshness --json
```

For example, `observation.json` can hold this embedded observation. Fill in the real observation time and baseline.

```json
{
  "type": "evidence", "title": "HOLD output", "kind": "test_output",
  "description": "Observed command output and exit code",
  "capture_context": {
    "environment": "local", "baseline_ref": "BASE-002",
    "observed_at": "2026-12-10T14:00:00Z"
  },
  "observation": "HOLD, exit 4", "captured_by": "tester", "limitations": []
}
```

A local file receipt uses `location.kind` of `repository_path` and a project-relative `path`. Supply `digest` with `algorithm` set to `sha256` and `value` set to 64 hexadecimal digits. TAF checks regular files without following symlink components. Missing files, integrity mismatches, unsupported algorithms, unsupplied digests and uninspected external URIs cannot support a positive gate. An embedded observation does not need a file digest.

`check.json` references the observation and each claim that was actually tested.

```json
{
  "type": "verification", "title": "HOLD exit status",
  "claim": "HOLD exits 4", "target_refs": ["UC-001", "REQ-001", "FND-001"],
  "method": {"kind": "test", "procedure": "Invoke the command and compare text and exit code"},
  "result": "pass", "context": {"environment": "local", "baseline_ref": "BASE-002"},
  "attestation": {
    "performed_by": "tester", "recorded_by": "tester",
    "independent_of_implementation": false
  },
  "evidence_refs": ["EVD-002"], "limitations": []
}
```

`verify record` checks the live tree and pins the scope, targets, model, baseline, configuration identity and known impacts. Use `context.configuration` for a nonsecret configuration label and pass the same `--configuration` to scoped queries and impact capture. Reassessment inherits this label from the recorded impact. A generic `record add` verification stays available for history. Without a confirmed basis it needs review. A later check can explicitly supersede a prior verification using `supersedes_ref`. Record a new observation when repeating a check in a changed context.

## 3. Detect changes

```sh
taf impact --from BASE-002 --working-tree --scope SCP-001 --environment local
taf impact --from-rev HEAD~1 --to-rev HEAD --scope SCP-001 --environment local
taf baseline capture --with-impact --json
taf impact --from BASE-002 --to BASE-003 --scope SCP-001 --environment local --record --json
taf impact list --scope SCP-001
taf impact show IMP-001 --json
```

Only the stored-baseline comparison accepts `--record`. A retry with identical inputs returns the same immutable impact. A Git revision preview covers committed paths only. Manifest comparisons can represent a move as deletion and addition. The Git comparison uses rename detection. Older clean captures may be compared using available Git objects. Missing objects, incompatible capture policies, unavailable dirty-tree details and incomplete inventories produce explicit limitations. An optional `--source-run RUN-001` uses that completed run's partial inventory.

Track external changes with `--signals /tmp/signals.json`. Each operator-supplied signal needs a matching environment, description, reporter, timestamp with time zone and kind. A subject or evidence reference may be supplied as an ID or an exact pin.

```json
{
  "signals": [{
    "kind": "integration_schema_changed",
    "description": "The status field is now optional",
    "environment": "local", "observed_at": "2026-12-10T16:00:00Z",
    "reported_by": "reviewer", "subject_ref": "AST-001"
  }]
}
```

TAF follows declared dependencies through both the previous and current model. A direct match is `affected`. Consumers are `possibly_affected`. Unmapped changes, missing context and truncated traversal are explicit unknowns. The impact stores the comparison, reasons, paths, source decisions, affected revisions and numbered changes. An earlier Go remains a historical decision.

| Level | Suggested review |
| --- | --- |
| L0 | No mapped change found with complete inputs |
| L1 | Inspect a directly affected item |
| L2 | Recheck a capability |
| L3 | Repeat a user journey |
| L4 | Investigate incomplete attribution across the scope |
| L5 | Revisit the engineering audit after an architecture or full-audit signal |

These levels guide planning. The operator chooses and performs the audit. No change starts a run automatically.

## 4. Inspect freshness and decide on reuse

```sh
taf freshness --scope SCP-001 --baseline BASE-003 --environment local --json
taf freshness explain --scope SCP-001 --baseline BASE-003 --environment local \
  --verification VER-001 --evidence EVD-002 --target UC-001 --json
taf coverage --scope SCP-001 --environment local --baseline BASE-003 --freshness
```

The unit of review is a verification, evidence item and target in one context. A result of `fail` can be current. It still fails its gate. TAF checks for unrecorded drift as well as intervening impacts, so skipping `impact --record` cannot restore a previous Go.

| State | Meaning |
| --- | --- |
| `current` | This relationship is applicable under the selected policy |
| `needs_review` | Context changed, the basis is incomplete or decisions conflict |
| `stale` | A reviewer requires reverification |
| `superseded` | A replacement exists for this relationship |
| `expired` | The configured time limit has been reached |
| `unavailable` | A required receipt is missing, unreadable or mismatched |

There is no default expiration period. The optional `freshness --policy FILE` can tighten scope expiration rules. `--as-of` supplies an explicit clock for age calculations. It does not reconstruct an earlier checkout. `taf validate --freshness` checks stored contracts and reports local evidence integrity warnings. Use `taf freshness` for current applicability and `taf report` for historical decisions.

If review establishes that a change leaves a claim intact, copy the exact `impact_refs` and `resolved_change_keys` from the explained relationship into an applicability input. For example, a documentation-only change might qualify.

```json
{
  "title": "Documentation-only review",
  "verification_ref": "VER-001", "evidence_ref": "EVD-002", "target_ref": "UC-001",
  "scope_ref": "SCP-001", "environment": "local", "target_baseline_ref": "BASE-003",
  "impact_refs": ["IMP-001"], "resolved_change_keys": ["IMP-001/C001"],
  "decision": "reuse", "assessed_by": "reviewer",
  "reason": "Only the guide changed. The executable and its dependencies match the verified revision."
}
```

```sh
taf applicability add --file /tmp/review.json --json
taf applicability show APP-001
```

Other decisions are `investigate`, `reverify` and `replace`. A replacement needs a current `replacement_ref` that supersedes the old check. Correct a prior review with `supersedes_ref`. Conflicting live decisions block reuse until corrected. Reuse cannot override missing evidence, expiry, a mismatched worktree, an absent verification basis or a truncated impact.

## 5. Reassess and preserve the result

```sh
taf reassess plan --impact IMP-001 --json
taf run start --profile change_reassessment --objective 'Check changed release command' \
  --scope SCP-001 --baseline BASE-003 --environment local \
  --impact IMP-001 --plan-digest "$PLAN_DIGEST" --json
```

Set `PLAN_DIGEST` to the returned `plan.plan_digest`. If `inputs_changed` is true, capture the current state as needed and recompute impact before starting. Starting pins the action list. Follow the [audit and gate commands](runs.md) and include exactly one `action_results` entry per `action_key` in the completion report.

- `resolved_by_review` applies to investigation and impact review. Give `assessed_by` and `reason`.
- `reverified` requires a new passing `verification_ref` and newly observed evidence after start. A recovery check also needs a scoped recovery declaration.
- `reused` requires a matching current `applicability_ref` for the planned verification.
- `blocked`, `failed` and `out_of_scope` require a No-Go recommendation, `reason`, `next_action` and `owner` or `owner_unknown_reason`.

The [example](../examples/release_journey.py) shows the input files and order of operations. A completed run stores the operator's recommendation. Request a separate readiness assessment to evaluate the recorded checks.

```sh
taf assess --scope SCP-001 --baseline BASE-003 --environment local --preview
taf assess --scope SCP-001 --baseline BASE-003 --environment local --run RUN-001 --json
taf report --type readiness --scope SCP-001 --json
taf report --type readiness --id RDY-001 --json
```

`assess` writes one immutable RDY record unless `--preview` is set. It includes the input revisions, context, policy, evidence evaluations, gate outcomes, blockers, exclusions, conditions and limitations. `--run` additionally requires a completed run with matching context and an acceptable recommendation. `--supersedes RDY-001` documents a correction for the same scope and environment.

| CLI result | Meaning |
| --- | --- |
| `go`, exit 0 | Every applicable required gate passed and no blocker remains |
| `go_with_conditions`, exit 0 | The same checks passed with explicit operational conditions |
| `no_go`, exit 1 | Open blocker, missing work, failed check, inapplicable evidence or unresolved context |

`--condition TEXT` is repeatable and never waives a required check. For automation, inspect both `execution_status` and `domain_result`. A successful freshness or impact query can report work still required. Invalid models also return 1, lock contention returns 2, invalid input or version conflicts return 3, and I/O failures return 4. Re-run the assessment after changes. Retrieving a report preserves its original decision.
