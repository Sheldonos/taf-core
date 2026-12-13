"""Revision-qualified, read-only relationship graph."""

import contextlib
import fcntl
import os
import re
from collections import defaultdict, deque

from .assertions import ASSERTION_FIELDS, assertion_pins
from .core import TafError, load, now
from .model import LISTS, PREFIX, REFS, model_diagnostics, validate_record

# Every direct typed reference has an explicit semantic mapping.
REL = {
    "scope": {"included_use_cases": "includes_use_case"},
    "use_case": {"capability_refs": "requires_capability"},
    "requirement": {"use_case_refs": "supports_use_case"},
    "finding": {
        "evidence_refs": "observed_in_evidence",
        "affected_refs": "affects",
        "verification_refs": "has_verification",
    },
    "capability": {
        "use_case_refs": "supports_use_case",
        "requirement_refs": "satisfies_requirement",
        "asset_refs": "implemented_by_asset",
    },
    "asset": {"capability_refs": "implements_capability","dependency_refs":"depends_on_asset"},
    "applicability":{"supersedes_ref":"supersedes"},
    "readiness":{"supersedes_ref":"supersedes"},
    "decision": {
        "affected_refs": "affects",
        "supersedes_ref": "supersedes",
        "superseded_by_ref": "superseded_by",
    },
    "change": {
        "addresses_refs": "addresses",
        "affected_asset_refs": "modifies_asset",
        "verification_refs": "has_verification",
        "supersedes_ref": "supersedes",
    },
    "verification": {
        "target_refs": "verifies_target",
        "evidence_refs": "supported_by_evidence",
        "supersedes_ref": "supersedes",
    },
    "evidence": {"supersedes_ref": "supersedes"},
    "coverage_assertion": {"supersedes_ref": "supersedes"},
}
LIMITATIONS = [
    "Evidence freshness and substantive correctness were not evaluated.",
    "Recorded relationships alone do not prove that a change fixed a finding.",
]


def key(r):
    return f"{r['id']}@{r['record_version']}"


def sort_id(value):
    name, _, rev = value.partition("@")
    prefix, _, number = name.rpartition("-")
    return (
        prefix,
        int(number) if len(number) < 100 and number.isdecimal() else -1,
        int(rev) if len(rev) < 100 and rev.isdecimal() else -1,
    )


def exact(store, ref):
    if (
        not isinstance(ref, dict)
        or set(ref) != {"record_id", "record_version"}
        or not isinstance(ref["record_id"], str)
        or type(ref["record_version"]) is not int
        or ref["record_version"] < 1
    ):
        raise TafError("INVALID_REFERENCE", "Invalid exact reference.", 3)
    rid = ref["record_id"]
    n = ref["record_version"]
    path = store.path(rid) / "revisions" / f"{n:06d}.json"
    rec = load(path)
    if (
        not isinstance(rec, dict)
        or rec.get("id") != rid
        or type(rec.get("record_version")) is not int
        or rec["record_version"] != n
        or not isinstance(rec.get("type"), str)
        or PREFIX.get(rec["type"]) != rid.rsplit("-", 1)[0]
    ):
        raise TafError("STORE_INVALID", f"Invalid historical revision {rid}@{n}.", 4)
    return rec


# Only schema-defined pin locations are relationships. Metadata, limitations,
# and operator prose can contain arbitrary JSON, including lookalike pins.
RUN_FIELDS = {
    "impact_refs": {"impact"}, "applicability_refs":{"applicability"}, "verification_ref":{"verification"}, "applicability_ref":{"applicability"}, "subject_ref":None,
    "scope_snapshot": {"scope"},
    "baseline_snapshot": {"baseline"},
    "continues_run_ref": {"run"},
    "scope_ref": {"scope"},
    "baseline_ref": {"baseline"},
    "blocker_refs": {"finding", "decision"},
    "finding_ref": {"finding"},
    "finding_refs": {"finding"},
    "architecture_map_ref": {"asset", "evidence"},
    "change_refs": {"change"},
    "record_refs": None,
    "linked_records": None,
    "reviewed_records": None,
    **{
        field: {"evidence"}
        for field in (
            "evidence_refs",
            "prior_evidence_refs",
            "prior_failure_evidence_refs",
            "reused_evidence_refs",
        )
    },
}


def pins(run):
    def fields(item, path, names):
        if not isinstance(item, dict):
            return
        for name in names:
            value = item.get(name)
            if value is None:
                continue
            values = enumerate(value) if isinstance(value, list) else [(None, value)]
            for index, ref in values:
                suffix = "" if index is None else f"[{index}]"
                yield f"{path}{name}{suffix}", ref

    def entries(value):
        return value.items() if isinstance(value, dict) else ()

    def array(value):
        return enumerate(value) if isinstance(value, list) else ()

    yield from fields(run, "", ("scope_snapshot", "baseline_snapshot", "continues_run_ref", "linked_records"))
    yield from fields(run.get("change_trigger"), "change_trigger.", ("change_refs", "reused_evidence_refs"))
    gate_fields = (
        "record_refs",
        "evidence_refs",
        "prior_evidence_refs",
        "prior_failure_evidence_refs",
        "architecture_map_ref",
        "blocker_refs",
    )
    for name, item in entries(run.get("gates")):
        yield from fields(item, f"gates.{name}.", gate_fields)
        if isinstance(item, dict):
            for i, event in array(item.get("events")):
                yield from fields(event, f"gates.{name}.events[{i}].", gate_fields)
    for name, item in entries(run.get("audit_coverage")):
        yield from fields(item, f"audit_coverage.{name}.", ("finding_refs", "evidence_refs"))
    for i, item in array(run.get("checkpoints")):
        yield from fields(item, f"checkpoints[{i}].", ("baseline_ref",))
    basis=run.get("reassessment_basis")
    yield from fields(basis,"reassessment_basis.",("impact_refs","applicability_refs"))
    if isinstance(basis,dict):
        for i,item in array(basis.get("required_actions")):
            yield from fields(item,f"reassessment_basis.required_actions[{i}].",("subject_ref",))
    report = run.get("report")
    yield from fields(
        report, "report.", ("scope_ref", "baseline_ref", "reviewed_records", "reused_evidence_refs")
    )
    if isinstance(report, dict):
        for i, item in array(report.get("action_results")):
            yield from fields(item,f"report.action_results[{i}].",("verification_ref","applicability_ref"))
        for i, item in array(report.get("open_findings")):
            yield from fields(item, f"report.open_findings[{i}].", ("finding_ref",))


@contextlib.contextmanager
def readonly_lock(store):
    """Do not create the lock file for a read-only command.

    If it has never existed, compliant writers cannot mutate without first
    creating it. The caller must check again after reading and retry.
    """
    path = store.base / "locks" / "store.lock"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        yield False
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise TafError("LOCK_HELD", "Another TAF process holds the lock.", 2) from e
        yield True
    finally:
        os.close(fd)


def capture_snapshot(store, run_id=None):
    # A missing lock file is safe only if no writer creates it during the read.
    for _ in range(3):
        with readonly_lock(store) as held:
            snap = _capture_locked(store, run_id)
            if held or not (store.base / "locks" / "store.lock").exists():
                return snap
    raise TafError("SNAPSHOT_UNAVAILABLE", "Could not obtain a consistent snapshot.", 2)


def _capture_locked(store, run_id=None):
    try:
        store.check_manifest()
    except TafError as exc:
        raise TafError(exc.code, str(exc), 4) from exc
    nodes = {}
    diagnostics = []
    pinned_from = defaultdict(list)
    versions = defaultdict(set)
    run_key = None
    if run_id:
        try:
            run = store.read(run_id)
        except TafError as exc:
            if exc.code == "STORE_INVALID" and store.path(run_id).exists():
                raise TafError(exc.code, str(exc), 4) from exc
            raise
        if run.get("type") != "run" or run.get("status") != "completed":
            raise TafError("HISTORICAL_RUN_REQUIRED", "A completed run is required.", 3)
        if not isinstance(run.get("report"), dict) or not all(
            isinstance(run.get(f), dict)
            and set(run[f]) == {"record_id", "record_version"}
            and isinstance(run[f]["record_id"], str)
            and type(run[f]["record_version"]) is int
            and run[f]["record_version"] > 0
            for f in ("scope_snapshot", "baseline_snapshot")
        ):
            raise TafError("STORE_INVALID", "The completed run lacks its report or context pins.", 4)
        run_key = key(run)
        nodes[run_key] = run
        for path, ref in pins(run):
            try:
                # Count pins even when the file is missing. A failed read must
                # never turn two pinned alternatives into one apparent match.
                if (
                    isinstance(ref, dict)
                    and set(ref) == {"record_id", "record_version"}
                    and isinstance(ref["record_id"], str)
                    and type(ref["record_version"]) is int
                    and ref["record_version"] > 0
                ):
                    pin_key = f"{ref['record_id']}@{ref['record_version']}"
                    versions[ref["record_id"]].add(pin_key)
                    pinned_from[pin_key].append(path)
                    if pin_key in nodes:
                        continue
                rec = exact(store, ref)
                nodes[key(rec)] = rec
            except TafError as exc:
                diagnostics.append(
                    {
                        "code": "MISSING_REVISION",
                        "severity": "error",
                        "record_id": run_id,
                        "field": path,
                        "message": str(exc),
                        "reference": ref,
                    }
                )
        mode = "historical_run"
    else:
        for kind, prefix in PREFIX.items():
            for rid in store.ids(kind, prefix):
                if not (store.path(rid) / "HEAD").exists():
                    diagnostics.append(
                        {
                            "code": "INCOMPLETE_RECORD",
                            "severity": "incomplete",
                            "record_id": rid,
                            "message": "Record has no HEAD.",
                        }
                    )
                    continue
                try:
                    rec = store.read(rid)
                    nodes[key(rec)] = rec
                except TafError as exc:
                    diagnostics.append(
                        {"code": "CORRUPT_RECORD", "severity": "error", "record_id": rid, "message": str(exc)}
                    )
        mode = "current_record_heads"
    if not nodes:
        raise TafError("STORE_INVALID", "No readable TAF records were found.", 4)
    for node, rec in nodes.items():
        versions[rec["id"]].add(node)
    if run_id:
        # A partial historical inventory cannot establish a dangling reference.
        # Validate structure independently of missing or ambiguous neighbors.
        unique = {r["id"]: r for r in nodes.values() if len(versions[r["id"]]) == 1}
        for r in nodes.values():
            if r["type"] == "run":
                if key(r) == run_key:
                    # The selected scope and baseline pins override other revisions
                    # of these IDs that might also occur in the reviewed records.
                    context = {}
                    for field in ("scope_snapshot", "baseline_snapshot"):
                        ref = run[field]
                        record = nodes.get(f"{ref['record_id']}@{ref['record_version']}")
                        if record:
                            context[ref["record_id"]] = record
                    diagnostics.extend(validate_record(r, context))
                continue
            diagnostics.extend(
                dict(d, record_version=r["record_version"])
                for d in validate_record(r, unique, legacy=True)
                if d["code"] != "REF_NOT_FOUND"
            )
    else:
        current = {r["id"]: r for r in nodes.values()}
        diagnostics.extend(model_diagnostics(current))
        from .runs import validate_pins
        from .assessment import pin_diagnostics

        for r in current.values():
            diagnostics.extend(pin_diagnostics(store,r))
            if r.get("type") == "coverage_assertion":
                diagnostics.extend(assertion_pins(store, r))
            if r.get("type") == "run":
                diagnostics.extend(validate_pins(store, r))
    diagnostics.sort(key=lambda d: (str(d.get("record_id")), d.get("field", ""), d["code"], d["message"]))
    return {
        "mode": mode,
        "run_id": run_id,
        "run_key": run_key,
        "nodes": nodes,
        "versions": {rid: sorted(keys, key=sort_id) for rid, keys in versions.items()},
        "diagnostics": diagnostics,
        "pinned_from": dict(pinned_from),
        "captured_at": now(),
    }


def resolve(snap, rid, exact_version=None):
    if not isinstance(rid, str):
        return None, "invalid_reference"
    if "@" in rid and exact_version is None:
        rid, version = rid.rsplit("@", 1)
        if not re.fullmatch(r"[1-9][0-9]{0,17}", version):
            return None, "invalid_reference"
        exact_version = int(version)
    candidates = snap["versions"].get(rid, [])
    historical = snap["mode"] == "historical_run"
    if exact_version is not None:
        wanted = f"{rid}@{exact_version}"
        if wanted in snap["nodes"]:
            return wanted, "resolved"
        if historical and wanted not in candidates:
            return None, "historical_context_unavailable"
        return None, "missing_revision"
    if len(candidates) == 1:
        if candidates[0] in snap["nodes"]:
            return candidates[0], "resolved"
        return None, "missing_revision"
    if len(candidates) > 1:
        return None, "ambiguous_historical_revision"
    return None, "historical_context_unavailable" if historical else "missing_target"


def build_graph(snap):
    from .assessment import exact_fields
    edges = []
    missing_pins = {
        (d.get("record_id"), d.get("field")) for d in snap["diagnostics"] if d["code"] == "MISSING_REVISION"
    }

    def edge(source, target, relation, field, allowed, version=None):
        resolved = None
        if not isinstance(target, str) or not re.fullmatch(r"[A-Z]+-[0-9]{3,}", target):
            state = "invalid_reference"
        elif allowed and target.rsplit("-", 1)[0] not in {PREFIX[t] for t in allowed}:
            state = "wrong_type"
        elif version is not None and (type(version) is not int or version < 1):
            state = "invalid_reference"
        else:
            resolved, state = resolve(snap, target, version)
            if resolved and allowed and snap["nodes"][resolved]["type"] not in allowed:
                resolved, state = None, "wrong_type"
            if (
                state == "missing_revision"
                and snap["mode"] == "current_record_heads"
                and version is not None
                and (snap["nodes"][source]["id"], field) not in missing_pins
            ):
                state = "outside_current_heads"
        edges.append(
            {
                "source": source,
                "target": resolved,
                "target_id": target,
                "target_version": version,
                "relation": relation,
                "source_field": field,
                "basis": "explicit",
                "resolution": state,
            }
        )

    def pinned_edge(source, ref, relation, path, allowed):
        if (
            not isinstance(ref, dict)
            or set(ref) != {"record_id", "record_version"}
            or type(ref.get("record_version")) is not int
        ):
            edge(source, ref, relation, path, allowed, 0)
        else:
            edge(source, ref["record_id"], relation, path, allowed, ref["record_version"])

    for source, rec in sorted(snap["nodes"].items(), key=lambda x: sort_id(x[0])):
        kind = rec["type"]
        for field, relation in REL.get(kind, {}).items():
            value = rec.get(field)
            if value is None:
                continue
            is_list = field in LISTS.get(kind, set())
            if is_list != isinstance(value, list):
                edge(source, value, relation, field, REFS[kind][field], 0)
                continue
            for item in value if is_list else [value]:
                edge(source, item, relation, field, REFS[kind][field])
        if kind == "scope" and isinstance(rec.get("required_gates"), list):
            for i, gate in enumerate(rec["required_gates"]):
                if not isinstance(gate, dict) or "target_ref" not in gate:
                    continue
                field = f"required_gates[{i}]"
                edge(source, gate["target_ref"], "requires_target", field+".target_ref", {"use_case","capability","asset","requirement","finding"})
                if isinstance(gate.get("verification_refs"), list):
                    for vid in gate["verification_refs"]:
                        edge(source, vid, "requires_verification", field+".verification_refs", {"verification"})
        context_field = {"verification": "context", "evidence": "capture_context"}.get(kind)
        if context_field and isinstance(ctx := rec.get(context_field), dict) and ctx.get("baseline_ref"):
            edge(source, ctx["baseline_ref"], "uses_baseline", context_field + ".baseline_ref", {"baseline"})
        for path,ref,allowed in exact_fields(rec):
            pinned_edge(source,ref,"assesses_record" if kind!="verification" else "verified_revision",path,allowed)
        if kind == "coverage_assertion":
            for field, allowed in ASSERTION_FIELDS.items():
                if rec.get(field) is not None:
                    relation = (
                        "declares_recovery_check"
                        if rec.get("assertion_kind") == "recovery_verification"
                        else "declares_applicability"
                    )
                    pinned_edge(source, rec[field], relation, field, allowed)
        if kind == "run":
            for path, ref in pins(rec):
                relation = {"scope_snapshot": "assesses_scope", "baseline_snapshot": "uses_baseline"}.get(
                    path, "records_reference"
                )
                field = path.rsplit(".", 1)[-1].split("[")[0]
                pinned_edge(source, ref, relation, path, RUN_FIELDS[field])
    pairs = {(e["source"], e["target"]) for e in edges if e["target"]}
    for e in edges:
        if (
            e["target"]
            and e["relation"]
            in ("requires_capability", "implemented_by_asset", "implements_capability", "supports_use_case")
            and not e["source"].startswith("REQ-")
        ):
            e["one_sided"] = (e["target"], e["source"]) not in pairs
    return sorted(
        edges,
        key=lambda e: (
            sort_id(e["source"]),
            sort_id(e["target"] or str(e["target_id"])),
            e["relation"],
            e["source_field"],
        ),
    )


def manifest(snap):
    def ids(code):
        return sorted({d["record_id"] for d in snap["diagnostics"] if d["code"] == code}, key=sort_id)

    return {
        "mode": snap["mode"],
        "run_id": snap["run_id"],
        "captured_at": snap["captured_at"],
        "incomplete_records": ids("INCOMPLETE_RECORD"),
        "corrupt_records": ids("CORRUPT_RECORD"),
        "records": [
            {
                "record_id": r["id"],
                "record_version": r["record_version"],
                "pinned_from": snap["pinned_from"].get(k, []),
            }
            for k, r in sorted(snap["nodes"].items(), key=lambda x: sort_id(x[0]))
        ],
    }


def traverse(snap, source, direction="both", depth=1, max_nodes=500, max_edges=1000, target=None):
    if (
        direction not in ("outgoing", "incoming", "both")
        or not 0 <= depth <= 64
        or not 1 <= max_nodes <= 5000
        or not 1 <= max_edges <= 10000
    ):
        raise TafError("INVALID_INPUT", "Traversal limits: depth 0–64, nodes 1–5000, edges 1–10000.", 3)
    root, state = resolve(snap, source)
    if not root:
        raise TafError("RECORD_UNRESOLVED", f"{source}: {state}", 3)
    target_key, tstate = resolve(snap, target) if target else (None, None)
    adjacency = defaultdict(list)
    for index, e in enumerate(build_graph(snap)):
        if direction != "incoming":
            adjacency[e["source"]].append((index, e, "forward", e["target"]))
        if direction != "outgoing" and e["target"]:
            adjacency[e["target"]].append((index, e, "reverse", e["source"]))

    # Visit each physical edge once. Store shortest-path predecessors, never
    # every partial path through a highly connected graph.
    queue = deque([root])
    distance = {root: 0}
    parents = defaultdict(list)
    repeated = set()
    selected = []
    seen_edges = set()
    reasons = set()
    while queue:
        node = queue.popleft()
        level = distance[node]
        if target_key in distance and level >= distance[target_key]:
            break
        for index, e, orient, neighbor in adjacency[node]:
            if index in seen_edges:
                continue
            if level >= depth:
                reasons.add("depth")
                break
            if len(selected) >= max_edges:
                reasons.add("edge_limit")
                queue.clear()
                break
            if neighbor and neighbor not in distance and len(distance) >= max_nodes:
                reasons.add("node_limit")
                continue
            item = {**e, "traversal_direction": orient}
            seen_edges.add(index)
            selected.append(item)
            if not neighbor:
                continue
            if neighbor in distance:
                repeated.add(neighbor)
            else:
                distance[neighbor] = level + 1
                queue.append(neighbor)
            if distance[neighbor] == level + 1:
                parents[neighbor].append((node, item))

    def shortest_paths(node):
        if node == root:
            yield []
        else:
            for previous, edge in parents[node]:
                for path in shortest_paths(previous):
                    yield path + [edge]

    paths = []
    if target_key in distance:
        for path in shortest_paths(target_key):
            if len(paths) == 1000:
                reasons.add("path_limit")
                break
            paths.append(path)
    return {
        "output_schema": "1.0",
        "domain_result": "trace_reported",
        "root": root,
        "nodes": [dict(snap["nodes"][k], key=k) for k in sorted(distance, key=sort_id)],
        "edges": selected,
        "paths": paths if target else None,
        "revisited_nodes": sorted(repeated, key=sort_id),
        "target": target,
        "target_resolution": tstate,
        "snapshot": manifest(snap),
        "diagnostics": snap["diagnostics"],
        "limitations": LIMITATIONS
        + (
            ["Historical neighbors not pinned by the run cannot be reconstructed."]
            if snap["mode"] == "historical_run"
            else []
        ),
        "truncated": bool(reasons),
        "truncation_reasons": sorted(reasons),
    }
