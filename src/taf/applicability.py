"""Explicit, scoped review decisions. Never edit an earlier observation."""

from .assessment import DECISIONS, heads, pin, publish, require, select
from .freshness import Evaluation, same_relationship
from .model import nonempty


def add(store, snap, value):
    allowed = {
        "type",
        "status",
        "title",
        "verification_ref",
        "evidence_ref",
        "target_ref",
        "scope_ref",
        "target_baseline_ref",
        "environment",
        "decision",
        "state",
        "assessed_by",
        "reason",
        "impact_refs",
        "resolved_change_keys",
        "supersedes_ref",
        "replacement_ref",
        "configuration",
    }
    require(
        isinstance(value, dict)
        and not set(value) - allowed
        and value.get("type", "applicability") == "applicability"
        and value.get("status", "assessed") == "assessed",
        "Invalid applicability input.",
    )
    decision = value.get("decision")
    require(
        nonempty(decision)
        and decision in DECISIONS
        and value.get("state", DECISIONS[decision]) == DECISIONS[decision],
        "A supported decision must agree with its applicability state.",
    )
    require(
        all(nonempty(value.get(k)) for k in ("title", "assessed_by", "reason", "environment")),
        "Supply a title, environment, reviewer and rationale.",
    )
    records = heads(snap)
    v = select(records, value.get("verification_ref"), "verification")
    e = select(records, value.get("evidence_ref"), "evidence")
    t = select(records, value.get("target_ref"))
    evaluation = Evaluation(
        store,
        snap,
        value.get("scope_ref"),
        value.get("target_baseline_ref"),
        value["environment"],
        configuration=value.get("configuration"),
    )
    require(t["id"] in evaluation.scope_targets, "Target is outside the selected scope.")
    row = evaluation.relationship(v, e, t)
    refs = value.get("impact_refs", [])
    require(isinstance(refs, list), "Expected an array of impacts.")
    impacts = [select(records, r, "impact") for r in refs]
    require(
        sorted([pin(r) for r in impacts], key=lambda p: p["record_id"])
        == sorted(row["impact_refs"], key=lambda p: p["record_id"]),
        "Review the complete outstanding impact set.",
        "UNRESOLVED_IMPACT",
    )
    keys = value.get("resolved_change_keys", [])
    require(isinstance(keys, list) and all(map(nonempty, keys)), "Expected a change key array.")
    if len(impacts) == 1:
        keys = [x if "/" in x else impacts[0]["id"] + "/" + x for x in keys]
    require(
        set(keys) == set(row["resolved_change_keys"]),
        "Account for each outstanding change key.",
        "UNRESOLVED_IMPACT",
    )
    fields = {k: value[k] for k in ("title", "environment", "decision", "assessed_by", "reason")}
    fields.update(
        status="assessed",
        policy="taf-freshness-core-v1",
        state=DECISIONS[decision],
        verification_ref=pin(v),
        evidence_ref=pin(e),
        target_ref=pin(t),
        scope_ref=pin(evaluation.scope),
        target_baseline_ref=pin(evaluation.base),
        configuration_digest=evaluation.configuration_digest,
        impact_refs=row["impact_refs"],
        basis_digest=row["basis_digest"],
        resolved_change_keys=row["resolved_change_keys"],
    )
    require(row["basis_digest"], "A verification basis is required. Repeat the verification.")
    if decision == "reuse":
        blockers = set(row["reuse_blockers"]) - {"APPLICABILITY_CONFLICT"}
        require(
            not blockers,
            "Cannot reuse evidence with unresolved blockers " + ", ".join(sorted(blockers)),
            "REUSE_BLOCKED",
        )
        basis = v["verification_basis"]
        if basis["baseline_ref"] != pin(evaluation.base) or "MODEL_CHANGED" in row["reason_codes"]:
            require(
                any(
                    i["source_baseline_ref"] == basis["baseline_ref"]
                    and i["target_baseline_ref"] == pin(evaluation.base)
                    and i["scope_ref"] == pin(evaluation.scope)
                    and i["target_refs"] == current_model(records)
                    for i in impacts
                ),
                "Record and review an impact for this exact comparison.",
                "UNRESOLVED_IMPACT",
            )
    if decision == "replace":
        replacement = select(records, value.get("replacement_ref"), "verification")
        require(
            replacement != v
            and t["id"] in replacement["target_refs"]
            and replacement.get("supersedes_ref") == v["id"]
            and evaluation.check(replacement, t)["eligible_for_reuse"],
            "A replacement must explicitly supersede this check and have current evidence.",
        )
        fields["replacement_ref"] = pin(replacement)
    else:
        require("replacement_ref" not in value, "Only replace accepts a replacement.")
    if "supersedes_ref" in value:
        prior = select(records, value["supersedes_ref"], "applicability")
        require(
            same_relationship(prior, v, e, t, evaluation.scope, evaluation.base, evaluation.env)
            and prior["configuration_digest"] == fields["configuration_digest"],
            "Corrections must retain the same subject and context.",
        )
        fields["supersedes_ref"] = prior["id"]
    return publish(store, snap, "applicability", fields)


def current_model(records):
    from .assessment import MODEL_TYPES, vector

    return vector(records, MODEL_TYPES | {"verification", "evidence"})
