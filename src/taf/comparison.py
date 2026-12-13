"""Compare observed Git states. Never reconstruct an old dirty tree from today's files."""

import base64
import os

from .core import (
    TafError,
    baseline_fields,
    encode_path,
    entry,
    git,
    reserved,
    safe_include,
)


def decode(path):
    try:
        if path["encoding"] == "utf8":
            return path["value"].encode("utf-8")
        if path["encoding"] == "base64":
            return base64.b64decode(path["value"], validate=True)
    except (KeyError, AttributeError, ValueError, TypeError):
        pass
    raise TafError("STORE_INVALID", "Invalid encoded baseline path.", 4)


def observe(root, baseline, *, impact=None):
    includes = []
    for item in baseline["capture_policy"]["declared_relevant_paths"]:
        raw = decode(item)
        if safe_include(root, os.fsdecode(raw)) != raw:
            raise TafError("INVALID_PATH", "Invalid include in baseline policy.", 3)
        includes.append(os.fsdecode(raw))
    return baseline_fields(root, includes, "impact_manifest" in baseline if impact is None else impact)


def path_manifest(root, listing, entries, submodules):
    index = {}
    limitations = []
    for line in listing:
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        if reserved(path):
            continue
        mode, oid, stage = meta.decode("ascii").split()
        if stage != "0":
            limitations.append({"code": "INDEX_CONFLICT", "path": encode_path(path)})
        index[path] = (mode, oid)
    extras = {decode(e["path"]) for e in entries}
    subs = {decode(s["path"]): s for s in submodules}
    rows = []
    # Use Git's own deleted-file inventory to distinguish absence from an I/O error.
    deleted = set(git(root, "ls-files", "--deleted", "-z").stdout.split(b"\0"))
    for path in sorted(extras | index.keys()):
        mode, oid = index.get(path, (None, None))
        if mode == "160000":
            sub = subs.get(path, {})
            item = {
                "path": encode_path(path),
                "kind": "submodule",
                "commit": sub.get("commit"),
                "dirty": sub.get("dirty"),
            }
            if sub.get("dirty") is not False or not sub.get("commit"):
                limitations.append({"code": "SUBMODULE_CONTENT_UNKNOWN", "path": item["path"]})
        elif path in deleted:
            item = {"path": encode_path(path), "kind": "deleted"}
        else:
            item = entry(root, path, details=True)
            if "error" in item:
                limitations.append({"code": item["error"], "path": item["path"]})
        rows.append(dict(item, index_identity=oid, index_mode=mode))
    return {
        "version": "1.0",
        "complete": not limitations,
        "tracked_entries": rows,
        "limitations": limitations,
    }


def revision(root, rev):
    if not isinstance(rev, str) or not rev or rev.startswith("-") or "\x00" in rev:
        raise TafError("INVALID_REVISION", "Expected a local Git revision.", 3)
    proc = git(root, "rev-parse", "--verify", "--end-of-options", rev + "^{commit}", check=False)
    if proc.returncode:
        raise TafError("INVALID_REVISION", "Cannot resolve a local Git commit.", 3)
    return proc.stdout.strip().decode("ascii")


def git_changes(root, left, right):
    # Filtering both endpoints also handles moves into or out of the reserved tree.
    proc = git(
        root,
        "diff",
        "--name-status",
        "-z",
        "--no-ext-diff",
        "--no-textconv",
        "-M",
        revision(root, left),
        revision(root, right),
        "--",
        check=False,
    )
    if proc.returncode:
        raise TafError("GIT_ERROR", "Git comparison failed.", 4)
    items = iter(proc.stdout.split(b"\0")[:-1])
    changes = []
    for status in items:
        old = next(items)
        new = next(items) if status[:1] in (b"R", b"C") else old
        if reserved(old) and reserved(new):
            continue
        if reserved(old):
            kind = "added"
        elif reserved(new):
            kind = "deleted"
        else:
            kind = {b"A": "added", b"D": "deleted", b"R": "renamed", b"T": "type_changed"}.get(
                status[:1], "modified"
            )
        item = {"kind": kind, "path": encode_path(old if kind == "deleted" else new)}
        if kind == "renamed":
            item["old_path"] = encode_path(old)
        changes.append(item)
    return changes


def manifest_changes(before, after):
    def rows(manifest):
        return {decode(x["path"]): x for x in manifest["tracked_entries"]}

    a, b = rows(before), rows(after)
    changes = []
    for p in sorted(a.keys() | b.keys()):
        x, y = a.get(p, {}), b.get(p, {})
        if x == y:
            continue
        if not x or x["kind"] == "deleted":
            kind = "added"
        elif not y or y["kind"] == "deleted":
            kind = "deleted"
        elif x["kind"] != y["kind"]:
            kind = "type_changed"
        elif x["kind"] == "submodule":
            kind = "submodule_changed"
        elif x.get("digest") != y.get("digest"):
            kind = "modified"
        elif x.get("mode") != y.get("mode"):
            kind = "mode_changed"
        else:
            kind = "index_changed"
        changes.append({"kind": kind, "path": encode_path(p)})
    return changes


def compare(root, source, target):
    a, b = source["repository_state"], target["repository_state"]
    left, right = source.get("impact_manifest"), target.get("impact_manifest")
    limitations = []
    changes = []
    if source["capture_policy"] != target["capture_policy"]:
        limitations.append("CAPTURE_POLICY_MISMATCH")
    for obj in (source, target):
        if not obj.get("capture_complete"):
            limitations.append("BASELINE_COMPARISON_INDETERMINATE")
        if "impact_manifest" in obj and not obj["impact_manifest"].get("complete"):
            limitations.append("INCOMPLETE_PATH_MANIFEST")
    if left and right:
        changes = manifest_changes(left, right)
        # A newly committed revision may omit excluded metadata from the comparison.
        if not changes and a["submodules"] != b["submodules"]:
            limitations.append("SUBMODULE_CHANGED")
    elif a != b:
        if a["working_tree"] == b["working_tree"] == "clean" and a.get("commit") and b.get("commit"):
            try:
                changes = git_changes(root, a["commit"], b["commit"])
            except TafError:
                limitations.append("GIT_OBJECT_UNAVAILABLE")
            if a["submodules"] != b["submodules"]:
                limitations.append("SUBMODULE_CHANGED")
        else:
            limitations.append("PATH_MANIFEST_UNAVAILABLE")
    state = "changed" if changes else "equivalent"
    if limitations:
        state = "incompatible" if "CAPTURE_POLICY_MISMATCH" in limitations else "indeterminate"
    return {
        "comparison_state": state,
        "path_resolution": "incomplete" if limitations else "complete",
        "commit_changed": a.get("commit") != b.get("commit"),
        "changes": changes,
        "limitations": sorted(set(limitations)),
    }
