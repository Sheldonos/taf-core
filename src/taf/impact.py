"""Directional, bounded propagation over the old and new model."""

import os
from collections import defaultdict, deque
from datetime import datetime
from pathlib import PurePosixPath

from . import comparison, graph
from .assessment import (
    MODEL_TYPES,
    digest,
    heads,
    material,
    pin,
    publish,
    require,
    select,
    vector,
)
from .core import TafError
from .model import nonempty

POLICY = "taf-impact-core-v1"
# Source field, propagate in stored direction? No generic graph reachability.
FLOW = {
    "asset": {"dependency_refs": False, "capability_refs": True},
    "capability": {"asset_refs": False, "use_case_refs": True, "requirement_refs": False},
    "use_case": {"capability_refs": False},
    "requirement": {"use_case_refs": True},
    "decision": {"affected_refs": True},
    "change": {"affected_asset_refs": True, "addresses_refs": True},
    "finding": {"affected_refs": False},
    "verification": {"target_refs": False, "evidence_refs": False},
    "scope": {"included_use_cases": False},
}


def links(records):
    for rid, r in sorted(records.items()):
        for field, forward in FLOW.get(r["type"], {}).items():
            values = r.get(field, [])
            if not isinstance(values, list):
                continue
            for other in values:
                if not nonempty(other):
                    continue
                start, end = (rid, other) if forward else (other, rid)
                yield (
                    start,
                    end,
                    {"source_ref": pin(r), "field": field, "direction": "forward" if forward else "reverse"},
                )
        if r["type"] == "coverage_assertion":
            for name in ("use_case_ref", "verification_ref"):
                ref = r.get(name)
                if isinstance(ref, dict) and nonempty(ref.get("record_id")):
                    yield rid, ref["record_id"], {"source_ref": pin(r), "field": name, "direction": "forward"}


def dependencies(records, targets):
    reverse = defaultdict(set)
    for start, end, _ in links(records):
        if start in records and records[start]["type"] in MODEL_TYPES:
            reverse[end].add(start)
    seen = set(targets)
    queue = list(seen)
    while queue:
        for item in reverse[queue.pop()] - seen:
            queue.append(item)
            seen.add(item)
    return seen


def included(records, scope):
    targets = set(scope.get("included_use_cases", []))
    targets.update(
        g["target_ref"]
        for g in scope.get("required_gates", [])
        if isinstance(g, dict) and nonempty(g.get("target_ref"))
    )
    result = dependencies(records, targets)
    for rid, r in records.items():
        if r["type"] == "finding" and result.intersection(r.get("affected_refs", [])):
            result.add(rid)
    return result


def match(records, path):
    parts = PurePosixPath(os.fsdecode(comparison.decode(path))).parts
    for rid, r in records.items():
        loc = r.get("location")
        if (
            r["type"] != "asset"
            or not isinstance(loc, dict)
            or loc.get("kind") != "repository_path"
            or not nonempty(loc.get("path"))
        ):
            continue
        base = PurePosixPath(loc["path"]).parts
        if parts == base or (loc.get("match") == "directory" and parts[: len(base)] == base):
            yield rid


def historic(store, refs):
    old = {}
    problems = []
    for ref in refs:
        try:
            rec = graph.exact(store, ref)
            if rec["id"] in old and old[rec["id"]] != rec:
                problems.append("AMBIGUOUS_HISTORICAL_REVISION")
            else:
                old[rec["id"]] = rec
        except TafError:
            problems.append("HISTORICAL_BASIS_UNAVAILABLE")
    return old, problems


def changes_to_model(old, records):
    before = {k: r for k, r in old.items() if r["type"] in MODEL_TYPES}
    after = {k: r for k, r in records.items() if r["type"] in MODEL_TYPES}
    for rid in sorted(before.keys() | after.keys()):
        a, b = before.get(rid), after.get(rid)
        if a and b and material(a) == material(b):
            continue
        yield {"kind": "record_changed", "subject_ref": pin(b or a), "previous_ref": pin(a) if a else None}


def signal_items(payload, records, environment):
    require(
        isinstance(payload, dict) and set(payload) == {"signals"} and isinstance(payload["signals"], list),
        "Expected a signals array.",
    )
    for item in payload["signals"]:
        require(
            isinstance(item, dict)
            and set(item)
            <= {
                "kind",
                "description",
                "environment",
                "reported_by",
                "observed_at",
                "subject_ref",
                "evidence_refs",
            }
            and all(nonempty(item.get(f)) for f in ("kind", "description", "reported_by", "observed_at"))
            and item.get("environment") == environment,
            "Each signal needs a kind, source, observation time, description and matching environment.",
        )
        try:
            when = datetime.fromisoformat(item["observed_at"])
        except ValueError as exc:
            raise TafError("INVALID_INPUT", "Invalid signal time.", 3) from exc
        require(when.utcoffset() is not None, "Signal time needs a timezone.")
        subject = select(records, item["subject_ref"]) if "subject_ref" in item else None
        evidence = item.get("evidence_refs", [])
        require(isinstance(evidence, list), "Expected an evidence array.")
        yield dict(
            item,
            subject_ref=pin(subject) if subject else None,
            signal=True,
            evidence_refs=[pin(select(records, e, "evidence")) for e in evidence],
        )


def propagate(old, records, changes, limit=5000, edge_limit=10000):
    arcs = defaultdict(list)
    for name, model in (("source", old), ("target", records)):
        for dep, consumer, step in links(model):
            arcs[dep].append((consumer, dict(step, graph=name)))
    assessments = []
    unknown = []
    visited_count = 0
    traversed = 0
    for change in changes:
        ck = change["change_key"]
        direct = set()
        if "path" in change:
            for path in (change["path"], change.get("old_path")):
                if path:
                    direct.update(set(match(old, path)) | set(match(records, path)))
        if change.get("subject_ref"):
            direct.add(change["subject_ref"]["record_id"])
        if not direct:
            unknown.append({"change_key": ck, "classification": "unknown", "code": "UNMAPPED_CHANGE"})
        seen = set(direct)
        queue = deque((rid, []) for rid in sorted(direct))
        while queue:
            rid, path = queue.popleft()
            obj = records.get(rid) or old.get(rid)
            visited_count += 1
            if visited_count > limit or len(path) > 64:
                return (
                    assessments,
                    unknown + [{"code": "IMPACT_TRUNCATED", "classification": "unknown", "change_key": ck}],
                    True,
                )
            if not obj:
                unknown.append(
                    {"change_key": ck, "code": "DEPENDENCY_UNRESOLVED", "classification": "unknown"}
                )
                continue
            assessments.append(
                {
                    "subject_ref": pin(obj),
                    "classification": "affected" if not path else "possibly_affected",
                    "change_keys": [ck],
                    "basis": "dependency"
                    if path
                    else "asset_location"
                    if "path" in change
                    else "declared_subject",
                    "path": path,
                }
            )
            for end, step in arcs[rid]:
                traversed += 1
                if traversed > edge_limit:
                    return (
                        assessments,
                        unknown
                        + [{"code": "IMPACT_TRUNCATED", "classification": "unknown", "change_key": ck}],
                        True,
                    )
                if end not in seen:
                    queue.append((end, path + [dict(step, from_id=rid, to_id=end)]))
                    seen.add(end)
    return assessments, unknown, False


def analyze(
    store,
    snap,
    scope_id,
    environment,
    source_id=None,
    target_id=None,
    *,
    working_tree=False,
    source_run=None,
    signals=None,
    configuration=None,
    revisions=None,
    record=False,
):
    records = heads(snap)
    scope = select(records, scope_id, "scope")
    require(nonempty(environment), "An environment is required.")
    require(
        not record or (target_id and source_id and not revisions and not working_tree),
        "Recording needs two stored baselines.",
    )
    old = {}
    source_run_ref = None
    if revisions:
        require(
            not source_run and not source_id and not target_id and not working_tree and all(revisions),
            "Select two revisions or two baseline endpoints.",
        )
        a, b = [comparison.revision(store.root, x) for x in revisions]
        changes = comparison.git_changes(store.root, a, b)
        data = {
            "changes": changes,
            "comparison_state": "changed" if changes else "equivalent",
            "commit_changed": a != b,
            "limitations": ["GIT_REVISIONS_ONLY"],
            "path_resolution": "complete",
            "revisions": [a, b],
        }
        source = target = None
    else:
        require(bool(target_id) != bool(working_tree), "Select either --to or --working-tree.")
        source = select(records, source_id, "baseline")
        target = (
            comparison.observe(store.root, source) if working_tree else select(records, target_id, "baseline")
        )
        data = comparison.compare(store.root, source, target)
        if source_run:
            run = select(records, source_run, "run")
            require(
                run["status"] == "completed"
                and run["environment"] == environment
                and run["baseline_snapshot"] == pin(source)
                and run["scope_snapshot"]["record_id"] == scope_id,
                "Source run must be completed and match the original scope and baseline.",
            )
            old, problems = historic(store, [p for _, p in graph.pins(run)])
            source_run_ref = pin(run)
            data["limitations"].extend([*problems, "PARTIAL_RUN_INVENTORY"])
        elif "model_refs" in source:
            old, problems = historic(store, source["model_refs"])
            data["limitations"].extend(problems)
        else:
            data["limitations"].append("HISTORICAL_BASIS_UNAVAILABLE")
        if old:
            data["changes"].extend(changes_to_model(old, records))
    if signals is not None:
        data["changes"].extend(signal_items(signals, records, environment))
    if any(d["severity"] == "error" or d["code"] == "REF_NOT_FOUND" for d in snap["diagnostics"]):
        data["limitations"].append("DEPENDENCY_UNRESOLVED")
    for i, item in enumerate(data["changes"], 1):
        item["change_key"] = f"C{i:03d}"
    assessments, unknown, truncated = propagate(old, records, data["changes"])
    unknown.extend({"code": code, "classification": "unknown"} for code in sorted(set(data["limitations"])))
    ids = {x["subject_ref"]["record_id"] for x in assessments}
    level = (
        "L4"
        if unknown
        else "L3"
        if any(x.startswith("UC-") for x in ids)
        else "L2"
        if any(x.startswith("CAP-") for x in ids)
        else "L1"
        if ids
        else "L0"
    )
    if any(item.get("kind") in ("architecture_changed", "full_audit_required") for item in data["changes"]):
        level = "L5"
    fields = dict(
        data,
        title="Change impact for " + scope_id,
        status="recorded",
        policy=POLICY,
        source_baseline_ref=pin(source) if source else None,
        target_baseline_ref=pin(target) if target_id else None,
        scope_ref=pin(scope),
        environment=environment,
        configuration=configuration,
        source_run_ref=source_run_ref,
        prior_readiness_refs=vector(
            {
                rid: r
                for rid, r in records.items()
                if source
                and r["type"] == "readiness"
                and r["target_baseline_ref"] == pin(source)
                and r["scope_ref"]["record_id"] == scope_id
                and r["environment"] == environment
            }
        ),
        source_refs=vector(old, MODEL_TYPES),
        target_refs=vector(records, MODEL_TYPES | {"verification", "evidence"}),
        assessments=assessments,
        unknown_items=unknown,
        truncated=truncated,
        recommended_level=level,
    )
    fields["input_digest"] = digest(fields)
    if record:
        fields = publish(store, snap, "impact", fields)
    return {
        "domain_result": "assessment_indeterminate"
        if unknown
        else "reassessment_required"
        if assessments
        else "no_reassessment_required",
        "impact": fields,
        "diagnostics": snap["diagnostics"],
        "record_refs": [fields["id"]] if record else [],
    }
