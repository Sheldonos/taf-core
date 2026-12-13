"""Plan once, pin at run start, check every action at completion."""

from .assessment import MODEL_TYPES, digest, material, pin, require, select, vector
from .freshness import Evaluation
from .graph import _capture_locked
from .model import nonempty


def model_digest(records):
    return digest(
        {rid: material(r) for rid, r in records.items() if r["type"] in MODEL_TYPES - {"coverage_assertion"}}
    )


def plan(store, snap, impact_id):
    from .assessment import heads

    records = heads(snap)
    imp = select(records, impact_id, "impact")
    evaluation = Evaluation(
        store,
        snap,
        imp["scope_ref"],
        imp["target_baseline_ref"],
        imp["environment"],
        configuration=imp.get("configuration"),
    )
    actions = []
    seen = set()

    def add(kind, rid, reason, depends=()):
        if (kind, rid) in seen:
            return
        seen.add((kind, rid))
        actions.append(
            {
                "action_key": f"A{len(actions) + 1:03d}",
                "kind": kind,
                "subject_ref": pin(records[rid]),
                "reason": reason,
                "depends_on": list(depends),
            }
        )

    touched = {a["subject_ref"]["record_id"] for a in imp["assessments"]}
    broad = bool(imp["unknown_items"])
    if broad:
        add(
            "investigate_scope",
            evaluation.scope["id"],
            "Resolve incomplete change attribution and review audit coverage.",
        )
    for rid in sorted(touched):
        if rid in records and records[rid]["type"] in ("asset", "capability", "requirement", "decision"):
            add("review_impact", rid, "Inspect changes to the declared operating contract.")
    dependencies = [a["action_key"] for a in actions]
    reusable = []
    apps = []
    for row in evaluation.report()["checks"]:
        vid = row["verification_ref"]["record_id"]
        tid = row["target_ref"]["record_id"]
        if row["eligible_for_reuse"] and row["result"] == "pass":
            for evidence in row["evidence"]:
                if evidence["applicability_refs"]:
                    reusable.append(evidence["evidence_ref"])
                    apps.extend(evidence["applicability_refs"])
        elif row["state"] != "superseded" and (
            broad or vid in touched or tid in touched or row["state"] != "current"
        ):
            add(
                "repeat_verification", vid, "Obtain applicable evidence for the affected check.", dependencies
            )
    for uid in sorted(evaluation.scope.get("included_use_cases", [])):
        if uid in records and (broad or uid in touched):
            add("repeat_user_journey", uid, "Check the complete affected user journey.", dependencies)
            if records[uid].get("failure_recovery"):
                add("repeat_recovery", uid, "Exercise interruption and recovery.", dependencies)
    dedup = lambda refs: list({p["record_id"]: p for p in refs}.values())
    basis = {
        "policy": "taf-reassessment-core-v1",
        "impact_refs": [pin(imp)],
        "scope_ref": pin(evaluation.scope),
        "target_baseline_ref": pin(evaluation.base),
        "environment": evaluation.env,
        "configuration": imp.get("configuration"),
        "recommended_level": imp["recommended_level"],
        "recommended_profile": "change_reassessment",
        "required_actions": actions,
        "reusable_evidence": dedup(reusable),
        "applicability_refs": dedup(apps),
        "unknown_dependencies": imp["unknown_items"],
        "limitations": imp["limitations"],
        "model_digest": model_digest(records),
        "comparison_digest": imp["input_digest"],
        "known_impacts": [i["id"] for i in evaluation.impacts],
    }
    basis["plan_digest"] = digest(basis)
    basis["inputs_changed"] = (
        evaluation.live["comparison_state"] != "equivalent"
        or vector(records, MODEL_TYPES | {"evidence", "verification"}) != imp["target_refs"]
    )
    return basis


def start_locked(store, impact_id, scope, baseline, environment, details, expected_digest):
    basis = plan(store, _capture_locked(store), impact_id)
    require(
        scope == basis["scope_ref"]
        and baseline == basis["target_baseline_ref"]
        and environment == basis["environment"],
        "Run context must match the selected impact.",
    )
    require(
        not basis["inputs_changed"] and (not expected_digest or expected_digest == basis["plan_digest"]),
        "Recompute the impact and reassessment plan before starting.",
        "REASSESSMENT_PLAN_CHANGED",
    )
    require(
        all(r in basis["reusable_evidence"] for r in details.get("reused_evidence_refs", [])),
        "Reuse requires current applicability for the selected context.",
        "REUSE_BLOCKED",
    )
    return basis


def complete_locked(store, run, report):
    basis = run["reassessment_basis"]
    failed = report["recorded_recommendation"]["value"] == "no_go"
    snap = _capture_locked(store)
    ev = Evaluation(
        store,
        snap,
        basis["scope_ref"],
        basis["target_baseline_ref"],
        basis["environment"],
        configuration=basis.get("configuration"),
    )
    records = ev.records
    require(
        failed
        or (
            ev.live["comparison_state"] == "equivalent"
            and not ev.has_errors
            and basis["model_digest"] == model_digest(records)
            and basis["known_impacts"] == [i["id"] for i in ev.impacts]
        ),
        "Material changes require another assessment.",
        "REASSESSMENT_PLAN_CHANGED",
    )
    results = report.get("action_results")
    require(
        isinstance(results, list)
        and all(isinstance(row, dict) and nonempty(row.get("action_key")) for row in results),
        "Report each planned action.",
        "INVALID_REPORT",
    )
    todo = {a["action_key"]: a for a in basis["required_actions"]}
    require(
        len(results) == len(todo) and {row["action_key"] for row in results} == set(todo),
        "Each action needs exactly one disposition.",
        "INVALID_REPORT",
    )
    reused = set()
    final = []
    for row in results:
        action = todo[row["action_key"]]
        state = row.get("disposition")
        item = dict(row)
        kind = action["kind"]
        if state not in ("blocked", "failed", "out_of_scope"):
            subject = select(records, action["subject_ref"])
        if state in ("blocked", "failed", "out_of_scope"):
            require(
                failed
                and nonempty(row.get("reason"))
                and nonempty(row.get("next_action"))
                and (nonempty(row.get("owner")) or nonempty(row.get("owner_unknown_reason"))),
                "Unresolved actions need No-Go, reason, owner and next action.",
                "INVALID_REPORT",
            )
        elif state == "resolved_by_review":
            require(
                kind in ("investigate_scope", "review_impact")
                and nonempty(row.get("reason"))
                and nonempty(row.get("assessed_by")),
                "An impact review needs a named reviewer and rationale.",
                "INVALID_REPORT",
            )
        elif state == "reused":
            a = select(records, row.get("applicability_ref"), "applicability")
            require(
                a["decision"] == "reuse"
                and kind == "repeat_verification"
                and a["verification_ref"] == pin(subject),
                "Reuse decision must cover this verification.",
                "REUSE_BLOCKED",
            )
            target = select(records, a["target_ref"])
            check = ev.check(subject, target)
            require(
                check["eligible_for_reuse"]
                and check["result"] == "pass"
                and any(pin(a) in link["applicability_refs"] for link in check["evidence"]),
                "Decision is no longer applicable.",
                "REUSE_BLOCKED",
            )
            item["applicability_ref"] = pin(a)
            reused.add(a["evidence_ref"]["record_id"])
        elif state == "reverified":
            v = select(records, row.get("verification_ref"), "verification")
            targets = subject["target_refs"] if kind == "repeat_verification" else [subject["id"]]
            from .integrity import instant

            started = instant(run["created_at"])
            require(
                kind in ("repeat_verification", "repeat_user_journey", "repeat_recovery")
                and instant(v["created_at"]) >= started
                and all(
                    instant(records[e]["created_at"]) >= started
                    and instant(records[e]["capture_context"]["observed_at"]) >= started
                    for e in v.get("evidence_refs", [])
                )
                and v["result"] == "pass"
                and all(
                    t in v["target_refs"] and ev.check(v, records[t])["eligible_for_reuse"] for t in targets
                ),
                "Provide a new passing check for the planned targets with applicable evidence.",
                "INVALID_REPORT",
            )
            if kind == "repeat_recovery":
                require(
                    any(
                        a["type"] == "coverage_assertion"
                        and a.get("verification_ref") == pin(v)
                        and a["use_case_ref"] == pin(subject)
                        and a["scope_ref"] == pin(ev.scope)
                        and a["environment"] == ev.env
                        for a in records.values()
                    ),
                    "Record a scoped recovery declaration.",
                    "INVALID_REPORT",
                )
            item["verification_ref"] = pin(v)
        else:
            require(False, "Unknown action disposition.", "INVALID_REPORT")
        final.append(item)
    for source in (report, run.get("change_trigger") or {}):
        for ref in source.get("reused_evidence_refs", []):
            e = select(records, ref, "evidence")
            require(
                e["id"] in reused
                or any(
                    row["eligible_for_reuse"]
                    and row["result"] == "pass"
                    and any(
                        link["evidence_ref"] == pin(e) and link["applicability_refs"]
                        for link in row["evidence"]
                    )
                    for row in ev.report()["checks"]
                ),
                "Reuse requires an active applicability decision.",
                "REUSE_BLOCKED",
            )
    return dict(report, action_results=final)
