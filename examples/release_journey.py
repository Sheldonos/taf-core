"""Exercise the public CLI in a disposable Git repository. Requires Python 3.11+ and Git."""

import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def journey(workspace):
    root = workspace / "project"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    app = root / "release.py"
    app.write_text("print('HOLD')\n")
    scope = "SCP-001"
    context = ["--scope", scope, "--environment", "local"]
    versions = {scope: 1}

    def taf(*args, body=None, code=0):
        cmd = [sys.executable, "-m", "taf", *args, "--project", str(root), "--json"]
        if body is not None:
            payload = workspace / "payload.json"
            payload.write_text(json.dumps(body))
            cmd.extend(["--file", str(payload)])
        process = subprocess.run(cmd, text=True, capture_output=True, timeout=60)
        if process.returncode != code:
            raise RuntimeError(
                f"{args} produced exit {process.returncode}\n{process.stderr}\n{process.stdout[:1800]}"
            )
        result = json.loads(process.stdout)
        if "record_version" in result:
            versions[result["record_refs"][0]] = result["record_version"]
        return result

    def add(record_type, title, **fields):
        return taf("record", "add", body=dict(type=record_type, title=title, **fields))["record_refs"][0]

    def update(rid, **fields):
        record = taf("record", "show", rid)["record"]
        taf("record", "update", rid, "--expected-version", str(versions[rid]), body=dict(record, **fields))

    def move(rid, status, *extra):
        taf(
            "record",
            "transition",
            rid,
            "--to",
            status,
            "--reason",
            "HOLD exit status exercise",
            "--expected-version",
            str(versions[rid]),
            *extra,
        )

    def observe(base, expected):
        # Only run the small program written here. TAF itself does not execute project code.
        probe = subprocess.run([sys.executable, "-I", str(app)], capture_output=True, text=True, timeout=10)
        if (probe.stdout.strip(), probe.returncode) != ("HOLD", expected):
            raise RuntimeError("Unexpected example program output")
        return add(
            "evidence",
            "Observed exit code",
            kind="test_output",
            description="HOLD command result",
            capture_context=dict(
                environment="local", baseline_ref=base, observed_at=datetime.now(timezone.utc).isoformat()
            ),
            observation=f"HOLD, exit {probe.returncode}",
            captured_by="example",
            limitations=[],
        )

    def check(base, evidence, previous=None):
        body = dict(
            type="verification",
            title="HOLD returns 4",
            claim="A blocked release exits 4",
            target_refs=[uc, finding, requirement],
            method=dict(kind="test", procedure="Run release.py and inspect output and status"),
            result="pass",
            context=dict(environment="local", baseline_ref=base),
            evidence_refs=[evidence],
            limitations=[],
            attestation=dict(
                performed_by="example", recorded_by="example", independent_of_implementation=False
            ),
        )
        if previous:
            body["supersedes_ref"] = previous
        return taf("verify", "record", "--scope", scope, body=body)["record_refs"][0]

    def assess(base, expected, *extra):
        result = taf("assess", *context, "--baseline", base, *extra, code=int(expected == "no_go"))[
            "assessment"
        ]
        if result["status"] != expected:
            raise RuntimeError(result["blockers"])
        print(base, result["id"], expected)
        return result

    taf("init")
    original = observe("BASE-001", 0)
    uc = add(
        "use_case",
        "Stop a blocked release",
        actor="Release engineer",
        goal="Prevent deployment on HOLD",
        entry_points=["python release.py"],
        acceptance_criteria=["HOLD exits 4"],
        failure_recovery_reason="Read-only check with no persistent state",
        capability_refs=[],
    )
    requirement = add(
        "requirement",
        "HOLD must exit 4",
        statement="Return 4 for HOLD",
        origin=dict(kind="user_instruction", description="Fixture contract"),
        acceptance_criteria=["HOLD exits 4"],
        use_case_refs=[uc],
    )
    move(requirement, "active")
    cap = add(
        "capability",
        "Report blocked status",
        purpose="Expose release state to automation",
        use_case_refs=[uc],
        requirement_refs=[requirement],
        asset_refs=[],
        gap_reason="Wrong exit status",
        contract=dict(inputs=[], outputs=["HOLD"], behavior=["Report status"], failure_behavior=["Exit 4"]),
    )
    move(cap, "missing")
    update(uc, capability_refs=[cap])
    move(uc, "active")
    asset = add(
        "asset",
        "Release command",
        kind="command",
        purpose="Print the release state",
        location=dict(kind="repository_path", path="release.py"),
        capability_refs=[cap],
        responsibility="Emit HOLD",
        contract=dict(inputs=[]),
    )
    move(asset, "active")
    update(
        scope,
        objective="Verify HOLD",
        purpose_kind="use_case_assessment",
        target_environments=["local"],
        included_use_cases=[uc],
        required_gates=[dict(key="exit-status", target_ref=requirement)],
    )
    move(scope, "active")
    finding = add(
        "finding",
        "Misleading success",
        classification="defect",
        severity="high",
        observation="HOLD exits 0",
        expected_behavior="HOLD exits 4",
        evidence_refs=[original],
        affected_refs=[uc, asset],
        verification_refs=[],
    )
    move(finding, "confirmed")
    initial = assess("BASE-001", "no_go")
    if "OPEN_FINDING " + finding not in initial["blockers"]:
        raise RuntimeError("Missing finding")
    change = add(
        "change",
        "Correct exit status",
        summary="Exit 4 on HOLD",
        addresses_refs=[finding],
        affected_asset_refs=[asset],
        implementation_context="release.py",
        verification_refs=[],
    )
    move(change, "planned")
    move(change, "in_progress")
    move(finding, "in_progress")
    app.write_text("print('HOLD')\nraise SystemExit(4)\n")
    move(change, "completed")
    update(cap, asset_refs=[asset])
    move(cap, "implemented")
    move(finding, "fixed_pending_verification")
    base = taf("baseline", "capture", "--with-impact")["record_refs"][0]
    if taf("assess", *context, "--baseline", base, "--preview", code=1)["domain_result"] != "no_go":
        raise RuntimeError("A completed change cannot verify its own fix")
    observed = observe(base, 4)
    first = check(base, observed)
    move(finding, "verified_fixed", "--verification", first)
    passed = assess(base, "go")

    # Refactor the command. A historical success alone cannot clear this change.
    app.write_text("HOLD = 4\nprint('HOLD')\nraise SystemExit(HOLD)\n")
    target = taf("baseline", "capture", "--with-impact")["record_refs"][0]
    impact = taf("impact", "--from", base, "--to", target, *context, "--record")["impact"]
    if impact["prior_readiness_refs"] != [dict(record_id=passed["id"], record_version=1)]:
        raise RuntimeError("Missing historical decision")
    assess(target, "no_go")
    plan = taf("reassess", "plan", "--impact", impact["id"])["plan"]
    if not {"repeat_user_journey", "repeat_verification"} <= {a["kind"] for a in plan["required_actions"]}:
        raise RuntimeError("Missing reassessment action")
    run = taf(
        "run",
        "start",
        "--profile",
        "change_reassessment",
        "--objective",
        "Recheck the refactor",
        *context,
        "--baseline",
        target,
        "--impact",
        impact["id"],
        "--plan-digest",
        plan["plan_digest"],
    )["record_refs"][0]

    def step(action, *args, body=None):
        return taf("run", action, run, *args, "--expected-version", str(versions[run]), body=body)

    def gate(key, state="pass", **details):
        taf(
            "run",
            "gate",
            "set",
            run,
            "--gate",
            key,
            "--state",
            state,
            "--reason",
            "Reviewed the HOLD contract",
            "--expected-version",
            str(versions[run]),
            body=details,
        )

    step("link", "--record", finding)
    current = observe(target, 4)
    gate("repository_discovery", evidence_refs=[current], architecture_map_ref=asset)
    step(
        "audit-inventory",
        body=dict(
            checklist=dict(name="HOLD contract", version_or_digest="v1", availability="available"),
            declared_areas=["exit_code"],
        ),
    )
    step(
        "audit-area",
        "--area",
        "exit_code",
        body=dict(disposition="no_issue_found", inspection_basis="Exit code and text checked"),
    )
    gate("technical_audit", evidence_refs=[current])
    gate("product_decisions", "not_applicable", inspection_basis="No product choice required")
    for name, rid in [
        ("scope_definition", scope),
        ("gap_analysis", cap),
        ("design", asset),
        ("remediation", change),
    ]:
        gate(name, record_refs=[rid])
    second = check(target, current, first)
    gate(
        "independent_verification",
        record_refs=[second],
        verifier="example",
        independent_of_implementation=False,
    )
    gate("validation", record_refs=[second])
    gate("user_journeys", record_refs=[second])
    gate("triage", record_refs=[finding])
    results = []
    for action in plan["required_actions"]:
        if action["kind"] in ("review_impact", "investigate_scope"):
            row = dict(
                disposition="resolved_by_review",
                reason="Only a constant was extracted",
                assessed_by="example",
            )
        else:
            row = dict(disposition="reverified", verification_ref=second)
        results.append(dict(action_key=action["action_key"], **row))
    step(
        "complete",
        body=dict(
            recorded_recommendation=dict(
                value="go", recommended_by="example", rationale="HOLD still exits 4"
            ),
            open_findings=[],
            unresolved_gates=[],
            omissions=[],
            limitations=["Single local fixture"],
            reviewed_records=[finding, current, second],
            action_results=results,
        ),
    )
    assess(target, "go", "--run", run)
    historical = taf("report", "--type", "readiness", "--id", passed["id"])["record"]
    if historical != passed:
        raise RuntimeError("A recorded decision was altered")
    taf("validate", "--freshness")
    taf("trace", finding, "--to", current)
    taf("coverage", *context, "--baseline", target, "--freshness")
    print("Verified the original decision and the completed reassessment.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        journey(Path(directory))
