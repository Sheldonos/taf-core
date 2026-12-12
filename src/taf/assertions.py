"""Append-only operator declarations, scoped to exact revisions."""

import re

from .core import TafError, lock
from .model import FIELDS, PREFIX, diag, nonempty, validate_record
from .records import fail_diagnostics
from .runs import pin, read_revision

CATEGORIES = ("workflow", "rule", "command", "skill", "mode", "integration", "prompt", "logic")
ASSERTION_FIELDS = {
    "scope_ref": {"scope"},
    "use_case_ref": {"use_case"},
    "verification_ref": {"verification"},
}
SUBJECT = ("assertion_kind", "scope_ref", "use_case_ref", "environment", "category")
INPUT_FIELDS = FIELDS["coverage_assertion"] | {"type", "title", "status", "metadata"}


def assertion_diagnostics(rec, records):
    ds = []

    def err(field, msg):
        ds.append(diag("INVALID_ASSERTION", "error", rec, field, msg))

    for f in ("environment", "reason", "recorded_by"):
        if not nonempty(rec.get(f)):
            err(f, "A nonempty value is required.")
    kind = rec.get("assertion_kind")
    if kind not in ("category_applicability", "recovery_verification"):
        err("assertion_kind", "Invalid assertion kind.")
    for f, types in ASSERTION_FIELDS.items():
        if f == "verification_ref" and kind != "recovery_verification":
            continue
        prefix = PREFIX[next(iter(types))]
        val = rec.get(f)
        if (
            not isinstance(val, dict)
            or set(val) != {"record_id", "record_version"}
            or not isinstance(val.get("record_id"), str)
            or not re.fullmatch(prefix + r"-[0-9]{3,}", val["record_id"])
            or type(val.get("record_version")) is not int
            or val["record_version"] < 1
        ):
            err(f, "An exact typed revision is required.")
    if kind == "category_applicability":
        if not isinstance(rec.get("category"), str) or rec["category"] not in CATEGORIES:
            err("category", "Invalid category.")
        if rec.get("value") not in ("applicable", "not_applicable"):
            err("value", "Expected applicable or not_applicable.")
        if rec.get("verification_ref") is not None:
            err("verification_ref", "Not permitted for category assertions.")
    if kind == "recovery_verification" and (rec.get("category") is not None or rec.get("value") is not None):
        err("category", "Not permitted for recovery assertions.")
    supersedes = rec.get("supersedes_ref")
    old = records.get(supersedes) if isinstance(supersedes, str) else None
    if old and any(old.get(field) != rec.get(field) for field in SUBJECT):
        err("supersedes_ref", "A correction must have the same scope and subject.")
    return ds


def assertion_pins(store, rec):
    ds = []
    for field, types in ASSERTION_FIELDS.items():
        if rec.get(field) is not None:
            try:
                ref = pin(store, rec[field], types)
                if field == "scope_ref" and isinstance(rec.get("use_case_ref"), dict):
                    scope = read_revision(store, ref["record_id"], ref["record_version"])
                    included = scope.get("included_use_cases")
                    if not isinstance(included, list) or rec["use_case_ref"].get("record_id") not in included:
                        ds.append(
                            diag(
                                "USE_CASE_OUT_OF_SCOPE",
                                "error",
                                rec,
                                "use_case_ref",
                                "Use case is outside the pinned scope.",
                            )
                        )
            except TafError as e:
                ds.append(diag("MISSING_REVISION", "error", rec, field, str(e)))
    return ds


def add(store, value):
    if (
        not isinstance(value, dict)
        or set(value) - INPUT_FIELDS
        or value.get("type") != "coverage_assertion"
        or value.get("status", "recorded") != "recorded"
    ):
        raise TafError("INVALID_ASSERTION", "Invalid assertion input.", 3)
    with lock(store.base / "locks" / "store.lock"):
        v = dict(value)
        v["status"] = "recorded"
        for field, types in ASSERTION_FIELDS.items():
            if v.get(field) is not None:
                v[field] = pin(store, v[field], types)
        if v.get("scope_ref") and v.get("use_case_ref"):
            scope = read_revision(store, v["scope_ref"]["record_id"], v["scope_ref"]["record_version"])
            if (
                not isinstance(scope.get("included_use_cases"), list)
                or v["use_case_ref"]["record_id"] not in scope["included_use_cases"]
            ):
                raise TafError(
                    "USE_CASE_OUT_OF_SCOPE", "Assertion use case is not included in the selected scope.", 3
                )
        prior = {}
        if v.get("supersedes_ref") is not None:
            if not nonempty(v["supersedes_ref"]):
                raise TafError("INVALID_ASSERTION", "Expected a prior assertion ID.", 3)
            old = store.read(v["supersedes_ref"])
            prior[old["id"]] = old
        fail_diagnostics(validate_record(v, prior, creating=True))
        return store.create(
            "coverage_assertion", PREFIX["coverage_assertion"], {k: x for k, x in v.items() if k != "type"}
        )
