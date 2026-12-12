"""Increment 4 traceability and recorded-coverage acceptance tests."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_model import make

from taf import assertions, coverage, graph, records, runs
from taf.core import Store, TafError, initialize, lock, repo
from taf.model import REFS


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        initialize(*repo(self.root))
        self.store = Store(self.root)
        self.u = self.add("use_case")
        self.c = self.add("capability", use_case_refs=[self.u["id"]])
        self.c = self.move(self.c, "missing")
        self.u = self.edit(self.u, capability_refs=[self.c["id"]])
        self.u = self.move(self.u, "active")
        self.a = self.add("asset", capability_refs=[self.c["id"]])
        self.a = self.move(self.a, "active")
        self.c = self.edit(self.c, asset_refs=[self.a["id"]])
        self.c = self.move(self.c, "implemented")
        scope = self.store.read("SCP-001")
        scope = self.edit(
            scope,
            objective="Release",
            purpose_kind="use_case_assessment",
            included_use_cases=[self.u["id"]],
            target_environments=["local"],
        )
        self.scope = self.move(scope, "active")
        self.e = self.add("evidence")
        self.f = self.add("finding", evidence_refs=[self.e["id"]], affected_refs=[self.u["id"], self.a["id"]])
        self.f = self.move(self.f, "confirmed")
        self.v = self.add(
            "verification",
            target_refs=[self.u["id"], self.f["id"]],
            evidence_refs=[self.e["id"]],
            context={"baseline_ref": "BASE-001", "environment": "local"},
        )

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, k, **kw):
        return records.add(self.store, make(k, **kw))

    def edit(self, r, **kw):
        return records.update(self.store, r["id"], dict(r, **kw), r["record_version"])

    def move(self, r, to, **kw):
        return records.transition(self.store, r["id"], to, "test", r["record_version"], **kw)

    def snap(self):
        return graph.capture_snapshot(self.store)

    def report(self):
        return coverage.coverage(self.snap(), self.scope["id"], "local", "BASE-001")

    def assertion(self, **kw):
        v = {
            "type": "coverage_assertion",
            "title": "Declaration",
            "assertion_kind": "category_applicability",
            "scope_ref": self.scope["id"],
            "use_case_ref": self.u["id"],
            "environment": "local",
            "category": "mode",
            "value": "not_applicable",
            "reason": "One mode",
            "recorded_by": "owner",
        }
        v.update(kw)
        return assertions.add(self.store, v)

    def test_registry_covers_model_refs(self):
        self.assertEqual(
            {(k, f) for k, fields in REFS.items() for f in fields},
            {(k, f) for k, fields in graph.REL.items() for f in fields},
        )

    def test_graph_source_and_reverse(self):
        t = graph.traverse(self.snap(), self.c["id"], "both", 2)
        self.assertTrue(
            any(e["source_field"] == "capability_refs" and e["basis"] == "explicit" for e in t["edges"])
        )
        self.assertTrue(any(e["traversal_direction"] == "reverse" for e in t["edges"]))
        self.assertEqual(len({n["id"] for n in t["nodes"]}), len(t["nodes"]))

    def test_shared_asset_does_not_create_fix_edge(self):
        change = self.add("change", affected_asset_refs=[self.a["id"]])
        edges = graph.build_graph(self.snap())
        self.assertFalse(
            any(e["source"].startswith(change["id"] + "@") and e["target_id"] == self.f["id"] for e in edges)
        )

    def test_depth_limits_and_cycles(self):
        t = graph.traverse(self.snap(), self.u["id"], "both", 1, 2, 2)
        self.assertTrue(t["truncated"])
        self.assertLessEqual(len(t["nodes"]), 2)
        self.assertLessEqual(len(t["edges"]), 2)

    def test_coverage_context_and_target_level(self):
        r = self.report()["use_cases"][0]
        self.assertEqual(r["verifications"][0]["target_level"], "direct_use_case")
        self.assertEqual(r["verifications"][0]["context_match"], "exact_match")
        self.assertEqual(r["verifications"][0]["freshness"], "not_evaluated")
        self.assertEqual(r["per_criterion_coverage"], "unavailable")
        self.assertEqual(r["capabilities"][0]["implementation"], "declared")

    def test_different_context_and_conflicting_verification(self):
        self.add(
            "verification",
            target_refs=[self.u["id"]],
            evidence_refs=[self.e["id"]],
            result="fail",
            context={"external_description": "other", "environment": "production"},
        )
        checks = self.report()["use_cases"][0]["verifications"]
        self.assertEqual({c["result"] for c in checks}, {"pass", "fail"})
        self.assertIn("different", {c["context_match"] for c in checks})

    def test_related_asset_check_not_direct(self):
        v = self.add("verification", target_refs=[self.a["id"]], evidence_refs=[self.e["id"]])
        checks = self.report()["use_cases"][0]["verifications"]
        self.assertEqual(
            next(x for x in checks if x["record"].startswith(v["id"] + "@"))["target_level"], "related_record"
        )

    def test_assertion_scope_category_and_conflict(self):
        first = self.assertion()
        r = self.report()["use_cases"][0]
        self.assertEqual(r["categories"]["mode"]["state"], "not_applicable")
        self.assertion(value="applicable")
        r = self.report()["use_cases"][0]
        self.assertEqual(r["categories"]["mode"]["state"], "conflicting_assertions")
        with self.assertRaises(TafError):
            records.update(self.store, first["id"], first, 1)

    def test_recovery_declaration(self):
        self.u = self.edit(
            self.u,
            failure_recovery=[{"condition": "interrupt", "expected_behavior": "resume"}],
            failure_recovery_reason=None,
        )
        item = self.assertion(
            assertion_kind="recovery_verification", category=None, value=None, verification_ref=self.v["id"]
        )
        r = self.report()["use_cases"][0]["recovery"]
        self.assertEqual(r["verifications"][0]["assertion"], graph.key(item))
        self.assertEqual(r["state"], "defined_and_recovery_check_declared")
        self.assertEqual(r["verifications"][0]["result"], "pass")

    def test_bad_assertion_scope_rejected(self):
        with self.assertRaises(TafError):
            self.assertion(scope_ref="SCP-999")

    def test_historical_multiple_versions_unpinned_and_no_head_substitution(self):
        snap = self.snap()
        first = copy.deepcopy(self.f)
        second = dict(first, record_version=first["record_version"] + 1)
        snap["mode"] = "historical_run"
        snap["nodes"][graph.key(second)] = second
        snap["versions"][first["id"]] = [graph.key(first), graph.key(second)]
        self.assertEqual(graph.resolve(snap, first["id"])[1], "ambiguous_historical_revision")
        self.assertEqual(graph.resolve(snap, "FND-999")[1], "historical_context_unavailable")
        self.assertEqual(graph.resolve(snap, first["id"], first["record_version"])[0], graph.key(first))

    def test_no_category_declaration_and_unverified_recovery(self):
        self.u = self.edit(
            self.u,
            failure_recovery=[{"condition": "interrupt", "expected_behavior": "resume"}],
            failure_recovery_reason=None,
        )
        result = self.report()["use_cases"][0]
        self.assertEqual(result["recovery"]["state"], "defined_but_no_recovery_check_declared")
        self.assertEqual(result["categories"]["mode"]["state"], "not_declared")

    def test_assertion_supersession_is_explicit_and_scoped(self):
        first = self.assertion()
        second = self.assertion(value="applicable", supersedes_ref=first["id"])
        result = self.report()["use_cases"][0]["categories"]["mode"]
        self.assertEqual(result["state"], "missing")
        self.assertEqual(result["assertions"][0]["record"], second["id"] + "@1")
        with self.assertRaises(TafError):
            self.assertion(category="skill", supersedes_ref=first["id"])

    def test_snapshot_is_read_only_and_lock_respected(self):
        before = {
            p.relative_to(self.store.base): p.read_bytes() for p in self.store.base.rglob("*") if p.is_file()
        }
        graph.traverse(self.snap(), self.u["id"])
        self.report()
        self.assertEqual(self.cli("trace", self.u["id"])[0], 0)
        self.assertEqual(self.cli("coverage", "--scope", self.scope["id"], "--environment", "local")[0], 0)
        after = {
            p.relative_to(self.store.base): p.read_bytes() for p in self.store.base.rglob("*") if p.is_file()
        }
        self.assertEqual(before, after)
        with lock(self.store.base / "locks" / "store.lock"):
            with self.assertRaises(TafError) as err:
                self.snap()
            self.assertEqual(err.exception.exit_code, 2)

    def test_unresolved_draft(self):
        u = self.add("use_case", capability_refs=["CAP-999"])
        t = graph.traverse(self.snap(), u["id"])
        self.assertTrue(any(e["resolution"] == "missing_target" for e in t["edges"]))
        self.assertTrue(any(d["severity"] == "incomplete" for d in t["diagnostics"]))

    def test_implemented_capability_without_active_asset_reports_gap(self):
        self.a = self.move(self.a, "blocked")
        r = self.report()["use_cases"][0]
        self.assertEqual(r["capabilities"][0]["implementation"], "missing")

    def test_unverified_use_case_reports_missing_capability(self):
        u = self.add("use_case", capability_refs=[])
        scope = self.edit(self.scope, purpose_kind="discovery", included_use_cases=[u["id"]])
        out = coverage.coverage(self.snap(), scope["id"], "local", "BASE-001")
        self.assertEqual(out["use_cases"][0]["capability_coverage"]["state"], "missing")
        self.assertEqual(out["use_cases"][0]["verification_coverage"]["state"], "none_recorded")

    def test_ambiguous_historical_reference_is_not_guessed(self):
        ch = self.add("change", addresses_refs=[self.f["id"]])
        snap = self.snap()
        original = snap["nodes"][graph.key(self.f)]
        other = dict(original, record_version=original["record_version"] + 1)
        snap["mode"] = "historical_run"
        snap["nodes"][graph.key(other)] = other
        snap["versions"][self.f["id"]] = [graph.key(original), graph.key(other)]
        edge = next(
            e
            for e in graph.build_graph(snap)
            if e["source"].startswith(ch["id"] + "@") and e["source_field"] == "addresses_refs"
        )
        self.assertIsNone(edge["target"])
        self.assertEqual(edge["resolution"], "ambiguous_historical_revision")

    def test_snapshot_detects_corrupt_individual_record(self):
        path = self.store.path(self.a["id"]) / "revisions" / f"{self.a['record_version']:06d}.json"
        path.write_text("not json")
        snap = self.snap()
        self.assertTrue(any(d["code"] == "CORRUPT_RECORD" for d in snap["diagnostics"]))
        self.assertIn(graph.key(self.u), snap["nodes"])

    def test_requirement_linked_from_capability_is_included(self):
        req = self.add("requirement")
        self.c = self.edit(self.c, requirement_refs=[req["id"]])
        out = self.report()["use_cases"][0]
        self.assertIn(graph.key(req), out["requirements"])

    def test_cli_trace_coverage_and_assertion(self):
        code, out = self.cli("trace", self.u["id"])
        self.assertEqual(code, 0, out)
        self.assertEqual(out["domain_result"], "trace_reported")
        code, out = self.cli(
            "coverage", "--scope", self.scope["id"], "--environment", "local", "--baseline", "BASE-001"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(out["policy"], coverage.POLICY)
        code, out = self.cli(
            "coverage",
            "explain",
            "--scope",
            self.scope["id"],
            "--use-case",
            self.u["id"],
            "--environment",
            "local",
        )
        self.assertEqual(code, 0, out)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "assertion.json"
            path.write_text(
                json.dumps(
                    {
                        "type": "coverage_assertion",
                        "title": "Mode",
                        "status": "recorded",
                        "assertion_kind": "category_applicability",
                        "scope_ref": self.scope["id"],
                        "use_case_ref": self.u["id"],
                        "environment": "local",
                        "category": "mode",
                        "value": "not_applicable",
                        "reason": "One mode",
                        "recorded_by": "owner",
                    }
                )
            )
            code, out = self.cli("coverage", "assertion", "add", "--file", str(path))
            self.assertEqual(code, 0, out)
            self.assertEqual(out["record_refs"], ["COV-001"])

    def cli(self, *args, human=False):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        opts = [] if human or "--json" in args else ["--json"]
        if "--project" not in args:
            opts += ["--project", str(self.root)]
        process = subprocess.run(
            [sys.executable, "-m", "taf.cli", *args, *opts],
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertTrue(process.stdout, process.stderr)
        return process.returncode, process.stdout if human else json.loads(process.stdout)

    def test_trace_paths_backed_by_original_fields(self):
        change = self.add("change", addresses_refs=[self.f["id"]], verification_refs=[self.v["id"]])
        snap = self.snap()
        path = graph.traverse(snap, self.u["id"], "outgoing", 3, target=self.a["id"])["paths"][0]
        self.assertEqual(
            [(e["source"], e["source_field"], e["target"]) for e in path],
            [
                (graph.key(self.u), "capability_refs", graph.key(self.c)),
                (graph.key(self.c), "asset_refs", graph.key(self.a)),
            ],
        )
        incoming = graph.traverse(snap, self.f["id"], "incoming", 1, target=change["id"])
        self.assertEqual(len(incoming["paths"]), 1)
        e = incoming["paths"][0][0]
        self.assertEqual(
            (e["source"], e["source_field"], e["traversal_direction"]),
            (graph.key(change), "addresses_refs", "reverse"),
        )
        self.assertEqual(graph.traverse(snap, self.f["id"], "outgoing", 3, target=change["id"])["paths"], [])
        code, out = self.cli("trace", change["id"], "--to", self.e["id"], "--direction", "outgoing")
        self.assertEqual(code, 0, out)
        self.assertTrue(
            any(
                [e["source_field"] for e in path] == ["verification_refs", "evidence_refs"]
                for path in out["paths"]
            )
        )
        self.assertEqual(out["snapshot"]["mode"], "current_record_heads")

    def test_related_only_does_not_count_as_end_to_end(self):
        asset_check = self.add("verification", target_refs=[self.a["id"]], evidence_refs=[self.e["id"]])
        other = self.add("use_case", capability_refs=[self.c["id"]])
        self.scope = self.edit(self.scope, purpose_kind="discovery", included_use_cases=[other["id"]])
        row = self.report()["use_cases"][0]
        self.assertEqual(row["verification_coverage"]["state"], "none_recorded")
        related = next(c for c in row["verifications"] if c["record"] == graph.key(asset_check))
        self.assertEqual(related["target_level"], "related_record")

    def test_one_sided_links_and_normalized_assets(self):
        extra = self.add("capability", use_case_refs=[self.u["id"]])
        asset = self.move(self.add("asset", capability_refs=[self.c["id"]]), "active")
        row = self.report()["use_cases"][0]
        self.assertEqual(row["one_sided_capabilities"], [graph.key(extra)])
        self.assertEqual([c["record"] for c in row["capabilities"]], [graph.key(self.c)])
        self.assertEqual(row["capabilities"][0]["assets"], [graph.key(self.a), graph.key(asset)])
        links = row["capabilities"][0]["asset_connections"]
        self.assertEqual(len(links), 3)
        self.assertEqual([e["source"] for e in links if e["one_sided"]], [graph.key(asset)])
        t = graph.traverse(self.snap(), extra["id"], "outgoing", 1)
        self.assertTrue(t["edges"][0]["one_sided"])
        self.assertEqual(self.store.read(self.u["id"]), self.u)

    def test_invalid_active_reference_retains_independent_records_and_exit_one(self):
        path = self.store.path(self.u["id"]) / "revisions" / f"{self.u['record_version']:06d}.json"
        path.write_text(
            json.dumps(dict(self.u, capability_refs=[self.c["id"], "EVD-999", "CAP-888", self.a["id"]]))
        )
        code, out = self.cli("coverage", "--scope", self.scope["id"], "--environment", "local")
        self.assertEqual(code, 1, out)
        self.assertEqual(out["execution_status"], "completed")
        self.assertTrue({"REFERENCE_TYPE", "REF_NOT_FOUND"} <= {d["code"] for d in out["diagnostics"]})
        row = out["use_cases"][0]
        self.assertEqual(row["capabilities"][0]["record"], graph.key(self.c))
        bad = {e["target_id"]: e["resolution"] for e in row["unresolved_capabilities"]}
        self.assertEqual(
            bad, {"EVD-999": "wrong_type", "CAP-888": "missing_target", self.a["id"]: "wrong_type"}
        )

    def test_actual_cycles_and_all_traversal_limits(self):
        snap = self.snap()
        complete = graph.traverse(snap, self.u["id"], "outgoing", 10)
        self.assertIn(graph.key(self.u), complete["revisited_nodes"])
        self.assertFalse(complete["truncated"])
        for option, reason in [("max_nodes", "node_limit"), ("max_edges", "edge_limit"), ("depth", "depth")]:
            with self.subTest(limit=option):
                kwargs = {"depth": 6, option: 1}
                partial = graph.traverse(snap, self.u["id"], **kwargs)
                self.assertTrue(partial["truncated"])
                self.assertIn(reason, partial["truncation_reasons"])
                self.assertEqual(partial, graph.traverse(snap, self.u["id"], **kwargs))

    def test_check_results_context_and_supersession(self):
        old = self.add(
            "verification", target_refs=[self.c["id"]], result="fail", evidence_refs=[self.e["id"]]
        )
        ev = self.add(
            "evidence",
            location={"kind": "external_uri", "uri": "https://example.invalid/log"},
            supersedes_ref=self.e["id"],
        )
        new = self.add(
            "verification", target_refs=[self.c["id"]], supersedes_ref=old["id"], evidence_refs=[ev["id"]]
        )
        row = self.report()["use_cases"][0]
        first, second = row["verifications"][1:]
        self.assertEqual([first["result"], second["result"]], ["fail", "pass"])
        self.assertEqual(first["target_level"], "required_capability")
        self.assertEqual(first["context_match"], "external_description")
        self.assertEqual(first["superseded_by"][0]["source"], graph.key(new))
        self.assertEqual(second["supersedes"][0]["target"], graph.key(old))
        self.assertEqual(second["evidence"][0]["availability"], "unknown")
        self.assertEqual(second["evidence"][0]["supersedes"][0]["target"], graph.key(self.e))
        self.assertEqual(second["evidence_coverage"]["state"], "linked")

    def test_assertions_match_exact_versions_and_reject_invalid_input(self):
        item = self.assertion()
        stage = coverage.coverage(self.snap(), self.scope["id"], "stage")
        self.assertEqual(stage["use_cases"][0]["categories"]["mode"]["state"], "not_declared")
        self.u = self.edit(self.u, title="Prepare release")
        self.assertEqual(self.report()["use_cases"][0]["categories"]["mode"]["state"], "not_declared")
        self.assertion()
        self.scope = self.edit(self.scope, objective="Another scope revision")
        self.assertEqual(self.report()["use_cases"][0]["categories"]["mode"]["state"], "not_declared")
        for args in (
            {"supersedes_ref": item["id"]},
            {"supersedes_ref": {}},
            {"reason": " "},
            {"metadata": []},
            {"scope_ref": self.u["id"]},
            {"use_case_ref": {"record_id": self.u["id"], "record_version": 999}},
            {
                "assertion_kind": "recovery_verification",
                "verification_ref": self.e["id"],
                "value": None,
                "category": None,
            },
        ):
            with self.subTest(args=args), self.assertRaises(TafError):
                self.assertion(**args)
        self.assertEqual(len(self.store.ids("coverage_assertion", "COV")), 2)
        self.assertEqual(records.validate(self.store)["domain_result"], "valid")

    def test_cli_exit_codes_and_explain_output(self):
        args = (
            "coverage",
            "explain",
            "--scope",
            self.scope["id"],
            "--environment",
            "local",
            "--use-case",
            self.u["id"],
        )
        code, info = self.cli(*args, "--baseline", "BASE-001")
        self.assertEqual(code, 0)
        self.assertEqual(info["command"], "taf coverage explain")
        self.assertTrue(
            {"snapshot", "output_schema", "policy", "limitations", "truncated", "diagnostics"} <= info.keys()
        )
        code, summary = self.cli(*args, "--baseline", "BASE-001", human=True)
        for text in (
            graph.key(self.v),
            "pass recorded",
            "exact_match",
            graph.key(self.e),
            "Only target_refs",
            "freshness",
        ):
            self.assertIn(text, summary)
        with lock(self.store.base / "locks/store.lock"):
            self.assertEqual(self.cli("trace", self.u["id"])[0], 2)
        for invalid in (
            ("trace", self.u["id"], "--depth", "65"),
            ("trace", self.u["id"], "--historical"),
            ("coverage", "--scope", self.scope["id"]),
            (*args, "--policy", "unknown"),
        ):
            self.assertEqual(self.cli(*invalid)[0], 3)
        (self.store.base / "manifest.json").write_text("invalid")
        self.assertEqual(self.cli(*args)[0], 4)

    def complete_run(self, reviewed):
        # An operator-reported No-Go is a valid completed historical run.
        r = runs.start(
            self.store, "scoped_assessment", self.scope["id"], "BASE-001", "Review release", "local"
        )
        r = runs.checkpoint(self.store, r["id"], {"reason": "checkpoint"}, r["record_version"])
        for gate in runs.GATES:
            if gate != "initiate":
                r = runs.set_gate(
                    self.store,
                    r["id"],
                    gate,
                    "blocked",
                    "Open finding",
                    r["record_version"],
                    {"blocker_refs": [self.f["id"]], "next_action": "Inspect"},
                )
        report = {
            "recorded_recommendation": {"value": "no_go", "recommended_by": "owner", "rationale": "blocked"},
            "open_findings": [
                {
                    "finding_ref": self.f["id"],
                    "priority": "should_fix_during_beta",
                    "impact": "Broken",
                    "next_action": "repair",
                    "owner": "owner",
                }
            ],
            "unresolved_gates": [
                {"gate": g, "next_action": "Inspect", "owner": "owner"} for g in runs.GATES if g != "initiate"
            ],
            "omissions": [],
            "limitations": [],
            "reviewed_records": reviewed,
        }
        return runs.complete(self.store, r["id"], report, r["record_version"])

    def test_historical_coverage_missing_ambiguous_and_unpinned(self):
        older = coverage.revision(self.c)
        self.c = self.edit(self.c, title="Newer capability")
        run = self.complete_run([self.u["id"], older, self.c["id"], self.v["id"]])
        old_path = self.store.path(self.c["id"]) / "revisions" / f"{older['record_version']:06d}.json"
        old_path.unlink()
        snap = graph.capture_snapshot(self.store, run["id"])
        self.assertEqual(graph.resolve(snap, self.c["id"])[1], "ambiguous_historical_revision")
        self.assertEqual(
            graph.resolve(snap, older["record_id"], older["record_version"])[1], "missing_revision"
        )
        row = coverage.coverage(snap, self.scope["id"], "local")["use_cases"][0]
        self.assertEqual(row["capabilities"], [])
        self.assertEqual(row["unresolved_capabilities"][0]["resolution"], "ambiguous_historical_revision")
        self.assertEqual(
            row["verifications"][0]["evidence"][0]["resolution"], "historical_context_unavailable"
        )
        self.assertIn("MISSING_REVISION", {d["code"] for d in snap["diagnostics"]})
        edges = graph.build_graph(snap)
        self.assertTrue(any(e["source_field"] == "checkpoints[0].baseline_ref" for e in edges))
        self.assertTrue(any(e["source_field"] == "gates.design.events[0].blocker_refs[0]" for e in edges))
        self.assertTrue(any(e["source_field"] == "report.open_findings[0].finding_ref" for e in edges))

    def test_reference_release_journey(self):
        # Start with an independent use case, a missing capability and no checks.
        u = self.add(
            "use_case",
            acceptance_criteria=["Reports failures", "Preserves state"],
            failure_recovery=[{"condition": "interrupt", "expected_behavior": "resume"}],
            failure_recovery_reason=None,
        )
        req = self.add("requirement", use_case_refs=[u["id"]])
        cap = self.move(self.add("capability", requirement_refs=[req["id"]]), "missing")
        u = self.move(self.edit(u, capability_refs=[cap["id"]]), "active")
        self.scope = self.edit(self.scope, included_use_cases=[u["id"]])
        self.f = self.move(
            self.add("finding", affected_refs=[req["id"]], evidence_refs=[self.e["id"]]), "confirmed"
        )
        change = self.add("change", addresses_refs=[self.f["id"]])
        for state in ("planned", "in_progress", "completed"):
            change = self.move(change, state)
        row = self.report()["use_cases"][0]
        self.assertEqual(row["capability_coverage"]["state"], "missing")
        self.assertEqual(row["capabilities"][0]["reason"], cap["gap_reason"])
        self.assertEqual(row["changes"][0]["status"], "completed")
        self.assertEqual(row["findings"][0]["status"], "confirmed")
        self.assertEqual(row["verification_coverage"]["state"], "none_recorded")
        cap = self.move(cap, "blocked")
        self.assertEqual(self.report()["use_cases"][0]["capability_coverage"]["state"], "blocked")
        asset = self.move(self.add("asset", capability_refs=[cap["id"]]), "active")
        cap = self.move(self.edit(cap, asset_refs=[asset["id"]]), "implemented")
        v = self.add(
            "verification",
            target_refs=[self.f["id"], u["id"]],
            evidence_refs=[self.e["id"]],
            context={"environment": "local", "baseline_ref": "BASE-001"},
        )
        cov = self.assertion(
            use_case_ref=u["id"],
            assertion_kind="recovery_verification",
            category=None,
            value=None,
            verification_ref=v["id"],
        )
        run = self.complete_run([x["id"] for x in (u, req, cap, asset, change, v, self.e, cov)])
        self.f = self.move(self.f, "in_progress")
        self.scope = self.edit(self.scope, objective="new scope")
        self.assertEqual(self.report()["use_cases"][0]["findings"][0]["status"], "in_progress")
        self.assertEqual(
            self.report()["use_cases"][0]["recovery"]["state"], "defined_but_no_recovery_check_declared"
        )
        args = (
            "coverage",
            "--run",
            run["id"],
            "--historical",
            "--environment",
            "local",
            "--scope",
            self.scope["id"],
        )
        status, historical = self.cli(*args)
        self.assertEqual(status, 0, historical["diagnostics"])
        row = historical["use_cases"][0]
        self.assertEqual(row["findings"][0]["status"], "confirmed")
        self.assertEqual(row["requirements"], [graph.key(req)])
        self.assertEqual(row["capabilities"][0]["assets"], [graph.key(asset)])
        self.assertEqual(row["verification_coverage"]["state"], "recorded")
        self.assertEqual(row["recovery"]["state"], "defined_and_recovery_check_declared")
        check = row["recovery"]["verifications"][0]
        self.assertEqual(
            (check["result"], check["context_match"], check["freshness"]),
            ("pass", "exact_match", "not_evaluated"),
        )
        self.assertEqual(check["evidence"][0]["record"], graph.key(self.e))
        self.assertEqual(row["per_criterion_coverage"], "unavailable")
        self.assertEqual(self.cli(*args, "--baseline", "BASE-999")[0], 3)
        self.assertEqual(self.cli(*args, "--scope", graph.key(self.scope))[0], 3)
        # A corrupt mutable HEAD cannot erase an available historical revision.
        (self.store.path(self.scope["id"]) / "HEAD").write_text("invalid")
        self.assertEqual(self.cli(*args)[0], 0)

    def test_real_completed_run_preserves_old_finding_and_missing_pin(self):
        run = self.complete_run([self.u["id"], self.e["id"]])
        old = self.f
        changed = self.move(old, "in_progress")
        snap = graph.capture_snapshot(self.store, run["id"])
        self.assertEqual(graph.resolve(snap, old["id"]), (graph.key(old), "resolved"))
        self.assertNotIn(graph.key(changed), snap["nodes"])
        traced = graph.traverse(snap, old["id"], "both", 2)
        self.assertIn(graph.key(old), [n["key"] for n in traced["nodes"]])
        current = graph.traverse(self.snap(), run["id"], "outgoing")
        self.assertTrue(
            any(
                e["target_id"] == old["id"] and e["resolution"] == "outside_current_heads"
                for e in current["edges"]
            )
        )
        (self.store.path(old["id"]) / "revisions" / f"{old['record_version']:06d}.json").unlink()
        broken = graph.capture_snapshot(self.store, run["id"])
        self.assertIn("MISSING_REVISION", {d["code"] for d in broken["diagnostics"]})
        self.assertEqual(graph.resolve(broken, old["id"]), (None, "missing_revision"))
        self.assertNotIn(graph.key(changed), broken["nodes"])
        status, report = self.cli("trace", run["id"], "--run", run["id"], "--historical")
        self.assertEqual(status, 1)
        self.assertTrue(any(e["resolution"] == "missing_revision" for e in report["edges"]))

    def test_unresolved_verification_and_recovery_pin(self):
        self.edit(self.f, verification_refs=[self.v["id"]])
        self.u = self.edit(
            self.u,
            failure_recovery=[{"condition": "fail", "expected_behavior": "retry"}],
            failure_recovery_reason=None,
        )
        cov = self.assertion(
            assertion_kind="recovery_verification", category=None, value=None, verification_ref=self.v["id"]
        )
        (self.store.path(self.v["id"]) / "revisions/000001.json").unlink()
        ds = records.validate(self.store, cov["id"])["diagnostics"]
        self.assertIn("MISSING_REVISION", {d["code"] for d in ds})
        row = self.report()["use_cases"][0]
        self.assertEqual(row["verification_coverage"]["state"], "unresolved")
        self.assertFalse(row["verifications"])

    def test_nonterminal_run_and_operator_input(self):
        run = runs.start(self.store, "scoped_assessment", self.scope["id"], "BASE-001", "Review", "local")
        self.assertEqual(self.cli("trace", run["id"], "--run", run["id"], "--historical")[0], 3)
        status, report = self.cli(
            "coverage",
            "--json",
            "--project",
            str(self.root),
            "explain",
            "--scope",
            self.scope["id"],
            "--environment",
            "local",
            "--use-case",
            self.u["id"],
        )
        self.assertEqual(status, 0, report)
        self.assertEqual(report["use_cases"][0]["record"], graph.key(self.u))


class HistoricalAcceptance(unittest.TestCase):
    def test_all_legacy_fixtures_are_readable_without_mutation(self):
        import shutil

        for increment, expected in [(1, "SCP-001@2"), (2, "UC-001@1"), (3, "RUN-001@1")]:
            with self.subTest(increment=increment), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                subprocess.run(["git", "init", "-q", d], check=True)
                fixture = Path(__file__).parent / f"fixtures/increment{increment}-store"
                shutil.copytree(fixture, root / ".taf")
                store = Store(root)
                store.check()

                def contents(store=store):
                    return {
                        p.relative_to(store.base): p.read_bytes()
                        for p in store.base.rglob("*")
                        if p.is_file()
                    }

                before = contents()
                snap = graph.capture_snapshot(store)
                self.assertEqual(graph.traverse(snap, expected)["root"], expected)
                self.assertEqual(coverage.coverage(snap, "SCP-001", "local")["policy"], coverage.POLICY)
                self.assertEqual(before, contents())

    def test_large_cyclic_graph_and_shortest_path_limits(self):
        ids = [f"CAP-{i:03d}" for i in range(1, 1202)]
        records = [
            {"id": "UC-001", "type": "use_case", "record_version": 1, "capability_refs": ids},
            {"id": "AST-001", "type": "asset", "record_version": 1, "capability_refs": ids},
        ]
        records.extend(
            {
                "id": rid,
                "record_version": 1,
                "type": "capability",
                "use_case_refs": ["UC-001"],
                "asset_refs": ["AST-001"],
            }
            for rid in reversed(ids)
        )
        snap = {
            "nodes": {graph.key(r): r for r in records},
            "versions": {r["id"]: [graph.key(r)] for r in records},
            "pinned_from": {},
            "diagnostics": [],
            "captured_at": "fixed",
            "mode": "current_record_heads",
            "run_id": None,
        }

        def limited():
            return graph.traverse(snap, "UC-001", "both", 64, 40, 50)

        trace = limited()
        self.assertEqual(trace, limited())
        self.assertTrue(trace["truncated"])
        self.assertLessEqual(len(trace["nodes"]), 40)
        self.assertLessEqual(len(trace["edges"]), 50)
        paths = graph.traverse(snap, "UC-001", "outgoing", 64, 5000, 10000, "AST-001")
        self.assertEqual(len(paths["paths"]), 1000)
        self.assertIn("path_limit", paths["truncation_reasons"])
        self.assertEqual(paths["paths"][-1][0]["target"], "CAP-1000@1")
        self.assertEqual(len(paths["nodes"]), 1203)

    def test_pin_inventory_ignores_metadata_and_prose(self):
        pin = {"record_id": "UC-001", "record_version": 1}
        obj = {
            "metadata": pin,
            "limitations": [pin],
            "report": {"reviewed_records": [pin]},
            "audit_coverage": {"cli": {"finding_refs": [pin]}},
            "checkpoints": [{"next_actions": [pin]}],
        }
        self.assertEqual(
            [path for path, ref in graph.pins(obj)],
            ["audit_coverage.cli.finding_refs[0]", "report.reviewed_records[0]"],
        )

    def test_new_store_snapshot_does_not_create_lock_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            subprocess.run(["git", "init", "-q", d], check=True)
            initialize(*repo(root))
            store = Store(root)
            path = store.base / "locks/store.lock"
            self.assertFalse(path.exists())
            graph.capture_snapshot(store)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
