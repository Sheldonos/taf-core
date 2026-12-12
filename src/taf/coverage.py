"""Versioned, explainable coverage of recorded facts, evaluated in memory."""

from collections import defaultdict

from .assertions import CATEGORIES
from .core import TafError
from .graph import build_graph, key, manifest, resolve, sort_id
from .model import nonempty, validate_record

POLICY = "taf-use-case-core-v1"
LIMITATIONS = [
    "Evidence freshness and substantive correctness were not evaluated.",
    "Per-criterion coverage is unavailable because acceptance criteria have no stable IDs.",
]


def result(state, rule, refs, explanation, **extra):
    return {
        "state": state,
        "policy_rule": rule,
        "source_refs": sorted(set(refs), key=sort_id),
        "explanation": explanation,
        **extra,
    }


def revision(record):
    return {"record_id": record["id"], "record_version": record["record_version"]}


def selection(snap, scope_id, baseline_id):
    nodes = snap["nodes"]
    if snap["mode"] == "historical_run":
        run = nodes[snap["run_key"]]
        sr, br = run["scope_snapshot"], run["baseline_snapshot"]
        for requested, ref in ((scope_id, sr), (baseline_id, br)):
            if requested is not None and requested not in (
                ref["record_id"],
                f"{ref['record_id']}@{ref['record_version']}",
            ):
                raise TafError("HISTORICAL_SCOPE_MISMATCH", "Scope or baseline conflicts with the run.", 3)
        scope, _ = resolve(snap, sr["record_id"], sr["record_version"])
        baseline, _ = resolve(snap, br["record_id"], br["record_version"])
        if (
            not scope
            or nodes[scope]["type"] != "scope"
            or (baseline and nodes[baseline]["type"] != "baseline")
        ):
            raise TafError(
                "STORE_INVALID", "The pinned run context is invalid or the scope revision is missing.", 4
            )
        return scope, baseline, br

    scope, state = resolve(snap, scope_id)
    if not scope or nodes[scope]["type"] != "scope":
        raise TafError("RECORD_UNRESOLVED", f"Scope cannot be resolved ({state}).", 3)
    baseline = None
    if baseline_id is not None:
        baseline, state = resolve(snap, baseline_id)
        if not baseline or nodes[baseline]["type"] != "baseline":
            raise TafError("RECORD_UNRESOLVED", f"Baseline cannot be resolved ({state}).", 3)
    return scope, baseline, revision(nodes[baseline]) if baseline else None


class CoveragePolicy:
    """Index the snapshot once. Reverse lookups always retain the original edge."""

    def __init__(self, snap, scope, environment, baseline):
        self.nodes = snap["nodes"]
        self.scope = scope
        self.environment = environment
        self.baseline = baseline
        self.historical = snap["mode"] == "historical_run"
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        self.unresolved = []
        for edge in build_graph(snap):
            self.outgoing[edge["source"], edge["source_field"]].append(edge)
            if edge["target"]:
                self.incoming[edge["target"], edge["source_field"]].append(edge)
            else:
                self.unresolved.append(edge)
        self.unique = {
            rid: self.nodes[ks[0]]
            for rid, ks in snap["versions"].items()
            if len(ks) == 1 and ks[0] in self.nodes
        }
        self.invalid = {d.get("record_id") for d in snap["diagnostics"] if d["severity"] == "error"}

    def targets(self, source, field):
        return {e["target"] for e in self.outgoing[source, field] if e["target"]}

    def sources(self, keys, field, kind):
        return {
            e["source"]
            for k in keys
            for e in self.incoming[k, field]
            if self.nodes[e["source"]]["type"] == kind
        }

    def context(self, vk):
        ctx = self.nodes[vk].get("context")
        if not isinstance(ctx, dict):
            ctx = {}
        env = ctx.get("environment")
        bkey = next(iter(self.targets(vk, "context.baseline_ref")), None)
        if (nonempty(env) and env != self.environment) or (bkey and self.baseline and bkey != self.baseline):
            state = "different"
        elif ctx.get("external_description") and not ctx.get("baseline_ref"):
            state = "external_description"
        elif self.historical and ctx.get("baseline_ref") and (not bkey or not self.baseline):
            state = "historical_context_unavailable"
        elif not nonempty(env) or not self.baseline or not bkey:
            state = "unspecified"
        else:
            state = "exact_match"
        return result(
            state,
            "structured-context",
            [vk] + [b for b in (bkey, self.baseline) if b],
            "Compare the recorded environment and resolved baseline revision only.",
            recorded=ctx,
        )

    def verification(self, vk, level):
        v = self.nodes[vk]
        context = self.context(vk)
        evidence = []
        for e in self.outgoing[vk, "evidence_refs"]:
            ev = e["target"]
            evidence.append(
                {
                    "record": ev,
                    "target_id": e["target_id"],
                    "resolution": e["resolution"],
                    "location": self.nodes[ev].get("location") if ev else None,
                    "availability": "unknown",
                    "supersedes": self.outgoing[ev, "supersedes_ref"] if ev else [],
                    "superseded_by": self.incoming[ev, "supersedes_ref"] if ev else [],
                }
            )
        evkeys = [e["record"] for e in evidence if e["record"]]
        evstate = "missing" if not evidence else "linked" if len(evkeys) == len(evidence) else "unresolved"
        return result(
            level,
            "verification-target",
            [vk, *self.targets(vk, "target_refs")],
            "Only an explicit use-case target records an end-to-end check.",
            record=vk,
            target_level=level,
            targets=self.outgoing[vk, "target_refs"],
            result=v.get("result"),
            reason=v.get("reason"),
            context_match=context["state"],
            context=context,
            evidence=evidence,
            evidence_coverage=result(
                evstate,
                "verification-evidence",
                [vk, *evkeys],
                "Only evidence record links are checked. External locations are never fetched.",
            ),
            supersedes=self.outgoing[vk, "supersedes_ref"],
            superseded_by=self.incoming[vk, "supersedes_ref"],
            freshness="not_evaluated",
            limitations=v.get("limitations", []),
        )

    def capability(self, ck):
        c = self.nodes[ck]
        links = self.outgoing[ck, "asset_refs"] + [
            e for e in self.incoming[ck, "capability_refs"] if self.nodes[e["source"]]["type"] == "asset"
        ]
        assets = self.targets(ck, "asset_refs") | self.sources([ck], "capability_refs", "asset")
        active = sorted((a for a in assets if self.nodes[a].get("status") == "active"), key=sort_id)
        state = c.get("status")
        impl = state
        if state == "implemented":
            if active:
                impl = "declared"
            elif any(not e["target"] for e in links):
                impl = "historical_context_unavailable" if self.historical else "unresolved"
            else:
                impl = "missing"
        return result(
            state,
            "capability-state",
            [ck],
            "The capability record supplies its status and gap reason.",
            record=ck,
            reason=c.get("gap_reason"),
            implementation=impl,
            implementation_coverage=result(
                impl,
                "active-implementation",
                [ck, *assets],
                "An implemented capability needs an active asset linked from either side.",
                active_assets=active,
            ),
            assets=sorted(assets, key=sort_id),
            asset_connections=links,
        )

    def declarations(self, uk):
        eligible = []
        for ak in sorted(self.sources([uk], "use_case_ref", "coverage_assertion"), key=sort_id):
            a = self.nodes[ak]
            if (
                a["id"] in self.invalid
                or a.get("environment") != self.environment
                or self.scope not in self.targets(ak, "scope_ref")
            ):
                continue
            eligible.append(a)
        corrected = {a.get("supersedes_ref") for a in eligible if isinstance(a.get("supersedes_ref"), str)}
        return [a for a in eligible if a["id"] not in corrected]

    def categories(self, uk, caps, declarations):
        categories = {}
        for category in CATEGORIES:
            linked = [(c, a) for c in caps for a in c["assets"] if self.nodes[a].get("kind") == category]
            active = {a for c, a in linked if self.nodes[a].get("status") == "active"}
            gaps = {c["state"] for c, a in linked if c["state"] in ("blocked", "missing")}
            assertions = [
                a
                for a in declarations
                if a.get("assertion_kind") == "category_applicability" and a.get("category") == category
            ]
            values = {a["value"] for a in assertions}
            if len(values) > 1 or (active and "not_applicable" in values):
                state = "conflicting_assertions"
            elif active:
                state = "connected"
            elif "not_applicable" in values:
                state = "not_applicable"
            elif "blocked" in gaps:
                state = "blocked"
            elif "missing" in gaps or "applicable" in values:
                state = "missing"
            else:
                state = "not_declared"
            refs = [
                self.scope,
                uk,
                *[key(a) for a in assertions],
                *[a for c, a in linked],
                *[c["record"] for c, a in linked],
            ]
            categories[category] = result(
                state,
                "category-applicability",
                refs,
                "Use active asset links and declarations for this scope, use case and environment.",
                active_assets=sorted(active, key=sort_id),
                assertions=[
                    {
                        "record": key(a),
                        "value": a["value"],
                        "reason": a["reason"],
                        "recorded_by": a["recorded_by"],
                    }
                    for a in assertions
                ],
            )
        return categories

    def recovery(self, uk, declarations):
        u = self.nodes[uk]
        checks = []
        refs = [uk, self.scope]
        for a in declarations:
            if a.get("assertion_kind") != "recovery_verification":
                continue
            edge = self.outgoing[key(a), "verification_ref"][0]
            vk = edge["target"]
            details = self.verification(vk, "operator_declared_recovery") if vk else {"result": None}
            checks.append(
                dict(
                    details,
                    assertion=key(a),
                    verification=vk,
                    reference=a["verification_ref"],
                    declaration_reason=a["reason"],
                    recorded_by=a["recorded_by"],
                    resolution=edge["resolution"],
                )
            )
            refs.append(key(a))
            if vk:
                refs.append(vk)
        if u.get("failure_recovery"):
            state = (
                "defined_and_recovery_check_declared" if checks else "defined_but_no_recovery_check_declared"
            )
        elif nonempty(u.get("failure_recovery_reason")):
            state = "conflicting_assertions" if checks else "not_applicable_with_reason"
        else:
            state = "missing_recovery_definition"
        return result(
            state,
            "recovery-verification",
            refs,
            "Recovery roles are operator declarations.",
            reason=u.get("failure_recovery_reason"),
            verifications=checks,
        )

    def use_case(self, uk):
        u = self.nodes[uk]
        errors = [
            d
            for d in validate_record(u, self.unique)
            if d["severity"] == "error" and d["field"] != "capability_refs"
        ]
        defined = (
            all(nonempty(u.get(x)) for x in ("actor", "goal"))
            and u.get("entry_points")
            and u.get("acceptance_criteria")
            and (u.get("failure_recovery") or nonempty(u.get("failure_recovery_reason")))
        )
        definition = "invalid" if errors else "complete" if defined else "incomplete"
        capkeys = self.targets(uk, "capability_refs")
        caps = [self.capability(ck) for ck in sorted(capkeys, key=sort_id)]
        assets = {a for c in caps for a in c["assets"]}
        extra = self.sources([uk], "use_case_refs", "capability") - capkeys
        requirements = self.sources([uk], "use_case_refs", "requirement")
        for ck in capkeys:
            requirements.update(self.targets(ck, "requirement_refs"))
        relevant = {uk, *capkeys, *assets, *requirements}
        findings = self.sources(relevant, "affected_refs", "finding")
        changes = self.sources(requirements | findings, "addresses_refs", "change")
        related = relevant | findings
        linked = [
            e for k in sorted(findings | changes, key=sort_id) for e in self.outgoing[k, "verification_refs"]
        ]
        vkeys = self.sources(related, "target_refs", "verification") | {
            e["target"] for e in linked if e["target"]
        }
        checks = []
        for vk in sorted(vkeys, key=sort_id):
            targets = self.targets(vk, "target_refs")
            if uk in targets:
                level = "direct_use_case"
            elif capkeys & targets:
                level = "required_capability"
            elif related & targets:
                level = "related_record"
            else:
                level = "linked_only"
            checks.append(self.verification(vk, level))
        declarations = self.declarations(uk)
        unresolved = [e for e in self.outgoing[uk, "capability_refs"] if not e["target"]]
        if unresolved:
            capstate = "historical_context_unavailable" if self.historical else "unresolved"
        elif not caps:
            capstate = "missing"
        elif any(c["state"] == "blocked" for c in caps):
            capstate = "blocked"
        elif any(c["state"] == "missing" for c in caps):
            capstate = "missing"
        else:
            capstate = "connected"
        direct = [c["record"] for c in checks if c["target_level"] == "direct_use_case"]
        if direct:
            verification_state = "recorded"
        elif self.historical:
            verification_state = "historical_context_unavailable"
        elif any(not e["target"] for e in linked):
            verification_state = "unresolved"
        else:
            verification_state = "none_recorded"

        def statuses(keys, field):
            return [
                {
                    "record": k,
                    "status": self.nodes[k].get("status"),
                    "connections": self.outgoing[k, field],
                    "verification_refs": self.outgoing[k, "verification_refs"],
                }
                for k in sorted(keys, key=sort_id)
            ]

        requirement_links = [
            e
            for rk in sorted(requirements, key=sort_id)
            for e in self.outgoing[rk, "use_case_refs"] + self.incoming[rk, "requirement_refs"]
            if e["target"] == uk or e["source"] in capkeys
        ]
        return {
            "record": uk,
            "title": u.get("title"),
            "status": u.get("status"),
            "requirement_connections": requirement_links,
            "definition": result(
                definition,
                "use-case-definition",
                [uk],
                "Check actor, goal, entry points, acceptance criteria and recovery behavior or reason.",
            ),
            "capability_coverage": result(
                capstate,
                "required-capability",
                [uk, *capkeys],
                "Only the use case's capability_refs field declares a requirement.",
                connections=self.outgoing[uk, "capability_refs"],
            ),
            "verification_coverage": result(
                verification_state,
                "direct-verification",
                [uk, *direct],
                "Only target_refs naming this use case count as direct checks.",
            ),
            "capabilities": caps,
            "one_sided_capabilities": sorted(extra, key=sort_id),
            "unresolved_capabilities": unresolved,
            "requirements": sorted(requirements, key=sort_id),
            "findings": statuses(findings, "affected_refs"),
            "changes": statuses(changes, "addresses_refs"),
            "verifications": checks,
            "categories": self.categories(uk, caps, declarations),
            "recovery": self.recovery(uk, declarations),
            "per_criterion_coverage": "unavailable",
            "freshness": "not_evaluated",
        }


def coverage(snap, scope_id, environment, baseline_id=None, policy=POLICY, only_use_case=None):
    if policy != POLICY:
        raise TafError("UNKNOWN_POLICY", "Unknown coverage policy.", 3)
    if not nonempty(environment):
        raise TafError("INVALID_INPUT", "Environment is required.", 3)
    sk, bk, baseline = selection(snap, scope_id, baseline_id)
    view = CoveragePolicy(snap, sk, environment, bk)
    included = view.outgoing[sk, "included_use_cases"]
    if only_use_case is not None:
        included = [e for e in included if only_use_case in (e["target_id"], e["target"])]
        if not included:
            raise TafError("USE_CASE_OUT_OF_SCOPE", "Use case is outside the selected scope.", 3)
    out = []
    for edge in included:
        if not edge["target"]:
            out.append(
                {
                    "use_case_id": edge["target_id"],
                    "resolution": edge["resolution"],
                    "definition": result(
                        edge["resolution"], "definition", [sk], "Use case revision could not be resolved."
                    ),
                }
            )
        else:
            out.append(view.use_case(edge["target"]))
    limitations = list(LIMITATIONS)
    if view.historical:
        limitations.append("Historical coverage includes only revisions pinned by the run.")
    return {
        "output_schema": "1.0",
        "domain_result": "coverage_reported",
        "policy": policy,
        "scope": revision(view.nodes[sk]),
        "target_context": {"environment": environment, "baseline": baseline, "baseline_resolved": bool(bk)},
        "snapshot": manifest(snap),
        "use_cases": out,
        "diagnostics": snap["diagnostics"],
        "unresolved_edges": view.unresolved,
        "limitations": limitations,
        "truncated": False,
    }
