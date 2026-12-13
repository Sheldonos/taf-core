"""Freshness, impact and release acceptance against isolated repositories."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_model import make

from taf import (
    applicability,
    assertions,
    assessment,
    comparison,
    core,
    graph,
    impact,
    integrity,
    readiness,
    reassessment,
    records,
    runs,
)
from taf.freshness import Evaluation


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-q")
        self.file = self.root / "release.py"
        self.file.write_text("print('HOLD')\nraise SystemExit(4)\n")
        self.git("add", "release.py")
        self.git("commit", "-qm", "original")
        core.initialize(*core.repo(self.root))
        self.store = core.Store(self.root)
        self.u = self.add("use_case")
        self.c = self.move(self.add("capability", use_case_refs=[self.u["id"]]), "missing")
        self.a = self.move(
            self.add(
                "asset",
                location={"kind": "repository_path", "path": "release.py"},
                capability_refs=[self.c["id"]],
            ),
            "active",
        )
        self.c = self.move(self.edit(self.c, asset_refs=[self.a["id"]]), "implemented")
        self.u = self.move(self.edit(self.u, capability_refs=[self.c["id"]]), "active")
        self.scope = self.move(
            self.edit(
                self.store.read("SCP-001"),
                objective="Release",
                purpose_kind="use_case_assessment",
                target_environments=["local", "remote"],
                included_use_cases=[self.u["id"]],
            ),
            "active",
        )
        self.base = self.capture()
        self.e = self.add(
            "evidence", capture_context={"environment": "local", "observed_at": "2020-12-10T15:00:00Z"}
        )
        self.v = self.verify()

    def git(self, *args):
        return (
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.root),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                check=True,
                capture_output=True,
            )
            .stdout.strip()
            .decode()
        )

    def add(self, kind, **kw):
        if kind == "evidence":
            kw.setdefault("capture_context", {"environment": "local", "observed_at": core.now()})
        return records.add(self.store, make(kind, **kw))

    def edit(self, r, **kw):
        return records.update(self.store, r["id"], dict(r, **kw), r["record_version"])

    def move(self, r, status):
        return records.transition(self.store, r["id"], status, "fixture", r["record_version"])

    def capture(self, extended=True, includes=()):
        fields = core.baseline_fields(self.root, includes, extended)
        with core.lock(self.store.base / "locks/store.lock"):
            if extended:
                fields["model_refs"] = assessment.vector(records.snapshot(self.store), assessment.MODEL_TYPES)
            return self.store.create("baseline", "BASE", fields)

    def verify(self, base=None, e=None, **kw):
        fields = dict(
            target_refs=[self.u["id"]],
            evidence_refs=[(e or self.e)["id"]],
            context={"environment": "local", "baseline_ref": (base or self.base)["id"]},
        )
        fields.update(kw)
        return records.add(self.store, make("verification", **fields), confirmed_scope=self.scope["id"])

    def snap(self):
        return graph.capture_snapshot(self.store)

    def evaluate(self, base=None, env="local", **kwargs):
        return Evaluation(self.store, self.snap(), self.scope["id"], (base or self.base)["id"], env, **kwargs)

    def state(self, v=None, base=None, **kwargs):
        return self.evaluate(base, **kwargs).check(v or self.v, self.u)["state"]

    def assess(self, base=None, **kwargs):
        return readiness.assess(
            self.store, self.snap(), self.scope["id"], (base or self.base)["id"], "local", **kwargs
        )["assessment"]

    def change(self):
        self.file.write_text("raise SystemExit(9)\n")
        return self.capture()

    def imp(self, to, source=None, **kw):
        return impact.analyze(
            self.store,
            self.snap(),
            self.scope["id"],
            "local",
            (source or self.base)["id"],
            to["id"],
            record=True,
            **kw,
        )["impact"]

    def decision(self, b, decision="reuse", v=None, e=None, target=None, **kw):
        v = v or self.v
        e = e or self.e
        target = target or self.u
        row = self.evaluate(b).relationship(v, e, target)
        value = dict(
            title="Checked impact",
            verification_ref=v["id"],
            target_ref=target["id"],
            evidence_ref=e["id"],
            decision=decision,
            target_baseline_ref=b["id"],
            scope_ref=self.scope["id"],
            environment="local",
            reason="Output contract unchanged",
            assessed_by="reviewer",
            impact_refs=row["impact_refs"],
            resolved_change_keys=row["resolved_change_keys"],
        )
        value.update(kw)
        return applicability.add(self.store, self.snap(), value)

    def cli(self, *args, code=0):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        p = subprocess.run(
            [sys.executable, "-m", "taf.cli", *args, "--project", str(self.root), "--json"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        self.assertEqual(code, p.returncode, p.stderr + p.stdout[:1000])
        return json.loads(p.stdout)

    def test_unchanged_then_unrecorded_then_recorded(self):
        self.assertEqual(self.state(), "current")
        first = self.assess()
        self.assertEqual(first["status"], "go", first)
        b = self.change()
        self.assertEqual(self.state(base=b), "needs_review")
        self.assertEqual(self.state(), "needs_review")
        imp = self.imp(b)
        self.assertEqual(imp["changes"][0]["kind"], "modified")
        direct = {i["subject_ref"]["record_id"]: i["classification"] for i in imp["assessments"]}
        self.assertEqual(direct[self.a["id"]], "affected")
        self.assertTrue(all(direct[r["id"]] == "possibly_affected" for r in (self.c, self.u, self.v)))
        self.assertEqual(self.assess(b, conditions=["not a waiver"])["status"], "no_go")
        self.assertEqual(self.store.read(first["id"]), first)
        v2 = self.verify(b, self.add("evidence"), supersedes_ref=self.v["id"])
        self.assertEqual(self.state(v2, b), "current")
        self.assertEqual(self.state(base=b), "superseded")
        self.assertEqual(self.assess(b, conditions=["Use local profile"])["status"], "go_with_conditions")
        self.assertEqual(records.validate(self.store)["domain_result"], "valid")

    def test_unknown_mapping_reuse_and_intervening_impacts(self):
        (self.root / "guide.md").write_text("Help")
        b = self.capture()
        i = self.imp(b)
        self.assertEqual(i["unknown_items"][0]["code"], "UNMAPPED_CHANGE")
        with self.assertRaises(core.TafError):
            self.decision(b, resolved_change_keys=[])
        a = self.decision(b)
        self.assertEqual(self.state(base=b), "current")
        self.assertEqual(
            self.evaluate(b).relationship(self.v, self.e, self.u)["impact_disposition"], "not_affected"
        )
        self.assertEqual(self.imp(b)["id"], i["id"])
        self.imp(b, source=b, signals={"signals": [self.signal()]})
        self.assertEqual(self.state(base=b), "needs_review")
        self.assertEqual(self.store.read(a["id"]), a)
        with self.assertRaises(core.TafError):
            records.update(self.store, i["id"], i, 1)

    def signal(self):
        return {
            "kind": "integration_schema_changed",
            "subject_ref": assessment.pin(self.a),
            "reported_by": "operator",
            "observed_at": "2026-01-01T00:00:00Z",
            "description": "Protocol changed",
            "environment": "local",
        }

    def test_decision_conflicts_and_supersession(self):
        b = self.change()
        self.imp(b)
        self.decision(b, "reverify")
        self.assertEqual(self.state(base=b), "stale")
        a = self.decision(b, "reuse")
        self.assertIn(
            "APPLICABILITY_CONFLICT", self.evaluate(b).relationship(self.v, self.e, self.u)["reason_codes"]
        )
        self.decision(b, "reverify", supersedes_ref=a["id"])
        self.assertEqual(self.state(base=b), "stale")
        with self.assertRaises(core.TafError):
            self.decision(b, reason="")

    def test_change_to_one_claim_preserves_other_claim(self):
        other = self.add("use_case")
        self.scope = self.edit(
            self.scope, purpose_kind="discovery", included_use_cases=[self.u["id"], other["id"]]
        )
        self.e = self.add("evidence")
        v = self.verify(target_refs=[other["id"], self.u["id"]])
        self.u = self.edit(self.u, acceptance_criteria=["HOLD exits exactly 4"])
        ev = self.evaluate()
        self.assertEqual(ev.relationship(v, self.e, other)["state"], "current")
        self.assertEqual(ev.relationship(v, self.e, self.u)["state"], "needs_review")
        self.assertTrue(
            any(c.get("subject_ref") == assessment.pin(self.u) for c in self.imp(self.base)["changes"])
        )

    def test_descriptive_edits_are_not_behavior_changes(self):
        self.u = self.edit(self.u, title="Better name", metadata={"impact": "none"})
        self.assertEqual(self.state(), "current")

    def test_scope_and_environment_drift_and_legacy(self):
        self.assertEqual(self.state(env="remote"), "needs_review")
        legacy = self.add("verification", target_refs=[self.u["id"]], evidence_refs=[self.e["id"]])
        self.assertEqual(self.state(legacy), "needs_review")
        with self.assertRaises(core.TafError):
            self.decision(self.base, v=legacy)
        self.scope = self.edit(self.scope, objective="New objective")
        self.assertEqual(self.state(), "needs_review")

    def test_evidence_integrity_and_expiry(self):
        f = self.store.base / "evidence" / "observations.txt"
        f.write_text("OK")
        evidence = self.add(
            "evidence",
            location={"kind": "repository_path", "path": ".taf/evidence/observations.txt"},
            digest={"algorithm": "sha256", "value": hashlib.sha256(f.read_bytes()).hexdigest()},
        )
        v = self.verify(evidence_refs=[self.e["id"], evidence["id"]])
        self.assertEqual(self.state(v), "current")
        f.write_text("wrong")
        self.assertEqual(self.state(v), "unavailable")
        self.assertEqual(integrity.inspect(self.root, evidence)[0], "mismatch")
        with self.assertRaises(core.TafError):
            self.decision(self.base, v=v, e=evidence)
        f.unlink()
        self.assertEqual(integrity.inspect(self.root, evidence)[0], "missing")
        f.symlink_to(self.file)
        self.assertEqual(integrity.inspect(self.root, evidence)[0], "unreadable")
        self.assertEqual(self.state(v), "unavailable")
        policy = {"expiration_rules": [{"evidence_kind": "test_output", "max_age_seconds": 60}]}
        self.assertEqual(self.state(policy=policy, as_of="2020-12-10T15:00:59Z"), "current")
        self.assertEqual(self.state(policy=policy, as_of="2020-12-10T15:01:00Z"), "expired")
        self.assertEqual(self.state(as_of="2030-01-01T00:00:00Z"), "current")
        self.assertEqual(self.state(as_of="2020-01-01T00:00:00Z"), "needs_review")

    def test_unsafe_missing_digest_and_external(self):
        e = self.add("evidence", location={"kind": "external_uri", "uri": "https://example.invalid/receipt"})
        self.assertEqual(self.state(self.verify(e=e)), "needs_review")
        for name in ("../escape", "/etc/nonexistent"):
            with self.assertRaises(core.TafError):
                self.add("evidence", location={"kind": "repository_path", "path": name})
        bad = self.add("evidence", location={"kind": "repository_path", "path": "release.py"})
        self.assertEqual(integrity.inspect(self.root, bad), ("not_checked", "EVIDENCE_INTEGRITY_UNVERIFIED"))
        with self.assertRaises(core.TafError):
            self.add("evidence", digest={"algorithm": "sha256", "value": "bad"})

    def test_current_failure_cannot_be_hidden(self):
        failed = self.verify(result="fail")
        self.assertEqual(self.state(failed), "current")
        self.verify()
        self.assertEqual(records.validate(self.store)["domain_result"], "valid")
        r = self.cli(
            "assess",
            "--scope",
            self.scope["id"],
            "--baseline",
            self.base["id"],
            "--environment",
            "local",
            "--condition",
            "limited",
            code=1,
        )
        self.assertEqual(r["domain_result"], "no_go")
        self.assertEqual(r["assessment"]["gates"][0]["state"], "fail")
        self.verify(supersedes_ref=failed["id"])
        self.assertEqual(self.assess()["status"], "go")

    def test_readiness_gate_and_report(self):
        self.scope = self.edit(
            self.scope,
            required_gates=[
                {"key": "capability", "target_ref": self.c["id"]},
                {"key": "optional", "not_applicable_reason": "Local only"},
            ],
        )
        self.verify(e=self.add("evidence"), supersedes_ref=self.v["id"])
        self.assertEqual(self.assess()["status"], "no_go")
        self.verify(target_refs=[self.c["id"]])
        assessment_record = self.assess()
        self.assertEqual(assessment_record["status"], "go", assessment_record)
        report = self.cli("report", "--type", "readiness", "--id", assessment_record["id"])
        self.assertEqual(report["record"], assessment_record)
        self.assertTrue(
            any(
                e["target_id"] == self.u["id"]
                for e in graph.traverse(self.snap(), assessment_record["id"])["edges"]
            )
        )

    def test_missing_or_blocked_gate(self):
        self.verify(result="blocked", reason="No access", evidence_refs=[])
        self.assertEqual(self.assess()["status"], "no_go")
        self.a = self.move(self.a, "blocked")
        self.assertIn("IMPLEMENTATION_GAP " + self.u["id"], self.assess()["blockers"])

    def test_impact_plan_and_drift(self):
        b = self.change()
        imp = self.imp(b)
        plan = reassessment.plan(self.store, self.snap(), imp["id"])
        self.assertEqual(plan, reassessment.plan(self.store, self.snap(), imp["id"]))
        self.assertEqual(plan["recommended_level"], "L3")
        actions = {x["kind"] for x in plan["required_actions"]}
        self.assertTrue({"review_impact", "repeat_user_journey", "repeat_verification"} <= actions)
        run = runs.start(
            self.store,
            "change_reassessment",
            self.scope["id"],
            b["id"],
            "test",
            "local",
            impact_id=imp["id"],
            plan_digest=plan["plan_digest"],
        )
        self.assertEqual(run["reassessment_basis"], plan)
        with self.assertRaises(core.TafError):
            reassessment.complete_locked(self.store, run, {"recorded_recommendation": {"value": "go"}})
        self.file.write_text("changed again")
        with self.assertRaises(core.TafError):
            runs.start(
                self.store,
                "change_reassessment",
                self.scope["id"],
                b["id"],
                "test",
                "local",
                impact_id=imp["id"],
            )

    def test_legacy_reconstruction_and_git_rename(self):
        start = self.git("rev-parse", "HEAD")
        clean = self.capture(False)
        self.git("mv", "release.py", "exit.py")
        self.git("commit", "-qm", "rename")
        end = self.git("rev-parse", "HEAD")
        items = comparison.git_changes(self.root, start, end)
        self.assertEqual(items[0]["old_path"]["value"], "release.py")
        self.assertEqual(comparison.compare(self.root, clean, self.capture(False))["changes"], items)
        self.assertIn(
            "GIT_OBJECT_UNAVAILABLE",
            comparison.compare(
                self.root,
                dict(clean, repository_state=dict(clean["repository_state"], commit="f" * 40)),
                self.capture(False),
            )["limitations"],
        )
        (self.root / "exit.py").write_text("updated")
        self.assertIn(
            "PATH_MANIFEST_UNAVAILABLE",
            comparison.compare(self.root, clean, self.capture(False))["limitations"],
        )

    def test_index_modes_deletion_and_reserved_tree(self):
        (self.store.base / "test.txt").write_text("ignored")
        self.git("add", ".taf/test.txt")
        self.git("commit", "-qm", "metadata only")
        self.assertEqual(
            comparison.compare(self.root, self.base, self.capture())["comparison_state"], "equivalent"
        )
        self.file.chmod(0o755)
        b = self.capture()
        self.assertEqual(comparison.compare(self.root, self.base, b)["changes"][0]["kind"], "mode_changed")
        self.git("add", "release.py")
        self.assertEqual(
            comparison.compare(self.root, b, self.capture())["changes"][0]["kind"], "index_changed"
        )
        self.file.unlink()
        self.assertEqual(comparison.compare(self.root, b, self.capture())["changes"][0]["kind"], "deleted")
        self.assertEqual(
            comparison.compare(self.root, b, dict(b, capture_complete=False))["comparison_state"],
            "indeterminate",
        )
        self.assertEqual(
            comparison.compare(self.root, b, dict(b, capture_policy={}))["comparison_state"], "incompatible"
        )

    def test_old_edge_dependency_cycle_and_truncation(self):
        second = self.add(
            "asset",
            dependency_refs=[self.a["id"]],
            location={"kind": "repository_path", "path": "api", "match": "directory"},
        )
        self.a = self.edit(self.a, dependency_refs=[second["id"]])
        old = records.snapshot(self.store)
        self.assertEqual(set(impact.match(old, core.encode_path(b"api/lib"))), {second["id"]})
        self.assertEqual(set(impact.match(old, core.encode_path(b"api_old/lib"))), set())
        self.edit(second, dependency_refs=[])
        changes = [{"change_key": "C001", "path": core.encode_path(b"release.py")}]
        new = records.snapshot(self.store)
        rows, unknown, truncated = impact.propagate(old, new, changes)
        self.assertFalse(unknown or truncated)
        self.assertEqual(len(rows), len({r["subject_ref"]["record_id"] for r in rows}))
        self.assertTrue(
            any(
                r["subject_ref"]["record_id"] == second["id"] and r["path"][0]["graph"] == "source"
                for r in rows
            )
        )
        self.assertTrue(impact.propagate(old, new, changes, limit=1)[-1])

    def test_cli_reads_never_write(self):
        def contents():
            return {p: p.read_bytes() for p in self.store.base.rglob("*") if p.is_file()}

        before = contents()
        args = ("--scope", self.scope["id"], "--environment", "local")
        self.cli("impact", *args, "--from", self.base["id"], "--working-tree")
        self.cli("impact", *args, "--from-rev", "HEAD", "--to-rev", "HEAD")
        self.cli(
            "freshness",
            "explain",
            *args,
            "--baseline",
            self.base["id"],
            "--verification",
            self.v["id"],
            "--evidence",
            self.e["id"],
            "--target",
            self.u["id"],
        )
        view = self.cli("coverage", *args, "--baseline", self.base["id"], "--freshness")
        self.assertEqual(view["use_cases"][0]["freshness"]["states"], ["current"])
        self.cli("assess", *args, "--baseline", self.base["id"], "--preview")
        self.assertEqual(before, contents())

    def test_atomic_conflicts_and_fault_recovery(self):
        b = self.change()
        snap = self.snap()
        self.add("asset")
        with self.assertRaises(core.TafError) as err:
            impact.analyze(self.store, snap, self.scope["id"], "local", self.base["id"], b["id"], record=True)
        self.assertEqual(err.exception.code, "ASSESSMENT_INPUT_CONFLICT")
        original = core.write_new

        def interrupted(path, data):
            if path.name == "HEAD":
                raise OSError("interrupted")
            original(path, data)

        with patch("taf.core.write_new", side_effect=interrupted), self.assertRaises(OSError):
            self.imp(b)
        self.assertEqual(self.imp(b)["id"], "IMP-002")
        with patch("taf.core.write_new", side_effect=interrupted), self.assertRaises(OSError):
            self.decision(b)
        self.assertEqual(self.state(base=b), "needs_review")
        self.assertEqual(self.decision(b)["id"], "APP-002")

    def test_legacy_store_is_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            data = json.loads((Path(__file__).parent / "fixtures/increment4-store.json").read_text())
            store = core.Store(d)
            for file, contents in data.items():
                path = store.base / file
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(contents)
            snap = graph.capture_snapshot(store)
            self.assertFalse([x for x in snap["diagnostics"] if x["severity"] == "error"])
            self.assertTrue(any(r["type"] == "coverage_assertion" for r in snap["nodes"].values()))
            self.assertEqual(
                data,
                {str(p.relative_to(store.base)): p.read_text() for p in store.base.rglob("*") if p.is_file()},
            )

    def test_reassessment_actions_and_intervening_signal(self):
        b = self.change()
        imp = self.imp(b)
        args = (self.store, "change_reassessment", self.scope["id"], b["id"], "review", "local")
        with self.assertRaises(core.TafError):
            runs.start(*args, impact_id=imp["id"], plan_digest="invalid")
        run = runs.start(*args, impact_id=imp["id"])
        basis = run["reassessment_basis"]
        self.assertEqual(basis["known_impacts"], [imp["id"]])
        blocked = [
            dict(
                action_key=a["action_key"],
                disposition="blocked",
                reason="Offline",
                next_action="Retry",
                owner="Reviewer",
            )
            for a in basis["required_actions"]
        ]
        for rows in [blocked[:-1], blocked + [blocked[0]], [dict(r, owner="") for r in blocked]]:
            with self.assertRaises(core.TafError):
                reassessment.complete_locked(
                    self.store, run, dict(recorded_recommendation=dict(value="no_go"), action_results=rows)
                )
        with self.assertRaises(core.TafError):
            reassessment.complete_locked(
                self.store, run, dict(recorded_recommendation=dict(value="go"), action_results=blocked)
            )
        report = dict(recorded_recommendation=dict(value="no_go"), action_results=blocked)
        self.assertEqual(reassessment.complete_locked(self.store, run, report)["action_results"], blocked)
        with self.assertRaises(core.TafError):
            self.verify(b, supersedes_ref=self.v["id"])
        self.imp(b, source=b, signals={"signals": [self.signal()]})
        with self.assertRaises(core.TafError) as error:
            reassessment.complete_locked(
                self.store, run, dict(recorded_recommendation=dict(value="go"), action_results=[])
            )
        self.assertEqual(error.exception.code, "REASSESSMENT_PLAN_CHANGED")

    def test_recovery_assertion_does_not_invalidate_its_own_evidence(self):
        self.u = self.edit(
            self.u,
            failure_recovery=[dict(condition="Interrupted", expected_behavior="Retry safely")],
            failure_recovery_reason="Read only",
        )
        v = self.verify(e=self.add("evidence"), supersedes_ref=self.v["id"])
        self.assertEqual(self.assess()["status"], "no_go")
        assertions.add(
            self.store,
            dict(
                type="coverage_assertion",
                title="Retry check",
                assertion_kind="recovery_verification",
                scope_ref=self.scope["id"],
                use_case_ref=self.u["id"],
                environment="local",
                verification_ref=v["id"],
                reason="Exercised retry",
                recorded_by="operator",
            ),
        )
        self.assertEqual(self.state(v), "current")
        r = self.assess()
        self.assertEqual(r["status"], "go", r["blockers"])

    def test_signal_scoped_to_one_target_or_one_evidence_item(self):
        second = self.add("use_case")
        self.scope = self.edit(
            self.scope, purpose_kind="discovery", included_use_cases=[self.u["id"], second["id"]]
        )
        receipt = self.add("evidence")
        v = self.verify(e=receipt, target_refs=[second["id"], self.u["id"]])
        src = self.capture()
        self.imp(
            src, source=src, signals={"signals": [dict(self.signal(), subject_ref=assessment.pin(self.u))]}
        )
        ev = self.evaluate()
        self.assertEqual(ev.relationship(v, receipt, second)["state"], "current")
        self.assertEqual(ev.relationship(v, receipt, self.u)["state"], "needs_review")
        self.imp(
            src, source=src, signals={"signals": [dict(self.signal(), subject_ref=assessment.pin(receipt))]}
        )
        self.assertEqual(self.evaluate().relationship(v, receipt, second)["state"], "needs_review")

    def test_successive_replacements_and_corrections(self):
        failed = self.verify(result="fail")
        first = self.verify(supersedes_ref=failed["id"])
        self.verify(supersedes_ref=first["id"])
        before = self.assess()
        self.assertEqual(before["status"], "go")
        after = self.assess(supersedes=before["id"], conditions=["Local only"])
        self.assertEqual(after["status"], "go_with_conditions")
        self.assertEqual(self.store.read(before["id"]), before)
        self.assertEqual(after["supersedes_ref"], before["id"])
        self.assertEqual(self.cli("schema")["schema"]["oneOf"][0]["type"], "object")

    def test_configuration_and_integrity_diagnostics(self):
        receipt = self.add("evidence", location={"kind": "repository_path", "path": "no-such-file.txt"})
        diagnostics = self.cli("validate", "--freshness", "--record", receipt["id"])
        self.assertEqual(diagnostics["evidence_integrity"][0]["integrity"], "missing")
        self.assertEqual(diagnostics["domain_result"], "valid")
        b = self.change()
        imp = self.imp(b, configuration="profile-B")
        plan = reassessment.plan(self.store, self.snap(), imp["id"])
        self.assertEqual(plan["configuration"], "profile-B")
        v = self.verify(
            b,
            self.add("evidence"),
            context={"environment": "local", "baseline_ref": b["id"], "configuration": "profile-B"},
            supersedes_ref=self.v["id"],
        )
        self.assertEqual(self.state(v, b), "needs_review")
        self.assertEqual(self.state(v, b, configuration="profile-B"), "current")
        self.assertEqual(self.assess(b, configuration="profile-B")["status"], "go")
        self.assertEqual(self.assess(b)["status"], "no_go")

    def test_invalid_scope_requirements(self):
        for gates in [
            [dict(key="smoke", target_ref="AST-999")],
            [dict(key="smoke", target_ref=self.c["id"], verification_refs=[self.v["id"]])],
            [dict(key="smoke", not_applicable_reason="")],
            [dict(key="duplicate", target_ref=self.c["id"])] * 2,
        ]:
            with self.assertRaises(core.TafError):
                self.edit(self.scope, required_gates=gates)
        with self.assertRaises(core.TafError):
            self.edit(
                self.scope,
                freshness_policy={"expiration_rules": [dict(evidence_kind="test_output", max_age_seconds=0)]},
            )
