# TAF Core — Increments 1–4

A local, repository-scoped foundation for TAF. It initializes a `.taf` store, captures a best-effort Git baseline, stores immutable record revisions, validates a typed project model, and traces recorded work through to its evidence. It does not perform an engineering audit, run project commands, assess readiness, access the network, or edit application files.

## Use

Requires Python 3.11+, Git, and a local POSIX filesystem. CI runs on macOS and Ubuntu with Python 3.11 and 3.12.

```sh
python -m pip install .
cd /path/to/git/worktree
taf init --json
taf status --json
taf baseline capture --json
taf record show SCP-001 --json
```

Use `taf record update SCP-001 --file scope.json --expected-version 1` to update a scope. Baselines are immutable. Store revisions and Git state should be handled according to your project's confidentiality policy.

## Boundaries

A baseline is a best-effort fingerprint under the policy in the record, not a backup, filesystem snapshot, audit, or environment capture. It excludes `.taf`, temporary initialization directories, and ignored files by default. Explicit `--include` paths disclose their names and digests in the store. Git fingerprints may depend on Git version. Submodules are observed without recursively capturing their contents.

Writers cooperate using POSIX advisory locks. Atomic rename and fsync guarantees depend on the underlying filesystem. Non-TAF writers can bypass the locking protocol. Initialization never intentionally replaces an existing `.taf` directory. Store history is local until the user chooses to commit it.

## Verification

Run the full acceptance suite with `PYTHONPATH=src python -m unittest discover -s tests -v`. The suite covers initialization, clean and dirty baselines, linked worktrees and submodules, record conflicts, locks, interrupted writes, model validation, audit runs, historical traces, and coverage reports. It uses fault injection for some filesystem failure paths. A non-UTF-8 filename test is skipped when the host filesystem refuses such names; a separate encoding round-trip remains exercised.

`.taf/` and `.taf-init-*` are excluded from fingerprints. Baselines identify Git-visible state under their recorded policy, and are not backups. Unfinished baseline directories are reported rather than treated as current; IDs and revision numbers are not reused. Explicit include paths are hashed without following symlinked parent directories. Directory fsync limitations are reported when the host does not support them.

## Increment 2 model

Typed record creation, optimistic updates, transitions, and reference validation are available. See [the model guide](docs/model.md) for supported record kinds, states, CLI usage, and limitations. The model records a verification; it does not execute the test or evaluate evidence freshness.

## Increment 3 run tracking

`taf run` tracks an operator-reported audit through gates, checkpoints, and a final report with pinned record revisions. See [the run guide](docs/runs.md). It does not perform the audit, determine evidence freshness, or compute readiness.

## Increment 4 trace and coverage

Use `taf trace` to follow recorded relationships and `taf coverage` to inspect a scope. `taf coverage explain` shows how each rule applies to one use case. These views are read-only. See the [trace and coverage guide](docs/trace-and-coverage.md) for completed-run snapshots, scoped declarations, and examples.
