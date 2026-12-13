"""Local evidence checks. No URI dereferencing or command execution."""

import os
from datetime import datetime, timezone

from .core import TafError, entry
from .model import safe_path


def instant(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError) as exc:
        raise TafError("INVALID_TIME", "Expected an ISO timestamp with timezone.", 3) from exc


def inspect(root, evidence):
    loc = evidence.get("location")
    if not loc:
        return ("not_required", None) if evidence.get("observation") else ("missing", "EVIDENCE_MISSING")
    if not isinstance(loc, dict) or loc.get("kind") != "repository_path":
        return "not_checked", "EXTERNAL_EVIDENCE_UNCHECKED"
    path = loc.get("path")
    if not safe_path(path):
        return "unreadable", "INVALID_EVIDENCE_PATH"
    try:
        item = entry(root, os.fsencode(path), distinguish_missing=True)
    except (TafError, OSError, UnicodeError):
        return "unreadable", "INVALID_EVIDENCE_PATH"
    if item.get("error") == "ENOENT":
        return "missing", "EVIDENCE_MISSING"
    if item["kind"] != "regular_file":
        return "unreadable", "EVIDENCE_UNREADABLE"
    digest = evidence.get("digest")
    if not isinstance(digest, dict):
        return "not_checked", "EVIDENCE_INTEGRITY_UNVERIFIED"
    if str(digest.get("algorithm")).lower() != "sha256":
        return "unsupported", "EVIDENCE_INTEGRITY_UNVERIFIED"
    if item["digest"] != "sha256:" + str(digest.get("value")).lower():
        return "mismatch", "EVIDENCE_DIGEST_MISMATCH"
    return "verified", None
