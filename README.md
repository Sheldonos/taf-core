# TAF Core v0.1.0

TAF helps a project team answer **what changed, which claims still have evidence, and whether a particular release scope is ready**. It keeps the project model, audit history, verification results and release decisions in a local `.taf/` store.

The operator performs the engineering audit and checks. TAF records the audit inventory and findings, traces their dependencies, compares Git baselines, evaluates evidence and computes readiness. It runs on demand. There is no background service, remote evidence fetch, automatic remediation or global change to `/init`.

## Install and try it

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

## Start in a project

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

## Storage and limits

- Baselines are best-effort Git observations. They exclude `.taf/`, temporary initialization directories and ignored files by default. Explicit includes disclose path names and digests. Submodule contents and external environments require separate evidence.
- Store writers use advisory locks, immutable revisions and atomic publication. Other processes can still change files. Review warnings for incomplete baselines and filesystem durability limits. An interrupted write can leave a reserved ID.
- Reports concern the named scope, baseline and environment. An operator attestation records who performed the check. TAF cannot independently establish the truth of that attestation. Protect local records and evidence according to project policy before sharing them.

## Test

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

CI runs the suite on macOS and Ubuntu with Python 3.11 and 3.12. The tests include filesystem failure injection, concurrent access, old store compatibility, the release journey and the published schema. A filename test skips when the filesystem refuses non-UTF-8 names. A separate encoding round trip always runs.
