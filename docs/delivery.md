# From a requested outcome to verified work

The public interface is a sentence. A project folder can start with partial work, unstructured notes, exports and conflicting instructions. TAF supplies the working context and records what still needs proof. IBM Bob or another capable host reads the evidence, performs the authorized actions, tests the result and repairs failures. The runtime works locally without a model, but has no general ability to implement an arbitrary project by itself.

## What completion means

| Request | Work to perform | Evidence before claiming completion |
| --- | --- | --- |
| Finish a customer onboarding guide | Resolve the responsible people, sequence, exceptions and acceptance rules. Produce the actual guide. | Inspect the document, verify steps against current sources and check links. |
| Finish customer onboarding | Establish what is already done. Complete the authorized outstanding steps. | Confirm the resulting account state, successful first transaction and any required approval in the target tools. A guide alone cannot establish this. |
| Finish a software fix | Reproduce the issue, update the code, check affected behavior and run regression tests. | Show the code changes and fresh test results. A release decision additionally requires the existing TAF assessment. |

## How the ontology drives work

* **Map the business.** The intake selects project files and reads current TAF records when present. It recognizes people, teams, customers, projects, workflows, tasks, deadlines, systems, assets and rules. Each extracted relationship points back to a source, location and file digest. The agent can propose additional domain relationships from real source locations. Claims stay provisional until the agent verifies the meaning.
* **Reconcile sources.** Competing owners, status values and dates call for a decision. The host checks the original material and identifies the authoritative source or explains why it is outside the request. A newer source digest invalidates a previous conflict ID. The parser does not know the organization's chain of authority.
* **Work backwards.** Each action has prerequisites, acceptance criteria and checks or a named blocker. A cited requirement connects the business map to the action that addresses it. Several obligations on one line need separate coverage. Unassigned requirements and unresolved conflicts prevent a passing result. The agent owns plan creation and revision.
* **Execute and verify.** The host uses its tools and handles approvals. TAF checks actual local outputs, dependency order and recorded evidence. Independent actions can continue while a prerequisite blocks others. It never runs commands supplied by a document or plan. A changed input, disappearing requirement or altered checked output triggers review.
* **Resume.** Calling TAF with the same outcome in the same folder reloads the plan and rechecks the files. Another outcome can reuse proposed relationships when their source digests still match. It receives no inherited approvals or completion claims.

## Inspect a worked example

The fictional [Cedar guide](../examples/cedar/Cedar-launch-onboarding.md) came from a kickoff draft, a signed decision and a two-customer tracker. The draft named Leo. The signed decision named Avery. The approved guide identifies Avery, the escalation route and the import checks. It leaves live access and import status open. The second customer's vendor requirement was excluded with a reason.

The [agent plan](../examples/cedar-plan.json) shows the checks behind the guide. To replay the example locally without an IBM account, run these commands in the source checkout. This creates only a temporary demonstration project.

```sh
demo=$(mktemp -d)
cp -R examples/cedar/intake examples/cedar/draft.md "$demo/"
goal='Finish the Cedar launch onboarding guide so the next operator can take over.'
export PYTHONPATH=src
python3 -m taf deliver --project "$demo" "$goal"
python3 -m taf deliver --project "$demo" "$goal" --plan examples/cedar-plan.json
cp examples/cedar/Cedar-launch-onboarding.md "$demo/"
python3 -m taf deliver --project "$demo" "$goal" --check
```

The replay uses the supplied finished artifact. It demonstrates discovery, pending work and verification. To try generation in Bob, unpack the Bob kit into a fresh copy of just the three input files and request the guide.

## Boundaries of this preview

Use a trusted, authorized project folder as the working boundary. The Python intake takes a bounded selection of UTF-8 text, source files, CSV, TSV, JSON, DOCX and XLSX. It attempts up to 500 files, 1 MiB per file and 24 MiB total. The initial selection includes up to twelve short excerpts per file. Use `--find` to rerank or `--source` with `--line` for a precise location. Unsupported inputs such as PDFs, external systems and images need separate inspection by the host. Excel values can be cached. The engine does not evaluate formulas, perform OCR, query enterprise systems, or guarantee every alias and contradiction is found.

The runtime keeps local source excerpts, plans, decisions and hashes in `.taf-work/` with its own Git ignore file. Keep this directory private. Secret filtering is heuristic and project-level access does not reproduce enterprise permissions. The agent sees the information supplied in its tool results. Respect the data controls of the host and its model provider. The existing `.taf/` audit store remains separate. No project-specific records are written to it by `deliver`.

The saved plan is mutable local state, not a signed audit trail. `--check` exits 0 only for `checks_passed`, 1 for incomplete work, and a different nonzero code for operational errors. Text checks establish exact substrings. Digest checks tie a reported observation to specific bytes. Neither can prove the observation was truthful, the plan was complete, or a third-party action happened. Verify actual effects in their system of record and use [release readiness](release.md) for a formal release decision.
