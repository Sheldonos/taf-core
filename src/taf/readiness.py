"""Evaluate a scoped release. An operator recommendation cannot waive a gate."""

from .assessment import digest, pin, publish, require, select, vector
from .coverage import coverage
from .freshness import Evaluation
from .model import nonempty

POLICY = "taf-readiness-core-v1"


def gate(evaluation, name, target_id, explicit=None):
    records = evaluation.records
    subject = records.get(target_id)
    result = {"key": name, "target_id": target_id, "checks": []}
    if not subject or subject.get("status") in (
        "draft",
        "deferred",
        "retired",
        "blocked",
        "missing",
        "suspected",
        "partial",
    ):
        return dict(result, state="blocked", reason="INELIGIBLE_TARGET")
    candidates = [
        r
        for r in records.values()
        if r["type"] == "verification"
        and target_id in r.get("target_refs", [])
        and (
            r.get("context", {}).get("environment") == evaluation.env
            or r["id"] in (explicit or [])
            or any(
                a.get("verification_ref") == pin(r) and a["environment"] == evaluation.env
                for a in evaluation.apps
            )
        )
    ]
    # A scope can require particular checks. Adding a second passing result
    # cannot hide a failure on the same target in this environment.
    superseded = {
        r["supersedes_ref"]
        for r in candidates
        if r.get("supersedes_ref")
        and r["context"]["environment"] == evaluation.env
        and evaluation.check(r, subject)["state"] == "current"
    }
    # Follow each explicit replacement chain back to its origin. A chain
    # has to end in a current result before any prior failure can be retired.
    queue = list(superseded)
    candidates_by_id = {v["id"]: v for v in candidates}
    while queue:
        previous = candidates_by_id.get(queue.pop(), {}).get("supersedes_ref")
        if previous and previous not in superseded:
            superseded.add(previous)
            queue.append(previous)
    ids = set()
    outcomes = set()
    for v in candidates:
        if v["id"] in superseded:
            continue
        ids.add(v["id"])
        row = evaluation.check(v, subject)
        result["checks"].append(row)
        if row["result"] == "fail":
            outcomes.add("fail")
        elif row["result"] == "not_run":
            outcomes.add("not_run")
        elif row["result"] != "pass" or not row["eligible_for_reuse"]:
            outcomes.add("blocked")
        else:
            outcomes.add("pass")
    if explicit and not set(explicit) <= (ids | superseded):
        outcomes.add("blocked")
    state = next((x for x in ("fail", "blocked", "not_run", "pass") if x in outcomes), "not_run")
    return dict(result, state=state)


def assess(
    store,
    snap,
    scope_id,
    baseline_id,
    environment,
    *,
    conditions=(),
    configuration=None,
    run_id=None,
    preview=False,
    supersedes=None,
):
    require(all(nonempty(t) for t in conditions), "Conditions must be nonempty.")
    ev = Evaluation(store, snap, scope_id, baseline_id, environment, configuration=configuration)
    scope = ev.scope
    blockers = []
    gates = []
    checks = []
    if ev.has_errors:
        blockers.append("MODEL_INVALID")
    if scope.get("status") != "active":
        blockers.append("SCOPE_NOT_ACTIVE")
    if not scope.get("included_use_cases"):
        blockers.append("NO_USE_CASES")
    if environment not in scope.get("target_environments", []):
        blockers.append("ENVIRONMENT_OUT_OF_SCOPE")
    if ev.live["comparison_state"] != "equivalent":
        blockers.append("WORKTREE_CHANGED_OR_UNKNOWN")
    summary = coverage(snap, scope_id, environment, baseline_id)
    for u in summary["use_cases"]:
        if "record" not in u:
            blockers.append("UNRESOLVED_USE_CASE")
            continue
        uid = u["record"].partition("@")[0]
        if u["definition"]["state"] != "complete" or u["status"] != "active":
            blockers.append("INCOMPLETE_USE_CASE " + uid)
        if u["capability_coverage"]["state"] != "connected" or any(
            c["state"] != "implemented" or c["implementation"] != "declared" for c in u["capabilities"]
        ):
            blockers.append("IMPLEMENTATION_GAP " + uid)
        for cat, d in u["categories"].items():
            if d["state"] in ("conflicting_assertions", "missing", "blocked"):
                blockers.append("CATEGORY_GAP " + uid + " " + cat)
        gates.append(gate(ev, "journey/" + uid, uid))
        recovery = u["recovery"]
        if recovery["state"] == "defined_and_recovery_check_declared":
            for item in recovery["verifications"]:
                vk = item.get("verification")
                if not vk:
                    blockers.append("MISSING_RECOVERY_CHECK " + uid)
                    continue
                v = ev.records[vk.partition("@")[0]]
                rows = [
                    ev.check(v, ev.records[t])
                    for t in v["target_refs"]
                    if t in ev.scope_targets and t in ev.records
                ]
                state = (
                    "fail"
                    if v["result"] == "fail"
                    else "pass"
                    if rows and v["result"] == "pass" and all(c["eligible_for_reuse"] for c in rows)
                    else "blocked"
                )
                gates.append({"key": "recovery/" + uid + "/" + v["id"], "state": state, "checks": rows})
        elif recovery["state"] != "not_applicable_with_reason":
            blockers.append("RECOVERY_GAP " + uid)
    for requirement in scope.get("required_gates", []):
        if "not_applicable_reason" in requirement:
            gates.append(
                {
                    "key": requirement["key"],
                    "state": "not_applicable",
                    "reason": requirement["not_applicable_reason"],
                }
            )
        else:
            gates.append(
                gate(
                    ev,
                    "required/" + requirement["key"],
                    requirement["target_ref"],
                    requirement.get("verification_refs"),
                )
            )
    for rid, r in ev.records.items():
        if (
            r["type"] == "finding"
            and rid in ev.scope_targets
            and r["status"] not in ("verified_fixed", "false_positive")
        ):
            blockers.append("OPEN_FINDING " + rid)
        if r["type"] == "finding" and rid in ev.scope_targets and r["status"] == "verified_fixed":
            gates.append(gate(ev, "fix/" + rid, rid))
        if (
            r["type"] == "decision"
            and r["status"] in ("draft", "awaiting_decision")
            and set(r.get("affected_refs", [])) & ev.scope_targets
        ):
            blockers.append("UNRESOLVED_DECISION " + rid)
    run_ref = None
    if run_id:
        run = select(ev.records, run_id, "run")
        require(
            run["scope_snapshot"] == pin(scope)
            and run["baseline_snapshot"] == pin(ev.base)
            and run["environment"] == environment
            and (
                not run.get("reassessment_basis")
                or run["reassessment_basis"].get("configuration") == configuration
            ),
            "The run must match the selected scope and context.",
        )
        run_ref = pin(run)
        if run["status"] != "completed" or run["report"]["recorded_recommendation"]["value"] == "no_go":
            blockers.append("RUN_UNRESOLVED " + run_id)
        elif run["report"]["recorded_recommendation"]["value"] == "go_with_conditions":
            conditions = [*conditions, *run["report"]["recorded_recommendation"]["conditions"]]
    for g in gates:
        if g["state"] not in ("pass", "not_applicable"):
            blockers.append("GATE_" + g["state"].upper() + " " + g["key"])
        gate_checks = g.pop("checks", [])
        g["verification_refs"] = [c["verification_ref"] for c in gate_checks]
        checks.extend(gate_checks)
    blockers = sorted(set(blockers))
    status = "no_go" if blockers or not gates else "go_with_conditions" if conditions else "go"
    fields = {
        "title": "Readiness for " + scope_id + " in " + environment,
        "status": status,
        "policy": POLICY,
        "policy_digest": digest([POLICY, ev.policy_digest]),
        "configuration_digest": ev.configuration_digest,
        "scope_ref": pin(scope),
        "target_baseline_ref": pin(ev.base),
        "environment": environment,
        "run_ref": run_ref,
        "evaluated_at": ev.when.isoformat(),
        "gates": gates,
        "blockers": blockers,
        "conditions": list(conditions),
        "exclusions": scope.get("exclusions", []),
        "limitations": [
            "Applies only to the recorded scope, baseline and environment. Checks are operator-reported."
        ],
        "freshness": checks,
        "inputs": vector({k: r for k, r in ev.records.items() if r["type"] != "readiness"}),
    }
    if supersedes:
        old = select(ev.records, supersedes, "readiness")
        require(
            old["scope_ref"]["record_id"] == scope_id and old["environment"] == environment,
            "Incompatible readiness correction.",
        )
        fields["supersedes_ref"] = old["id"]
    if not preview:
        fields = publish(store, snap, "readiness", fields)
    return {
        "output_schema": "1.1",
        "domain_result": status,
        "assessment": fields,
        "diagnostics": snap["diagnostics"],
        "record_refs": [] if preview else [fields["id"]],
    }
