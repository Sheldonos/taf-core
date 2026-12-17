"""Portable kit acceptance. No IBM account, network or model is invoked."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

REPO = Path(__file__).resolve().parents[1]


class Kit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / 'Project with spaces'
        self.project.mkdir()
        kit = self.root / 'kit.zip'
        subprocess.run([sys.executable, str(REPO/'tools/build_bob.py'), str(kit)], check=True)
        with ZipFile(kit) as archive:
            self.assertIsNone(archive.testzip())
            self.assertTrue(archive.getinfo('taf').external_attr >> 16 & 0o100)
            archive.extractall(self.project)
        self.tool = self.project / '.bob/skills/taf/scripts/taf.pyz'
        self.notes = self.project / 'notes.md'
        self.notes.write_text('Customer: Robin\nRequirement: Explain escalation\nRaise issues with Dia.\n')
        self.goal = "Finish Robin's guide"
        self.plan = self.root / 'plan.json'
        self.data = {'revision': 0, 'tasks': [{
            'id': 'guide', 'action': 'Write the guide', 'acceptance': 'Escalation owner identified',
            'sources': [{'path': 'notes.md', 'line': 2}],
            'checks': [{'path': 'guide.md', 'contains': ['Escalate to Dia']}]
        }], 'claims': [{'subject': 'Robin', 'subject_type': 'customer', 'relation': 'escalate_to',
                       'object': 'Dia', 'object_type': 'actor', 'path': 'notes.md', 'line': 3}]}

    def call(self, *args, goal=None, code=0):
        result = subprocess.run([sys.executable, '-I', str(self.tool), 'deliver', '--json', *args,
                                 '--', goal or self.goal], cwd=self.project, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_resume_and_reuse_scoped_to_unchanged_project_sources(self):
        view = self.call('--check', code=1)
        self.assertEqual(view['domain_result'], 'needs_plan')
        self.plan.write_text(json.dumps(self.data))
        self.call('--plan', self.plan, '--check', code=1)
        (self.project / 'guide.md').write_text('Escalate to Dia')
        view = self.call('--check')
        self.assertEqual([s['path'] for s in view['sources']], ['notes.md'])
        next_goal = 'Prepare the Robin project report'
        prior = self.call(goal=next_goal)
        self.assertEqual(prior['domain_result'], 'needs_plan')
        self.assertEqual(prior['related_proposals'], self.data['claims'])
        self.notes.write_text('Customer: Robin\nRequirement: Explain escalation\nRaise issues with Ty.\n')
        self.assertEqual(self.call(goal=next_goal)['related_proposals'], [])
        self.assertEqual(self.call('--check', code=1)['stale_tasks'], ['guide'])

    def test_missing_original_requirement_is_not_a_pass(self):
        self.call()
        self.data.pop('claims')
        self.data['tasks'][0].pop('sources')
        self.plan.write_text(json.dumps(self.data))
        (self.project / 'guide.md').write_text('Escalate to Dia')
        self.call('--plan', self.plan, '--check', code=1)
        self.notes.unlink()
        self.assertEqual(self.call('--check', code=1)['changed_requirement_sources'], ['notes.md'])

    def test_changed_artifact_still_matching_text_requires_reinspection(self):
        self.plan.write_text(json.dumps(self.data))
        guide = self.project / 'guide.md'
        guide.write_text('Escalate to Dia')
        self.call('--plan', self.plan, '--check')
        guide.write_text('Do not Escalate to Dia')
        self.assertEqual(self.call('--check', code=1)['changed_outputs'], ['guide.md'])

    def test_targeted_lookup_does_not_change_state(self):
        view = self.call()
        path = self.project / view['context']
        previous = path.read_bytes()
        hit = self.call('--source', 'notes.md', '--line', '3')
        self.assertIn('Dia', hit['citation']['text'])
        self.assertEqual(self.call('--find', 'Dia')['sources'][0]['path'], 'notes.md')
        self.assertEqual(previous, path.read_bytes())

    def test_shell_one_handoff_with_simulated_bob_cannot_fake_a_pass(self):
        # A successful exit from a shell that performed no work must still fail.
        stub = self.root / 'bob'
        stub.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo 1.0.6; exit 0; fi\n'
                        'printf "%s\\n" "$@" > .bob-arguments\n')
        stub.chmod(0o700)
        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'])
        result = subprocess.run([sys.executable, 'taf', self.goal], cwd=self.project, env=env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('needs_plan', result.stdout)
        args = (self.project / '.bob-arguments').read_text()
        self.assertIn('--approval-mode\ndefault\n-i\n', args)
        self.assertIn(self.goal, args)
        self.assertNotIn('--yolo', args)
