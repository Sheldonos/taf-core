"""Context-specific reuse of recorded evidence. An applicable failure is still a failure."""

from . import comparison, impact, integrity
from .assessment import digest, heads, material, pin, require, select, valid_policy
from .core import TafError, now
from .model import nonempty

POLICY = "taf-freshness-core-v1"
ORDER = ("unavailable", "expired", "superseded", "stale", "needs_review", "current")


def worst(states):
    return min(states, key=ORDER.index, default="needs_review")


def same_relationship(app, verification, evidence, target, scope, base, environment):
    return (
        all(
            app.get(field) == pin(r)
            for field, r in (
                ("scope_ref", scope),
                ("target_baseline_ref", base),
                ("target_ref", target),
                ("verification_ref", verification),
                ("evidence_ref", evidence),
            )
        )
        and app.get("environment") == environment
    )


class Evaluation:
    def __init__(
        self, store, snap, scope_id, baseline_id, environment, *, policy=None, as_of=None, configuration=None
    ):
        self.store = store
        self.snap = snap
        self.records = heads(snap)
        unsafe = [d for d in snap["diagnostics"] if d.get("code") == "INVALID_ASSESSMENT_FIELD"]
        if unsafe:
            exc = TafError(
                "MODEL_INVALID", "Repair invalid assessment inputs before evaluating freshness.", 1
            )
            exc.diagnostics = unsafe
            raise exc
        self.scope = select(self.records, scope_id, "scope")
        self.base = select(self.records, baseline_id, "baseline")
        require(nonempty(environment), "An environment is required.")
        self.env = environment
        self.configuration_digest = digest(configuration)
        self.when = integrity.instant(as_of if as_of is not None else now())
        default = self.scope.get("freshness_policy", {})
        require(
            valid_policy(default) and (policy is None or valid_policy(policy)), "Invalid expiration policy."
        )
        # A one-off evaluation may tighten but never relax the scope's time limits.
        self.ttl = {}
        for source in (default, policy or {}):
            for rule in source.get("expiration_rules", []):
                k, seconds = rule["evidence_kind"], rule["max_age_seconds"]
                self.ttl[k] = min(self.ttl.get(k, seconds), seconds)
        self.policy_digest = digest([POLICY, self.ttl])
        self.cache = {}
        self.comparisons = {}
        self.history = {}
        self.scope_targets = impact.included(self.records, self.scope)
        self.impacts = [
            r
            for r in self.records.values()
            if r["type"] == "impact"
            and r.get("environment") == environment
            and (r.get("scope_ref") or {}).get("record_id") == self.scope["id"]
        ]
        self.apps = [r for r in self.records.values() if r["type"] == "applicability"]
        superseded = {r.get("supersedes_ref") for r in self.apps if nonempty(r.get("supersedes_ref"))}
        self.apps = [r for r in self.apps if r["id"] not in superseded]
        self.has_errors = any(d["severity"] == "error" for d in snap["diagnostics"])
        try:
            observed = comparison.observe(store.root, self.base)
            self.live = comparison.compare(store.root, self.base, observed)
        except (OSError, TafError):
            self.live = {
                "comparison_state": "indeterminate",
                "changes": [],
                "limitations": ["OBSERVATION_FAILED"],
            }

    def changes(self, v, target, e):
        """Derive differences even when the operator never recorded an impact."""
        reasons = []
        basis = v.get("verification_basis")
        if not isinstance(basis, dict) or not isinstance(basis.get("dependency_refs"), list):
            return ["HISTORICAL_BASIS_UNAVAILABLE"], [], [], None
        source_id = basis["baseline_ref"]["record_id"]
        source = self.records.get(source_id)
        if not source:
            return ["HISTORICAL_BASIS_UNAVAILABLE"], [], [], None
        if source_id not in self.comparisons:
            self.comparisons[source_id] = comparison.compare(self.store.root, source, self.base)
        comparison_result = self.comparisons[source_id]
        if comparison_result["limitations"]:
            reasons.extend(comparison_result["limitations"])
        if source_id != self.base["id"]:
            reasons.append("BASELINE_CHANGED")
        if basis["scope_ref"] != pin(self.scope):
            reasons.append("SCOPE_CHANGED")
        if basis["environment"] != self.env:
            reasons.append("ENVIRONMENT_CHANGED")
        if basis.get("configuration_digest") != self.configuration_digest:
            reasons.append("CONFIGURATION_CHANGED")
        if v["id"] not in self.history:
            self.history[v["id"]] = impact.historic(self.store, basis["dependency_refs"])
        old, problems = self.history[v["id"]]
        reasons.extend(problems)
        tid = target["id"]
        affected = impact.dependencies(self.records, [tid]) | impact.dependencies(old, [tid])
        # Scope membership rolls up impact for reporting. It must not spread
        # an upstream change to siblings that merely share the same scope.
        affected = {
            rid
            for rid in affected
            if (self.records.get(rid) or old.get(rid) or {}).get("type") != "coverage_assertion"
        }
        affected.add(self.scope["id"])
        if tid not in old:
            reasons.append("HISTORICAL_BASIS_UNAVAILABLE")
        changed = [
            item
            for item in impact.changes_to_model(old, self.records)
            if item["subject_ref"]["record_id"] in affected
        ]
        if changed:
            reasons.append("MODEL_CHANGED")
        for item in comparison_result["changes"]:
            paths = [item[k] for k in ("path", "old_path") if k in item]
            mapped = {
                rid for path in paths for model in (self.records, old) for rid in impact.match(model, path)
            }
            if not mapped:
                reasons.append("UNMAPPED_CHANGE")
            elif affected & mapped:
                reasons.append("IMPLEMENTATION_CHANGED")
        previous = {p["record_id"] for p in basis.get("impact_refs", [])}
        relevant = []
        keys = []
        for imp in self.impacts:
            if imp["id"] in previous:
                continue
            matches = set()
            for item in imp["assessments"]:
                rid = item["subject_ref"]["record_id"]
                if rid in (v["id"], self.scope["id"]) and item["classification"] != "affected":
                    continue
                if rid in affected or rid in (v["id"], e["id"]):
                    matches.update(item["change_keys"])
            unknown = imp["unknown_items"]
            if unknown:
                matches.update(x.get("change_key", "*") for x in unknown)
            # Keep intervening impacts until reviewed, even after a later revert.
            if matches or (
                imp["source_baseline_ref"] == pin(source) and imp["target_baseline_ref"] == pin(self.base)
            ):
                relevant.append(pin(imp))
                keys.extend(imp["id"] + "/" + k for k in sorted(matches))
                if matches:
                    reasons.append("UNRESOLVED_IMPACT")
                if imp.get("truncated"):
                    reasons.append("IMPACT_TRUNCATED")
        projection = {rid: material(self.records[rid]) for rid in sorted(affected) if rid in self.records}
        fingerprint = digest(
            [projection, comparison_result, self.policy_digest, self.configuration_digest, relevant, keys]
        )
        return reasons, relevant, keys, fingerprint

    def relationship(self, v, e, target):
        cache_key = v["id"], e["id"], target["id"]
        if cache_key in self.cache:
            return self.cache[cache_key]
        require(
            e["id"] in v["evidence_refs"] and target["id"] in v["target_refs"],
            "Evidence and target must belong to this verification.",
        )
        reasons, impacts, keys, basis = self.changes(v, target, e)
        states = []
        hard = []
        if self.has_errors:
            hard.append("MODEL_INVALID")
        if target["id"] not in self.scope_targets:
            hard.append("TARGET_OUT_OF_SCOPE")
        if self.live["comparison_state"] != "equivalent":
            hard.append("WORKTREE_CHANGED_OR_UNKNOWN")
        if self.env not in self.scope.get("target_environments", []):
            hard.append("ENVIRONMENT_OUT_OF_SCOPE")
        if not basis or "HISTORICAL_BASIS_UNAVAILABLE" in reasons:
            hard.append("HISTORICAL_BASIS_UNAVAILABLE")
        if "IMPACT_TRUNCATED" in reasons:
            hard.append("IMPACT_TRUNCATED")
        status, problem = integrity.inspect(self.store.root, e)
        if problem:
            hard.append(problem)
            if status in ("missing", "unreadable", "mismatch"):
                states.append("unavailable")
        ctx = e.get("capture_context") or {}
        original = v.get("context") or {}
        for field in ("baseline_ref", "environment", "configuration"):
            if field in ctx and ctx[field] != original.get(field):
                hard.append("EVIDENCE_CONTEXT_MISMATCH")
        age = None
        try:
            age = (self.when - integrity.instant(ctx.get("observed_at"))).total_seconds()
            if age < 0:
                hard.append("FUTURE_OBSERVATION")
            if e["kind"] in self.ttl and age >= self.ttl[e["kind"]]:
                states.append("expired")
                hard.append("EVIDENCE_EXPIRED")
        except TafError:
            hard.append("INVALID_OBSERVATION_TIME")
        for newer in self.records.values():
            if newer.get("supersedes_ref") == e["id"]:
                states.append("superseded")
                hard.append("EVIDENCE_SUPERSEDED")
            if (
                newer.get("supersedes_ref") == v["id"]
                and target["id"] in newer.get("target_refs", [])
                and newer.get("context", {}).get("environment") == self.env
            ):
                states.append("superseded")
                hard.append("VERIFICATION_SUPERSEDED")
        applicable = [
            a
            for a in self.apps
            if same_relationship(a, v, e, target, self.scope, self.base, self.env)
            and a["basis_digest"] == basis
            and a["impact_refs"] == impacts
            and a["resolved_change_keys"] == keys
        ]
        choices = {a["decision"] for a in applicable}
        if len(choices) > 1:
            hard.append("APPLICABILITY_CONFLICT")
        elif choices == {"reuse"}:
            reasons = []
        elif choices:
            decision = next(iter(choices))
            states.append(
                {"reverify": "stale", "investigate": "needs_review", "replace": "superseded"}[decision]
            )
            reasons.append("REVIEWER_" + decision.upper())
        if reasons or hard:
            states.append("needs_review")
        state = worst(states or ["current"])
        row = {
            "verification_ref": pin(v),
            "evidence_ref": pin(e),
            "target_ref": pin(target),
            "result": v["result"],
            "state": state,
            "eligible_for_reuse": state == "current",
            "integrity": status,
            "reason_codes": sorted(set(reasons + hard)),
            "reuse_blockers": sorted(set(hard)),
            "impact_refs": impacts,
            "resolved_change_keys": keys,
            "basis_digest": basis,
            "impact_disposition": "not_affected"
            if choices == {"reuse"} and not hard
            else "unresolved"
            if reasons or hard
            else "unchanged",
            "applicability_refs": [pin(a) for a in applicable],
            "required_actions": []
            if state == "current"
            else ["inspect_impact"]
            if state == "needs_review"
            else ["replace_or_repeat_verification"],
        }
        self.cache[cache_key] = row
        return row

    def check(self, v, target):
        rows = [
            self.relationship(v, self.records[e], target)
            for e in v.get("evidence_refs", [])
            if e in self.records
        ]
        state = worst(r["state"] for r in rows)
        if not rows or len(rows) != len(v.get("evidence_refs", [])):
            state = "unavailable"
        return {
            "verification_ref": pin(v),
            "target_ref": pin(target),
            "result": v["result"],
            "state": state,
            "eligible_for_reuse": state == "current",
            "evidence": rows,
        }

    def report(self, verification=None, evidence=None, target=None):
        rows = []
        for rec in self.records.values():
            if rec["type"] != "verification" or (verification and rec["id"] != verification):
                continue
            for tid in rec.get("target_refs", []):
                if tid not in self.scope_targets or tid not in self.records or (target and tid != target):
                    continue
                row = self.check(rec, self.records[tid])
                if evidence:
                    row["evidence"] = [
                        r for r in row["evidence"] if r["evidence_ref"]["record_id"] == evidence
                    ]
                    if not row["evidence"]:
                        continue
                    row["state"] = row["evidence"][0]["state"]
                    row["eligible_for_reuse"] = row["state"] == "current"
                rows.append(row)
        require(not verification or rows, "No such scoped verification, evidence and target relationship.")
        stale = any(r["state"] in ("expired", "stale", "unavailable") for r in rows)
        open_checks = any(r["state"] == "needs_review" for r in rows)
        domain = (
            "reassessment_required"
            if stale
            else "review_required"
            if open_checks
            else "no_reassessment_required"
        )
        if not rows or self.has_errors or self.live["comparison_state"] != "equivalent":
            domain = "assessment_indeterminate"
        return {
            "output_schema": "1.1",
            "scope_ref": pin(self.scope),
            "target_baseline_ref": pin(self.base),
            "environment": self.env,
            "evaluated_at": self.when.isoformat(),
            "policy": POLICY,
            "policy_digest": self.policy_digest,
            "worktree": self.live,
            "domain_result": domain,
            "checks": rows,
            "diagnostics": self.snap["diagnostics"],
            "limitations": ["An applicable result can be a failure. External evidence is never fetched."],
        }
