"""Command adapters for impact, reuse, reassessment and release reports."""

from pathlib import Path

from . import applicability, graph, impact, readiness, reassessment, records
from .assessment import heads, require, select
from .core import TafError, load
from .freshness import POLICY, Evaluation

COMMANDS = {"impact", "verify", "applicability", "reassess", "freshness", "assess", "report", "schema"}


def register(subs, options):
    def context(p):
        p.add_argument("--scope", required=True)
        p.add_argument("--environment", required=True)
        p.add_argument("--baseline", required=True)
        p.add_argument("--configuration", help="Recorded configuration identity")

    def action(name, verb):
        p = subs.add_parser(name)
        q = p.add_subparsers(dest="action", required=True).add_parser(verb)
        options(q)
        return q

    p = action("verify", "record")
    p.add_argument("--file", required=True)
    p.add_argument(
        "--scope",
        required=True,
        help="Confirm the observed verification against this current scope and its model",
    )
    p = subs.add_parser("impact", help="Compare two baselines or preview working-tree and Git changes")
    options(p)
    p.add_argument("--from", dest="source")
    p.add_argument("--to")
    p.add_argument("--from-rev")
    p.add_argument("--to-rev")
    p.add_argument("--working-tree", action="store_true")
    p.add_argument("--source-run")
    p.add_argument("--scope")
    p.add_argument("--environment")
    p.add_argument("--signals")
    p.add_argument("--configuration", help="Nonsecret configuration label for the reassessment")
    p.add_argument("--record", action="store_true")
    actions = p.add_subparsers(dest="action")
    show = actions.add_parser("show")
    options(show, True)
    show.add_argument("id")
    listing = actions.add_parser("list")
    options(listing, True)
    listing.add_argument("--scope")
    p = subs.add_parser("applicability", help="Record or inspect a scoped evidence review")
    actions = p.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add")
    options(add)
    add.add_argument("--file", required=True)
    show = actions.add_parser("show")
    options(show)
    show.add_argument("id")
    p = action("reassess", "plan")
    p.add_argument("--impact", required=True)
    p = subs.add_parser("freshness", help="Check evidence and outstanding impacts")
    options(p)
    p.add_argument("--scope")
    p.add_argument("--baseline")
    p.add_argument("--environment")
    p.add_argument("--configuration")
    p.add_argument("--policy", help="Policy name or JSON file")
    p.add_argument("--as-of")
    q = p.add_subparsers(dest="action").add_parser("explain")
    options(q, True)
    context(q)
    for f in ("verification", "evidence", "target"):
        q.add_argument("--" + f, required=True)
    q.add_argument("--as-of")
    q.add_argument("--policy")
    p = subs.add_parser("assess", help="Evaluate release gates and record an immutable readiness snapshot")
    options(p)
    context(p)
    p.add_argument("--condition", action="append", default=[])
    p.add_argument("--run")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--supersedes")
    p = subs.add_parser("report", help="Retrieve stored reports without reinterpreting history")
    options(p)
    p.add_argument("--type", choices=("impact", "readiness", "applicability", "run"), required=True)
    p.add_argument("--scope")
    p.add_argument("--id")
    p = subs.add_parser("schema", help="Print the stored-record JSON Schema")
    options(p)


def execute(a, store):
    cmd = a.command
    if cmd == "verify":
        store.check()
        record = records.add(store, load(Path(a.file)), confirmed_scope=a.scope)
        return {
            "domain_result": "created",
            "record_refs": [record["id"]],
            "verification_basis": record["verification_basis"],
        }
    snap = graph.capture_snapshot(store)
    if cmd == "report" or (cmd in ("impact", "applicability") and a.action in ("show", "list")):
        kind = a.type if cmd == "report" else cmd
        if getattr(a, "id", None):
            record = select(heads(snap), a.id, kind)
            if getattr(a, "scope", None):
                require(
                    (record.get("scope_ref") or record.get("scope_snapshot") or {}).get("record_id")
                    == a.scope,
                    "Record belongs to another scope.",
                )
            return {"domain_result": "recorded", "record": record}
        values = [
            r
            for r in snap["nodes"].values()
            if r["type"] == kind
            and (
                not a.scope
                or (r.get("scope_ref") or r.get("scope_snapshot") or {}).get("record_id") == a.scope
            )
        ]
        return {"domain_result": "recorded", "records": values, "diagnostics": snap["diagnostics"]}
    if cmd == "impact":
        revisions = (a.from_rev, a.to_rev) if a.from_rev or a.to_rev else None
        return impact.analyze(
            store,
            snap,
            a.scope,
            a.environment,
            a.source,
            a.to,
            working_tree=a.working_tree,
            source_run=a.source_run,
            signals=load(Path(a.signals)) if a.signals else None,
            revisions=revisions,
            configuration=a.configuration,
            record=a.record,
        )
    if cmd == "applicability":
        record = applicability.add(store, snap, load(Path(a.file)))
        return {"domain_result": "created", "record_refs": [record["id"]], "record": record}
    if cmd == "reassess":
        plan = reassessment.plan(store, snap, a.impact)
        return {
            "domain_result": "review_required" if plan["inputs_changed"] else "plan_generated",
            "plan": plan,
            "diagnostics": snap["diagnostics"],
        }
    if cmd == "freshness":
        policy = None if not a.policy or a.policy == POLICY else load(Path(a.policy))
        ev = Evaluation(
            store,
            snap,
            a.scope,
            a.baseline,
            a.environment,
            as_of=a.as_of,
            policy=policy,
            configuration=a.configuration,
        )
        return ev.report(
            getattr(a, "verification", None), getattr(a, "evidence", None), getattr(a, "target", None)
        )
    if cmd == "assess":
        return readiness.assess(
            store,
            snap,
            a.scope,
            a.baseline,
            a.environment,
            conditions=a.condition,
            run_id=a.run,
            configuration=a.configuration,
            preview=a.preview,
            supersedes=a.supersedes,
        )
    raise TafError("INVALID_INPUT", "Unsupported assessment operation.", 3)


def extend_coverage(store, snap, report, a):
    require(
        not a.historical,
        "Historical coverage is pinned. Use taf report to inspect an earlier freshness assessment.",
    )
    ev = Evaluation(store, snap, a.scope, a.baseline, a.environment, configuration=a.configuration)
    report["output_schema"] = "1.1"
    report["freshness_evaluation"] = {
        "evaluated_at": ev.when.isoformat(),
        "worktree": ev.live,
        "policy_digest": ev.policy_digest,
    }
    report["limitations"] = [l for l in report["limitations"] if "freshness" not in l]
    report["limitations"].append("Applicability does not establish substantive correctness.")
    for row in report["use_cases"]:
        if "record" not in row:
            continue
        uid = row["record"].split("@")[0]
        relevant = {
            uid,
            *[r["record"].split("@")[0] for r in row["capabilities"] + row["findings"]],
            *[asset.split("@")[0] for c in row["capabilities"] for asset in c["assets"]],
            *[r.split("@")[0] for r in row["requirements"]],
        }
        states = []
        for check in row["verifications"] + row["recovery"]["verifications"]:
            if not check.get("record"):
                continue
            v = ev.records[check["record"].split("@")[0]]
            targets = [t for t in v["target_refs"] if t in relevant]
            details = [ev.check(v, ev.records[t]) for t in targets]
            check["freshness"] = details
            states.extend(item["state"] for item in details)
        row["freshness"] = {"states": sorted(set(states)), "evaluated": bool(states)}
    return report


def format_result(report):
    lines = [report["domain_result"].upper() + "  " + ", ".join(report.get("record_refs", []))]
    if "assessment" in report:
        r = report["assessment"]
        lines.append(
            f"{r['scope_ref']['record_id']}  {r['target_baseline_ref']['record_id']}  {r['environment']}"
        )
        lines.extend(f"  {g['key']}  {g['state']}" for g in r["gates"])
        lines.extend("Blocker  " + b for b in r["blockers"])
        lines.extend("Condition  " + b for b in r["conditions"])
        lines.extend(r["limitations"])
    if "impact" in report:
        r = report["impact"]
        lines.append(f"{r['comparison_state']}  {r['recommended_level']}")
        for c in r["changes"]:
            lines.append(f"  {c['change_key']}  {c['kind']}  {c.get('path', {}).get('value', '')}")
        for a in r["assessments"]:
            lines.append(f"  {a['subject_ref']['record_id']}  {a['classification']}  {a['basis']}")
        lines.extend("Unknown  " + i["code"] for i in r["unknown_items"])
    if "plan" in report:
        p = report["plan"]
        lines.append(p["recommended_level"] + "  " + p["plan_digest"])
        for a in p["required_actions"]:
            lines.append(f"  {a['action_key']}  {a['kind']}  {a['subject_ref']['record_id']}  {a['reason']}")
    for c in report.get("checks", []):
        lines.append(
            f"{c['verification_ref']['record_id']}  {c['target_ref']['record_id']}  {c['result']}  {c['state']}"
        )
        for e in c["evidence"]:
            lines.append(
                f"  {e['evidence_ref']['record_id']}  {e['integrity']}  {e['state']}  "
                + ", ".join(e["reason_codes"])
            )
    for d in report.get("diagnostics", []):
        lines.append(d["code"] + "  " + d["message"])
    return "\n".join(lines)
