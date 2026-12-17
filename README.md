# TAF Core 0.2 preview

**Name the deliverable. TAF maps the business context and tracks the proof. Bob does the work.** Start with the project folder as it is. It can contain notes, trackers, exported records, documents and unfinished code.

## Finish a deliverable

Use Python 3.11 or later on macOS or Linux. To add TAF to another workspace, unpack the [Bob kit](packages/TAF-for-Bob.zip) at the project root. The kit contains `.bob/skills/taf/` and the `taf` launcher. Keep any existing project skills. To rebuild the kit from this source checkout, run `python3 tools/build_bob.py packages/TAF-for-Bob.zip`.

* In [IBM Bob IDE Agent mode](https://bob.ibm.com/docs/ide/tutorials/use-skills), select `/taf` and enter **Finish the Cedar launch onboarding guide so the next operator can take over.**
* In [Bob Shell 2.x Agent mode](https://bob.ibm.com/docs/shell/tutorials/use-skills), enter `$taf Finish the Cedar launch onboarding guide so the next operator can take over.`
* With Bob Shell 1.x, run `./taf "Finish the Cedar launch onboarding guide so the next operator can take over."` from the unpacked project. This opens an interactive code session using the installed Bob CLI. Exit the session to see the final local check result. If an extractor removes executable permissions, use `python3 taf "Finish the onboarding guide"`.

The skill follows the [delivery contract](.bob/skills/taf/references/contract.md) inside the same request. It resolves contradictory sources, identifies the work left, creates and tests the deliverable, and continues other available work when one action is blocked. Bob's account, project trust, tool approvals and usage charges still apply. The bundled Python runtime does local analysis and verification without calling a model. See [how delivery works](docs/delivery.md) for evidence limits and examples.

## Engineering audit and release readiness

The existing Git-based assessment workflow keeps audit history, verification results and release decisions in a local `.taf/` store. TAF records operator observations, traces dependencies, compares Git baselines and evaluates evidence. Only `taf assess` computes a release decision. No background service or global change to `/init` is required.

### Install the assessment CLI and try it

Use Python 3.11 or later, Git and a local POSIX filesystem. From this checkout, run the following in a virtual environment.

```sh
python -m pip install .
taf --help
python examples/release_journey.py
```

The [reference journey](examples/release_journey.py) creates a temporary Git repository and exercises the public CLI. A sample release command prints `HOLD` but exits successfully. The fixture changes it to exit 4, verifies the fix, then refactors it. Only the example runs its own test program. Your project is untouched.

| Event | Baseline | Stored assessment | Decision |
| --- | --- | --- | --- |
| The audit finds the wrong exit status | BASE-001 | RDY-001 | No-Go |
| The corrected command passes the check | BASE-002 | RDY-002 | Go |
| A refactor changes the command | BASE-003 | RDY-003 | No-Go |
| A reassessment verifies the new implementation | BASE-003 | RDY-004 | Go |

The example also checks that recording the fix alone leaves the release blocked and that RDY-002 remains unchanged after the refactor.

### Start an assessment

From the project's Git worktree, run the following commands.

```sh
taf init --json
taf status --json
taf record show SCP-001 --json
taf validate --json
```

Initialization creates a project, a draft scope and an immutable baseline. Use the [record model](docs/model.md) to define the objective and environment and activate the scope. Keep input JSON outside the worktree so it does not become an untracked project change. Every project command accepts `--project PATH`. Use `python -m taf` in place of `taf` when working from a source checkout with `PYTHONPATH=src`.

1. **Discover and audit.** Start a [run](docs/runs.md), record the architecture map, checklist version and disposition of each audit area. Link findings to observed evidence and resolve product decisions.
2. **Define the operating suite.** Connect use cases and requirements to capabilities, assets, gaps and changes. [Trace and coverage](docs/trace-and-coverage.md) distinguish workflows, rules, commands, skills, modes, integrations, prompts and logic.
3. **Verify and assess.** Capture a baseline with `--with-impact`, record performed checks and run `taf assess`. The [release guide](docs/release.md) covers required gates, freshness rules, reviewer decisions and exit codes.
4. **Reassess after changes.** Preview or record the impact, inspect the plan, start a reassessment, then record the new results and generate a separate readiness snapshot.

`taf schema --json` exposes the [stored-record schema](schemas/record.schema.json) in its `schema` property. Use `taf validate` for lifecycle and cross-record rules. A valid store may contain failing checks. Only `taf assess` computes a release decision.

### Assessment storage and limits

- Baselines are best-effort Git observations. They exclude `.taf/`, temporary initialization directories and ignored files by default. Explicit includes disclose path names and digests. Submodule contents and external environments require separate evidence.
- Store writers use advisory locks, immutable revisions and atomic publication. Other processes can still change files. Review warnings for incomplete baselines and filesystem durability limits. An interrupted write can leave a reserved ID.
- Reports concern the named scope, baseline and environment. An operator attestation records who performed the check. TAF cannot independently establish the truth of that attestation. Protect local records and evidence according to project policy before sharing them.

## Test

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

CI runs the suite on macOS and Ubuntu with Python 3.11 and 3.12. The tests include filesystem failure injection, concurrent access, old store compatibility, the release journey and the published schema. A filename test skips when the filesystem refuses non-UTF-8 names. A separate encoding round trip always runs.
