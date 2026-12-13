# Record model

TAF records project claims and observations. Structural validation checks their shape and relationships. Use [freshness and readiness](release.md) to assess their applicability. `verified_fixed` means that a matching passing verification with evidence was recorded in the verification's context.

## Records

| Type | Prefix | Initial status | Purpose |
| --- | --- | --- | --- |
| project | PRJ | active | Repository identity and purpose; initialized by TAF |
| scope | SCP | draft | Assessment or discovery boundary |
| baseline | BASE | captured | Immutable repository-state observation |
| use_case | UC | draft | Actor, outcome, entry, acceptance, recovery, capabilities |
| requirement | REQ | draft | Statement, origin, acceptance criteria, use-case references |
| finding | FND | suspected | Observation, classification, severity, evidence, affected items |
| capability | CAP | draft | Purpose, inputs, outputs, behavior, dependencies |
| asset | AST | draft | Kind, location, purpose, capabilities or responsibility |
| decision | DEC | draft | Context, options, selection, rationale, affected items |
| change | CHG | draft | Summary, addressed items, affected assets and context |
| verification | VER | completed | Immutable reported claim, method, result, context, attestation and evidence |
| evidence | EVD | captured | Immutable observation or reference, capture context and limitations |
| run | RUN | running | Operator-reported audit lifecycle and pinned report. See [run tracking](runs.md) |
| coverage_assertion | COV | recorded | Append-only declaration of category applicability or a recovery check. See [coverage](trace-and-coverage.md#scoped-assertions) |
| impact | IMP | recorded | Immutable change comparison, causal paths, unknown items and prior decisions |
| applicability | APP | assessed | Reviewer decision for one evidence relationship and context |
| readiness | RDY | go, go_with_conditions or no_go | Evaluated gates and pinned inputs |

The [published record schema](../schemas/record.schema.json) covers stored envelopes, permitted fields and typed IDs. Use the [release commands](release.md) to create IMP, APP and RDY records and pin verification inputs. Structural validation checks the stored contracts and pinned revisions. Earlier stores remain readable without a migration.

All records have a store-assigned ID, type, revision, title, status, creation/update time, and optional owner. An optional `metadata` object is descriptive and has no authority. New types are stored under `.taf/records/<type>/<ID>/` using the increment 1 revision layout.

Findings require `classification` (`defect`, `missing_capability`, `conflict`, `product_decision`, `external_dependency`, `unverified_claim`, `other`) and `severity` (`critical`, `high`, `medium`, `low`, `unknown`). Assets have a `kind` of `workflow`, `rule`, `command`, `skill`, `mode`, `integration`, `prompt`, `logic`, `test`, `fixture`, `document`, or `configuration`. A capability contract records `inputs`, `outputs`, `behavior`, and `failure_behavior`. Evidence locations use `{"kind":"repository_path","path":"..."}` or `{"kind":"external_uri","uri":"..."}`; asset locations additionally support `{"kind":"none","reason":"..."}`. Paths are checked syntactically and are not opened by the model.

A verification result is `pass`, `fail`, `blocked`, `not_run`, or `not_applicable`. Pass and fail require evidence. Other outcomes require a reason. Context identifies an environment and a baseline reference or external context description. Attestation identifies recorder, performer, and whether they are independent (`true`, `false`, or `"unknown"`). No command executes the check.

## Authoring

```sh
taf record add --file use-case.json --json
taf record list --type use_case --json
taf record show UC-001 --json
taf record update UC-001 --file revised.json --expected-version 1 --json
taf record transition UC-001 --to active --reason 'Contract defined' --expected-version 2 --json
taf validate --json
```

An add file omits store-controlled envelope fields. An update uses a full replacement record and cannot change status; use `transition`. A draft may refer to a syntactically valid future ID, but IDs are assigned by the store and cannot be reserved; creating the related drafts first is safer. Active contracts require the appropriate references to exist. `taf validate` returns `valid`, `valid_with_incomplete_drafts`, or `invalid`. Structural errors in drafts remain errors.

For example, `use-case.json` may contain:

```json
{
  "type": "use_case",
  "title": "Prepare a release",
  "actor": "Release engineer",
  "goal": "Prepare a candidate",
  "entry_points": ["release request"],
  "acceptance_criteria": ["Required check failures are visible"],
  "failure_recovery_reason": "No persisted work",
  "capability_refs": ["CAP-001"]
}
```

The missing capability is reported as incomplete until created. An active use case must reference an eligible capability; that capability may be `missing` or `blocked` so the model can describe a real gap.

## Transitions

- Project: `active → retired`.
- Scope: `draft → active|retired`; `active → retired`.
- Use case / requirement: `draft → active|deferred|retired`; `active → deferred|retired`; `deferred → active|retired`.
- Capability: `draft → missing|partial|implemented|blocked|not_applicable|retired`; missing/partial/implemented/blocked may move among the applicable missing, partial, implemented, blocked and retired states as defined in `taf.model.TRANSITIONS`; `not_applicable → retired`.
- Asset: `draft → active|blocked|retired`; `active → blocked|retired`; `blocked → active|retired`.
- Finding: `suspected → confirmed|false_positive`; `confirmed → in_progress|deferred|blocked`; `in_progress → fixed_pending_verification|blocked|deferred`; `fixed_pending_verification → verified_fixed|in_progress|blocked`; `verified_fixed|blocked|deferred → confirmed`.
- Decision: `draft → awaiting_decision|withdrawn`; `awaiting_decision → decided|withdrawn`; `decided → superseded`.
- Change: `draft → planned|abandoned`; `planned → in_progress|blocked|abandoned`; `in_progress → completed|blocked|abandoned`; `blocked → planned|in_progress|abandoned`.

Retired and abandoned are terminal. Transitions require a reason and expected version. Retirement is blocked if it would invalidate an active dependent contract. Verification, evidence and baseline are append-only. Corrections create a new record using `supersedes_ref` where supported.

Decision supersession is two writes: create and decide a replacement pointing to the original, then transition the original to `superseded` with `--replacement`. Validation reports the intermediate incomplete relationship. Full-model validation holds the store's exclusive lock and checks a consistent snapshot of compliant TAF writes.
