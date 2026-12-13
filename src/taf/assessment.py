"""Contracts shared by observation, impact, applicability and release snapshots."""

import re

from .core import TafError, jsonbytes, lock, sha
from .model import FIELDS, PREFIX, diag, nonempty, validate_record

MODEL_TYPES = {
    "scope",
    "use_case",
    "requirement",
    "capability",
    "asset",
    "decision",
    "finding",
    "change",
    "coverage_assertion",
}
CLAIM_TYPES = {"use_case", "requirement", "capability", "asset", "finding"}
PIN_TYPES = {
    "prior_readiness_refs": {"readiness"},
    "scope_ref": {"scope"},
    "source_baseline_ref": {"baseline"},
    "target_baseline_ref": {"baseline"},
    "baseline_ref": {"baseline"},
    "evidence_ref": {"evidence"},
    "verification_ref": {"verification"},
    "target_ref": CLAIM_TYPES,
    "source_run_ref": {"run"},
    "run_ref": {"run"},
    "replacement_ref": {"verification"},
    "impact_refs": {"impact"},
    "evidence_refs": {"evidence"},
}
DECISIONS = {"reuse": "current", "reverify": "stale", "investigate": "needs_review", "replace": "superseded"}


def require(ok, message, code="INVALID_INPUT"):
    if not ok:
        raise TafError(code, message, 3)


def digest(data):
    return sha(jsonbytes(data))


def pin(record):
    return {"record_id": record["id"], "record_version": record["record_version"]}


def is_pin(value):
    return (
        isinstance(value, dict)
        and set(value) == {"record_id", "record_version"}
        and nonempty(value["record_id"])
        and type(value["record_version"]) is int
        and value["record_version"] > 0
    )


def heads(snap):
    return {r["id"]: r for r in snap["nodes"].values()}


def select(records, rid, kind=None):
    if is_pin(rid):
        record = records.get(rid["record_id"])
        require(
            record and pin(record) == rid,
            "The selected record revision has changed.",
            "ASSESSMENT_INPUT_CONFLICT",
        )
    else:
        require(nonempty(rid), "A record ID is required.")
        record = records.get(rid)
    require(
        record and (not kind or record["type"] == kind),
        f"Expected an existing {kind or 'record'} for {rid}.",
        "REFERENCE_TYPE",
    )
    return record


def vector(records, kinds=None):
    return [pin(r) for rid, r in sorted(records.items()) if not kinds or r["type"] in kinds]


def material(r):
    fields = FIELDS[r["type"]] - {"verification_refs"}
    values = {f: r.get(f) for f in sorted(fields)}
    if r["type"] != "finding":
        values["status"] = r.get("status")
    return values


def exact_fields(record):
    """Walk only schema-owned exact references, never metadata or arbitrary text."""
    kind = record["type"]
    if kind == "verification":
        fields = ("verification_basis",)
    elif kind == "baseline":
        fields = ("model_refs",)
    elif kind == "impact":
        fields = (
            "prior_readiness_refs",
            "source_baseline_ref",
            "target_baseline_ref",
            "scope_ref",
            "source_run_ref",
            "source_refs",
            "target_refs",
            "changes",
            "assessments",
        )
    elif kind == "applicability":
        fields = (
            "scope_ref",
            "target_baseline_ref",
            "target_ref",
            "verification_ref",
            "evidence_ref",
            "impact_refs",
            "replacement_ref",
        )
    elif kind == "readiness":
        fields = ("inputs", "scope_ref", "target_baseline_ref", "run_ref")
    else:
        return

    def walk(value, path, name):
        if is_pin(value):
            yield path, value, PIN_TYPES.get(name)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                yield from walk(item, f"{path}[{i}]", name)
        elif isinstance(value, dict):
            for field, item in value.items():
                if field.endswith(("_ref", "_refs")) or field == "path":
                    yield from walk(item, f"{path}.{field}", field)

    for name in fields:
        yield from walk(record.get(name), name, name)


def pin_diagnostics(store, r):
    from .graph import exact

    ds = []
    for field, ref, allowed in exact_fields(r):
        try:
            obj = exact(store, ref)
            if allowed and obj["type"] not in allowed:
                ds.append(diag("REFERENCE_TYPE", "error", r, field, "Incorrect pin type."))
        except TafError as exc:
            ds.append(diag("MISSING_REVISION", "error", r, field, str(exc)))
    return ds


def valid_policy(policy):
    return (
        isinstance(policy, dict)
        and set(policy) <= {"policy", "expiration_rules"}
        and policy.get("policy", "taf-freshness-core-v1") == "taf-freshness-core-v1"
        and isinstance(policy.get("expiration_rules", []), list)
        and all(
            isinstance(rule, dict)
            and set(rule) == {"evidence_kind", "max_age_seconds"}
            and nonempty(rule["evidence_kind"])
            and type(rule["max_age_seconds"]) is int
            and rule["max_age_seconds"] > 0
            for rule in policy.get("expiration_rules", [])
        )
        and len({i["evidence_kind"] for i in policy.get("expiration_rules", [])})
        == len(policy.get("expiration_rules", []))
    )


def diagnostics(r, records):
    ds = []

    def error(field, message):
        ds.append(diag("INVALID_ASSESSMENT_FIELD", "error", r, field, message))

    kind = r["type"]
    loc = r.get("location")
    if kind == "asset" and isinstance(loc, dict) and loc.get("match", "exact") not in ("exact", "directory"):
        error("location", "Expected exact or directory matching.")
    if kind == "scope":
        if not valid_policy(r.get("freshness_policy", {})):
            error("freshness_policy", "Invalid expiration policy.")
        gates = r.get("required_gates", [])
        if not isinstance(gates, list):
            error("required_gates", "Expected a list of gates.")
            return ds
        seen = set()
        for gate in gates:
            if (
                not isinstance(gate, dict)
                or set(gate) - {"key", "target_ref", "verification_refs", "not_applicable_reason"}
                or not nonempty(gate.get("key"))
                or gate["key"] in seen
            ):
                error("required_gates", "Gates must have unique keys and supported fields.")
                continue
            seen.add(gate["key"])
            if "not_applicable_reason" in gate:
                if len(gate) != 2 or not nonempty(gate["not_applicable_reason"]):
                    error("required_gates", "An N/A gate needs a reason and no checks.")
                continue
            target = gate.get("target_ref")
            if not nonempty(target) or records.get(target, {}).get("type") not in CLAIM_TYPES:
                error("required_gates", "A required gate needs an existing verification target.")
            refs = gate.get("verification_refs", [])
            if not isinstance(refs, list) or any(
                not nonempty(v)
                or records.get(v, {}).get("type") != "verification"
                or target not in (records[v].get("target_refs") or [])
                for v in refs
            ):
                error("required_gates", "A selected verification must explicitly target the gate subject.")
    if kind == "evidence" and r.get("digest") is not None:
        d = r["digest"]
        if (
            not isinstance(d, dict)
            or not nonempty(d.get("algorithm"))
            or not nonempty(d.get("value"))
            or (d["algorithm"].lower() == "sha256" and not re.fullmatch("[0-9a-fA-F]{64}", d["value"]))
        ):
            error("digest", "Expected an algorithm and digest value. SHA-256 requires 64 hexadecimal digits.")
    if kind == "verification" and "verification_basis" in r:
        b = r["verification_basis"]
        ctx = r.get("context")
        if (
            not isinstance(b, dict)
            or b.get("basis_version") != "1.0"
            or not isinstance(ctx, dict)
            or not is_pin(b.get("scope_ref"))
            or not is_pin(b.get("baseline_ref"))
            or b["baseline_ref"]["record_id"] != ctx.get("baseline_ref")
            or b.get("environment") != ctx.get("environment")
            or not all(
                isinstance(b.get(f), list) and all(is_pin(p) for p in b[f])
                for f in ("target_refs", "dependency_refs", "impact_refs")
            )
            or [p["record_id"] for p in b["target_refs"]] != r.get("target_refs")
        ):
            error("verification_basis", "Basis must pin the exact context and verification targets.")
    if kind == "baseline":
        if "impact_manifest" in r:
            m = r["impact_manifest"]
            if (
                not isinstance(m, dict)
                or m.get("version") != "1.0"
                or type(m.get("complete")) is not bool
                or not isinstance(m.get("tracked_entries"), list)
            ):
                error("impact_manifest", "Invalid path inventory.")
        if "model_refs" in r and (
            not isinstance(r["model_refs"], list) or not all(map(is_pin, r["model_refs"]))
        ):
            error("model_refs", "Expected pinned model records.")
    if kind not in ("impact", "applicability", "readiness"):
        return ds
    for f in ("scope_ref", "target_baseline_ref"):
        if not is_pin(r.get(f)):
            error(f, "An exact revision is required.")
    for f in ("environment", "policy"):
        if not nonempty(r.get(f)):
            error(f, "A nonempty string is required.")
    if kind == "impact":
        if not is_pin(r.get("source_baseline_ref")) or not nonempty(r.get("input_digest")):
            error("source_baseline_ref", "Expected an immutable comparison.")
        arrays = ("changes", "assessments", "source_refs", "target_refs", "unknown_items", "limitations")
    elif kind == "applicability":
        arrays = ("impact_refs", "resolved_change_keys")
        for name in ("target_ref", "verification_ref", "evidence_ref"):
            if not is_pin(r.get(name)):
                error(name, "An exact claim relationship is required.")
        if not all(
            nonempty(r.get(k)) for k in ("assessed_by", "reason", "basis_digest", "decision")
        ) or DECISIONS.get(r["decision"]) != r.get("state"):
            error("decision", "Invalid applicability decision or rationale.")
    else:
        arrays = ("inputs", "gates", "blockers", "limitations", "conditions", "freshness", "exclusions")
        if r.get("status") in ("go", "go_with_conditions"):
            if (
                r.get("blockers")
                or not isinstance(r.get("gates"), list)
                or not r["gates"]
                or any(
                    not isinstance(g, dict) or g.get("state") not in ("pass", "not_applicable")
                    for g in r["gates"]
                )
                or not any(g["state"] == "pass" for g in r["gates"])
                or bool(r.get("conditions")) != (r["status"] == "go_with_conditions")
            ):
                error("status", "A positive assessment requires passing gates and no blockers.")
    for f in arrays:
        if not isinstance(r.get(f), list):
            error(f, "Expected an array.")
    if ds:
        return ds

    def pins(*fields):
        for field in fields:
            entries = r.get(field, [])
            if not isinstance(entries, list) or not all(is_pin(p) for p in entries):
                error(field, "Each entry must pin a record revision.")

    if kind == "impact":
        pins("source_refs", "target_refs", "prior_readiness_refs")
        if (
            r.get("comparison_state") not in ("equivalent", "changed", "indeterminate", "incompatible")
            or type(r.get("truncated")) is not bool
        ):
            error("comparison_state", "Invalid comparison result.")
        keys = set()
        for row in r["changes"]:
            if (
                not isinstance(row, dict)
                or not nonempty(row.get("kind"))
                or not nonempty(row.get("change_key"))
                or row["change_key"] in keys
            ):
                error("changes", "Each change needs a unique key and kind.")
            else:
                keys.add(row["change_key"])
        for row in r["assessments"]:
            if (
                not isinstance(row, dict)
                or not is_pin(row.get("subject_ref"))
                or row.get("classification")
                not in ("affected", "possibly_affected", "not_affected", "unknown")
                or not isinstance(row.get("change_keys"), list)
                or not row["change_keys"]
                or not all(nonempty(k) and k in keys for k in row["change_keys"])
                or not isinstance(row.get("path"), list)
                or not all(isinstance(step, dict) and is_pin(step.get("source_ref")) for step in row["path"])
            ):
                error("assessments", "Impact paths must refer to known changes and exact subjects.")
        if not all(isinstance(item, dict) and nonempty(item.get("code")) for item in r["unknown_items"]):
            error("unknown_items", "Each unresolved item needs a code.")
        if r.get("input_digest") != digest(
            {k: v for k, v in r.items() if k in FIELDS[kind] - {"input_digest"} or k in ("title", "status")}
        ):
            error("input_digest", "Recorded impact no longer matches its digest.")
    elif kind == "applicability":
        pins("impact_refs")
        v = records.get(r["verification_ref"]["record_id"])
        if v and (
            r["evidence_ref"]["record_id"] not in v.get("evidence_refs", [])
            or r["target_ref"]["record_id"] not in v.get("target_refs", [])
        ):
            error("verification_ref", "Evidence and target must belong to the verification.")
        if not all(nonempty(k) for k in r["resolved_change_keys"]):
            error("resolved_change_keys", "Expected change identifiers.")
        if (r["decision"] == "replace") != is_pin(r.get("replacement_ref")):
            error("replacement_ref", "Only a replacement decision must identify a replacement.")
    else:
        pins("inputs")
        for gate in r["gates"]:
            if (
                not isinstance(gate, dict)
                or not nonempty(gate.get("key"))
                or gate.get("state") not in ("pass", "fail", "blocked", "not_run", "not_applicable")
                or (gate["state"] == "not_applicable" and not nonempty(gate.get("reason")))
            ):
                error("gates", "Every gate must have a key and a valid outcome.")
        for row in r["freshness"]:
            if (
                not isinstance(row, dict)
                or not is_pin(row.get("verification_ref"))
                or not is_pin(row.get("target_ref"))
            ):
                error("freshness", "Expected pinned check results.")
            elif r["status"] != "no_go" and (
                row.get("result") != "pass" or row.get("state") != "current" or not row.get("evidence")
            ):
                error("freshness", "A release decision requires current passing checks with evidence.")
    return ds


def confirm_basis(store, record, records, scope_id):
    from .comparison import compare, observe
    from .records import fail_diagnostics

    require(
        record["type"] == "verification" and "verification_basis" not in record,
        "Supply a verification without a precomputed basis.",
    )
    fail_diagnostics(validate_record(record, records, creating=True))
    scope = select(records, scope_id, "scope")
    ctx = record["context"]
    base = select(records, ctx.get("baseline_ref"), "baseline")
    require(
        ctx["environment"] in scope.get("target_environments", []),
        "Environment is outside the selected scope.",
    )
    # Without a new observation, relabeling an old receipt must not reset
    # its context or discard the intervening impact history.
    for prior in records.values():
        if prior["type"] != "verification" or not set(record.get("evidence_refs", [])).intersection(
            prior.get("evidence_refs", [])
        ):
            continue
        if not set(record["target_refs"]).intersection(prior["target_refs"]):
            continue
        before = prior.get("verification_basis")
        if not before:
            continue
        require(
            before["scope_ref"] == pin(scope)
            and before.get("dependency_refs") == vector(records, MODEL_TYPES)
            and before["baseline_ref"] == pin(base)
            and before["environment"] == ctx["environment"]
            and before.get("configuration_digest") == digest(ctx.get("configuration"))
            and before.get("impact_refs") == vector(records, {"impact"}),
            "Use a new observation or review applicability for the existing check.",
            "REUSE_BLOCKED",
        )
    require(
        compare(store.root, base, observe(store.root, base))["comparison_state"] == "equivalent",
        "Capture a complete baseline for the observed files before confirming a check.",
        "CONTEXT_CHANGED",
    )
    record["verification_basis"] = {
        "basis_version": "1.0",
        "basis_source": "operator_confirmed",
        "scope_ref": pin(scope),
        "baseline_ref": pin(base),
        "environment": ctx["environment"],
        "configuration_digest": digest(ctx.get("configuration")),
        "target_refs": [pin(records[rid]) for rid in record["target_refs"]],
        "dependency_refs": vector(records, MODEL_TYPES),
        "impact_refs": vector(records, {"impact"}),
    }


def publish(store, snap, kind, fields):
    """Commit a single immutable result only if the captured heads still match."""
    from .records import fail_diagnostics, snapshot

    with lock(store.base / "locks/store.lock"):
        current = snapshot(store)
        if kind == "impact":
            for r in current.values():
                if r["type"] == kind and r["input_digest"] == fields["input_digest"]:
                    return r
        require(
            vector(current) == vector(heads(snap)),
            "Record heads changed. Recompute the assessment.",
            "ASSESSMENT_INPUT_CONFLICT",
        )
        fail_diagnostics(validate_record(dict(fields, type=kind), current, creating=True))
        return store.create(kind, PREFIX[kind], fields)
