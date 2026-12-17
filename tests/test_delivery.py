"""Exercise delivery through the CLI, including fresh processes after each change."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'client files'
        self.root.mkdir()
        self.output = self.root / 'handoff.md'
        self.task = {'id': 'handoff', 'action': 'Produce the handoff', 'acceptance': 'Names the client',
                     'checks': [{'path': 'handoff.md', 'contains': ['Acme']}]}

    def cli(self, *args, plan=None, code=0):
        cmd = [sys.executable, '-m', 'taf', 'deliver', 'Finish Acme onboarding',
               '--project', str(self.root), '--json', *args]
        if plan is not None:
            path = self.root.parent / 'plan.json'
            path.write_text(json.dumps(plan))
            cmd += ['--plan', str(path)]
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        if code == 3:
            self.assertEqual(result['diagnostics'][0]['code'], 'DELIVERY_INPUT')
        return result

    def test_pending_wrong_correct_and_lost_artifact(self):
        self.assertEqual(self.cli('--check', code=1)['domain_result'], 'needs_plan')
        review = dict(self.task, id='review', needs=['handoff'],
                      checks=[{'path': 'review.txt', 'contains': ['Reviewed']}])
        (self.root / 'review.txt').write_text('Reviewed')
        pending = self.cli(plan={'revision': 0, 'tasks': [self.task, review]})
        self.assertEqual(pending['domain_result'], 'in_progress')
        self.assertEqual(pending['next_actions'], ['handoff'])
        self.assertEqual([t['state'] for t in pending['tasks']], ['open', 'waiting'])
        self.output.write_text('Wrong client')
        wrong = self.cli('--check', code=1)
        self.assertFalse(wrong['tasks'][0]['checks'][0]['passed'])
        self.output.write_text('Acme')
        ready = self.cli('--check')
        self.assertEqual(ready['domain_result'], 'checks_passed')
        self.assertEqual(ready['totals']['passed'], 2)
        self.output.unlink()
        self.assertEqual(self.cli('--check', code=1)['totals']['passed'], 0)

    def test_blocker_holds_dependent_work_only(self):
        blocked = {'id': 'approval', 'action': 'Obtain approval', 'acceptance': 'Signed',
                   'blocker': 'Awaiting client signature'}
        followup = dict(self.task, id='release', needs=['approval'])
        view = self.cli('--check', code=1, plan={'revision': 0, 'tasks': [blocked, followup, self.task]})
        self.assertEqual(view['domain_result'], 'blocked')
        self.assertEqual(view['blockers'], [blocked['blocker']])
        self.assertEqual(view['next_actions'], ['handoff'])
        self.assertEqual([t['state'] for t in view['tasks']], ['blocked', 'waiting', 'open'])

    def test_stale_source_requires_explicit_review_at_current_revision(self):
        source = self.root / 'brief.txt'
        source.write_text('Client: Acme')
        self.output.write_text('Acme')
        self.task['sources'] = [{'path': 'brief.txt', 'line': 1}]
        plan = {'revision': 0, 'tasks': [self.task]}
        self.assertEqual(self.cli('--check', plan=plan)['revision'], 1)
        self.cli(plan=plan, code=3)
        source.write_text('Client: Acme\nTeam: Operations')
        stale = self.cli('--check', code=1)
        self.assertEqual(stale['stale_tasks'], ['handoff'])
        self.assertEqual(stale['tasks'][0]['state'], 'stale')
        plan['revision'] = 1
        self.assertIn('brief.txt', self.cli(plan=plan, code=3)['diagnostics'][0]['message'])
        plan['reviewed'] = ['brief.txt']
        saved = self.cli('--check', '--full', plan=plan)
        self.assertEqual(saved['revision'], 2)
        self.assertNotIn('reviewed', saved['plan'])
        source.unlink()
        self.assertEqual(self.cli('--check', code=1)['stale_tasks'], ['handoff'])

    def test_record_head_change_invalidates_pinned_task(self):
        fixture = Path(__file__).parent / 'fixtures/increment3-store'
        shutil.copytree(fixture, self.root / '.taf')
        self.output.write_text('Acme')
        self.task['records'] = ['SCP-001']
        plan = {'revision': 0, 'tasks': [self.task]}
        view = self.cli('--check', '--full', plan=plan)
        self.assertEqual(view['pins']['record/SCP-001'], 3)
        (self.root / '.taf/records/scope/SCP-001/HEAD').write_text('2\n')
        self.assertEqual(self.cli('--check', code=1)['stale_tasks'], ['handoff'])
        plan['revision'] = 1
        self.cli(plan=plan, code=3)
        self.cli('--check', plan=dict(plan, reviewed=['SCP-001']))

    def test_check_paths_cannot_escape_or_use_state(self):
        outside = self.root.parent / 'outside.md'
        outside.write_text('Acme')
        for path in ('../outside.md', str(outside), '.taf-work/state.json'):
            with self.subTest(path=path):
                task = dict(self.task, checks=[{'path': path, 'contains': ['Acme']}])
                self.cli(plan={'revision': 0, 'tasks': [task]}, code=3)
        self.output.symlink_to(outside)
        view = self.cli('--check', plan={'revision': 0, 'tasks': [self.task]}, code=1)
        self.assertEqual(view['tasks'][0]['state'], 'open')
        self.assertEqual(outside.read_text(), 'Acme')

    def test_review_digest_expires_on_binary_change(self):
        path = self.root / 'handoff.bin'
        path.write_bytes(b'Acme\x00')
        self.task['checks'] = [{'path': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                                'observation': 'Reviewed Acme identifier'}]
        self.cli('--check', plan={'revision': 0, 'tasks': [self.task]})
        path.write_bytes(b'Acme\x01')
        view = self.cli('--check', code=1)
        self.assertFalse(view['tasks'][0]['checks'][0]['passed'])

    def test_new_conflict_evidence_invalidates_resolution(self):
        self.output.write_text('Acme')
        (self.root / 'brief.txt').write_text('Owner: Sam')
        (self.root / 'old.md').write_text('Owner: Pat')
        view = self.cli('--check', code=1, plan={'revision': 0, 'tasks': [self.task]})
        self.assertEqual(view['domain_result'], 'blocked')
        conflict = view['conflicts'][0]
        self.assertCountEqual(conflict['values'], ['Sam', 'Pat'])
        resolution = {'conflict': conflict['id'], 'reason': 'The approved brief names Sam.'}
        plan = {'revision': 1, 'tasks': [self.task], 'resolutions': [resolution]}
        self.cli('--check', plan=plan)
        (self.root / 'new.txt').write_text('Owner: Kim')
        changed = self.cli('--check', code=1)
        self.assertIn(conflict['id'], changed['obsolete_resolutions'])
        self.assertNotEqual(changed['conflicts'][0]['id'], conflict['id'])
        self.cli(plan=dict(plan, revision=2), code=3)

    def test_one_row_with_two_obligations_needs_explicit_coverage(self):
        (self.root / 'brief.csv').write_text('client,requirement,acceptance\nAcme,Name client,Name team\n')
        self.output.write_text('Acme Operations')
        self.task['sources'] = [{'path': 'brief.csv', 'line': 2}]
        view = self.cli('--check', plan={'revision': 0, 'tasks': [self.task]}, code=1)
        ids = [o['id'] for o in view['unassigned']]
        self.assertEqual(len(ids), 2)
        self.task['covers'] = ids[:1]
        partial = self.cli('--check', plan={'revision': 1, 'tasks': [self.task]}, code=1)
        self.assertEqual([o['id'] for o in partial['unassigned']], ids[1:])
        self.task['checks'][0]['contains'].append('Operations')
        self.task['covers'] = ids
        self.assertEqual(self.cli('--check', plan={'revision': 2, 'tasks': [self.task]})['totals']['unresolved'], 0)

    def test_existing_source_keeps_obligations_when_also_named_as_output(self):
        self.output.write_text('Client: Acme\nRequirement: Include the launch date')
        initial = self.cli()
        self.assertEqual(len(initial['unassigned']), 1)
        view = self.cli('--check', plan={'revision': 0, 'tasks': [self.task]}, code=1)
        self.assertEqual(view['tasks'][0]['state'], 'passed')
        self.assertEqual(view['unassigned'], initial['unassigned'])
        self.assertEqual(self.cli('--check', code=1)['domain_result'], 'blocked')
