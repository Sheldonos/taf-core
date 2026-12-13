# Traceability and coverage

Use `taf trace` to follow a recorded relationship. Use `taf coverage` to inspect the checks, evidence, and gaps for a scope. Both commands read the local store without running checks, fetching evidence, or writing to the project. Only `taf coverage assertion add` creates a record.

## Trace

These examples assume the project already has [typed records](model.md). Supply `--project PATH` to select another worktree.

```sh
taf trace UC-001 --direction both --depth 3
taf trace FND-001 --to EVD-001 --depth 4 --json
taf trace RUN-001 --run RUN-001 --historical --depth 2 --json
```

A path can run backward through a change's `addresses_refs` field and then forward through its verification and evidence links. Each step retains the revision and field that supplied the relationship.

```text
FND-001@2 ← addresses ← CHG-001@4  [CHG-001@4.addresses_refs, reverse]
CHG-001@4 → has_verification → VER-001@1  [CHG-001@4.verification_refs, forward]
VER-001@1 → supported_by_evidence → EVD-001@1  [VER-001@1.evidence_refs, forward]
```

A shared asset cannot establish that a change fixed a finding. The graph follows typed reference fields and exact run and assertion pins. It ignores prose and metadata. A one-sided link preserves its recorded direction. TAF never writes a reciprocal record.

| Option | Default | Accepted values |
| --- | --- | --- |
| `--direction` | `both` | `outgoing`, `incoming`, `both` |
| `--depth` | 1 hop, or 64 with `--to` | 0–64 |
| `--max-nodes` | 500 | 1–5,000 |
| `--max-edges` | 1,000 | 1–10,000 |
| `--to ID` | Show relationships | Return up to 1,000 shortest paths |

The limits apply to traversal. The snapshot manifest still identifies all input revisions. JSON includes `revisited_nodes`, `truncated`, and `truncation_reasons`. A truncated search can miss connections. An empty `paths` array means the search found no path within the selected limits.

## Snapshot selection

- **Current mode** reads current TAF record heads. The Git worktree can change independently. An older, intact pin outside the current snapshot appears as `outside_current_heads`.
- **Historical mode** requires `--run RUN-ID --historical` and a completed [run](runs.md). The report can contain any recorded recommendation. The selected run determines the exact scope and baseline. Conflicting selections are rejected.
- **Exact revisions** such as `FND-001@2` select a node within the snapshot. The historical reader never substitutes the current head. An unversioned reference with multiple pinned revisions is `ambiguous_historical_revision`, even if a pinned file has disappeared. An unpinned neighbor is `historical_context_unavailable`. An unreadable pin produces a diagnostic.
- **Snapshot consistency** uses the store lock when present. For a new store without a lock file, the reader retries if a writer creates the lock during the read. The graph is built in memory after the read. The manifest lists input revisions and pin sources. Automatic manifest replay is outside this increment.

## Coverage

```sh
taf coverage --scope SCP-001 --environment local --baseline BASE-001 --json
taf coverage explain --scope SCP-001 --use-case UC-001 --environment local
taf coverage --scope SCP-001 --environment local --run RUN-001 --historical --json
```

The default and only supported policy is `taf-use-case-core-v1`. It evaluates use cases in `scope.included_use_cases`. An empty scope yields an empty list. The explain command selects one included use case. Each classification carries its policy rule, source revisions, and explanation.

| Dimension | Interpretation |
| --- | --- |
| Definition | Check actor, goal, entry points, acceptance criteria and a recovery declaration or reason. |
| Capability | Only `use_case.capability_refs` declares required capabilities. A capability that only points back to the use case appears separately. |
| Implementation | An implemented capability needs an active asset. Either side may declare the link. A single asset can have two recorded sources. |
| Findings and changes | Follow explicit affected and addressed references. Completing a change leaves the recorded finding status intact. |
| Verification | `direct_use_case` requires an explicit use-case target. Other checks are grouped under `required_capability`, `related_record`, or `linked_only`. Superseded checks and conflicting outcomes stay visible. |
| Evidence | Each check lists evidence links and their resolution. External availability remains unknown. |
| Context | Compare the recorded environment and structured baseline. The result can be `exact_match`, `different`, `unspecified`, `external_description`, or `historical_context_unavailable`. |
| Recovery | Report the use case's recovery definition separately from any operator-declared recovery check and its recorded outcome. |
| Categories | Show workflow, rule, command, skill, mode, integration, prompt, and logic separately. An absent category defaults to `not_declared`. A gap applies to a category only when a linked asset or explicit assertion identifies it. |

Default coverage leaves freshness `not_evaluated`. Add `--freshness --baseline BASE-002` to evaluate the current view. [Freshness and readiness](release.md) explains each result and the limits of historical views. String acceptance criteria have no stable IDs, so per-criterion coverage stays `unavailable`. Coverage produces no release recommendation.

## Scoped assertions

Create an `assertion.json` file for a use case included in the chosen scope.

```json
{
  "type": "coverage_assertion",
  "title": "No separate mode needed",
  "assertion_kind": "category_applicability",
  "scope_ref": "SCP-001",
  "use_case_ref": "UC-001",
  "environment": "local",
  "category": "mode",
  "value": "not_applicable",
  "reason": "The workflow uses the existing mode.",
  "recorded_by": "release owner"
}
```

```sh
taf coverage assertion add --file assertion.json --json
taf record show COV-001 --json
taf validate --record COV-001 --json
```

An ID pins its current revision at creation. You can supply an exact reference such as `{"record_id":"UC-001","record_version":3}`. Each assertion applies only to the named scope revision, use-case revision, and environment. Include the assertion and its subjects in a run's reviewed records to retain them for historical coverage.

- A category declaration accepts `applicable` or `not_applicable`. Conflicting active declarations produce `conflicting_assertions`. An N/A declaration that conflicts with an active linked asset also produces this state.
- A recovery declaration uses `"assertion_kind":"recovery_verification"` and `"verification_ref":"VER-001"`. Omit `category` and `value`. The operator supplies the role. TAF does not authenticate the operator or establish what the check exercised.
- Correct a declaration by adding another assertion with `"supersedes_ref":"COV-001"`. The kind, scope and use-case pins, environment, and category must stay the same. Previous records remain readable.

## Output and errors

Use `--json` for output schema `1.0`. Reports identify their command, execution status, domain result, snapshot, diagnostics, limitations, and truncation state. Coverage also includes the selected policy, target context, use cases, and unresolved edges across the snapshot.

| Exit | Meaning |
| --- | --- |
| 0 | Completed, including reports containing coverage gaps |
| 1 | Report available with model errors or isolated corrupt records |
| 2 | Store busy or consistent snapshot unavailable |
| 3 | Invalid command, policy, or selection |
| 4 | Storage or execution failure prevents a reliable report |

Run the [Increment 4 acceptance tests](../tests/test_graph_coverage.py) with `PYTHONPATH=src python -m unittest discover -s tests -p test_graph_coverage.py -v`. The release journey checks an open finding, a completed change, a direct verification with evidence, an operator-declared recovery role, and the original run after later edits.
