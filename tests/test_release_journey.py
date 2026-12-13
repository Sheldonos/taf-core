"""Acceptance tests for the published schema and documented reference journey."""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from taf.model import FIELDS, validate_record
from taf.schema import record_schema

ROOT = Path(__file__).resolve().parents[1]


class ReleaseJourney(unittest.TestCase):
    def test_public_cli_reference_journey(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "examples" / "release_journey.py")],
            env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
            text=True,
            capture_output=True,
            timeout=300,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines()[:4],
            [
                "BASE-001 RDY-001 no_go",
                "BASE-002 RDY-002 go",
                "BASE-003 RDY-003 no_go",
                "BASE-003 RDY-004 go",
            ],
        )
        self.assertIn("completed reassessment", result.stdout)

    def test_schema_matches_runtime_and_shared_cases(self):
        schema = json.loads((ROOT / "schemas" / "record.schema.json").read_text())
        self.assertEqual(record_schema(), schema)
        table = {v["properties"]["type"]["const"]: v for v in schema["oneOf"]}
        self.assertEqual(set(table), set(FIELDS))
        variant = table["asset"]
        props = variant["properties"]

        # Exercise the shared envelope subset without a JSON Schema dependency.
        def accepted(r):
            return (
                set(variant["required"]) <= r.keys() <= props.keys()
                and bool(re.match(props["id"]["pattern"], r["id"]))
                and bool(re.search(props["title"]["pattern"], r["title"]))
                and r["status"] in props["status"]["enum"]
                and r["record_version"] >= props["record_version"]["minimum"]
                and all(
                    re.match(props["dependency_refs"]["items"]["pattern"], rid)
                    for rid in r["dependency_refs"]
                )
            )

        valid = dict(
            type="asset",
            kind="command",
            title="Command",
            id="AST-001",
            record_version=1,
            status="draft",
            created_at="2025-01-01T00:00:00Z",
            updated_at="2025-01-01T00:00:00Z",
            dependency_refs=[],
        )
        for edits in (
            {},
            {"record_version": 0},
            {"title": " "},
            {"status": "open"},
            {"id": "EVD-001"},
            {"dependency_refs": ["UC-001"]},
            {"unrecognized": True},
        ):
            with self.subTest(edits=edits):
                r = dict(valid, **edits)
                self.assertEqual(accepted(r), not edits)
                self.assertEqual(
                    not any(d["severity"] == "error" for d in validate_record(r, {})), accepted(r)
                )
