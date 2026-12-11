import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from taf.core import Store, TafError, baseline_fields, capture, initialize, lock, repo


def g(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        g(self.root, 'init', '-q')
        g(self.root, 'config', 'user.name', 'Test')
        g(self.root, 'config', 'user.email', 'test@example.invalid')
        (self.root / 'tracked').write_text('one\n')
        g(self.root, 'add', 'tracked')
        g(self.root, 'commit', '-qm', 'initial')

    def tearDown(self): self.tmp.cleanup()

    def init(self):
        r, gd = repo(self.root)
        return initialize(r, gd)

    def test_initialize_repeat_and_invalid(self):
        first = self.init(); self.assertTrue(first['baseline_complete'])
        before = (self.root / '.taf/manifest.json').read_bytes()
        self.assertEqual(self.init()['domain_result'], 'already_initialized')
        self.assertEqual(before, (self.root / '.taf/manifest.json').read_bytes())
        (self.root / '.taf/manifest.json').write_text('{}')
        with self.assertRaises(TafError): self.init()

    def test_unborn(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); g(root, 'init', '-q')
            result = capture(root)
            self.assertEqual(result['repository_state']['head_state'], 'unborn')

    def test_staged_unstaged_and_reserved(self):
        clean = capture(self.root)['repository_state']
        (self.root / 'tracked').write_text('two\n'); g(self.root, 'add', 'tracked')
        (self.root / 'tracked').write_text('three\n')
        (self.root / 'new').write_text('data')
        (self.root / '.taf-init-old').mkdir(); (self.root / '.taf-init-old/x').write_text('x')
        state = capture(self.root)['repository_state']
        self.assertNotEqual(clean['staged_diff_digest'], state['staged_diff_digest'])
        self.assertNotEqual(clean['unstaged_diff_digest'], state['unstaged_diff_digest'])
        self.assertEqual([x['path']['value'] for x in state['untracked_entries']], ['new'])

    def test_symlink_and_ignored_include(self):
        (self.root / '.gitignore').write_text('secret\n')
        (self.root / 'secret').write_text('secret')
        (self.root / 'link').symlink_to('secret')
        state = capture(self.root)['repository_state']
        self.assertEqual(next(e for e in state['untracked_entries'] if e['path']['value'] == 'link')['kind'], 'symlink')
        self.assertNotIn('secret', [e['path']['value'] for e in state['untracked_entries']])
        self.assertIn('secret', [e['path']['value'] for e in capture(self.root, ['secret'])['repository_state']['untracked_entries']])
        with self.assertRaises(TafError): capture(self.root, ['../outside'])

    def test_store_conflict_and_orphan(self):
        self.init(); store = Store(self.root); old = store.read('SCP-001')
        d = store.path('SCP-001') / 'revisions'; (d / '000002.json').write_text('orphan')
        updated = store.update('SCP-001', dict(old, objective='test'), 1)
        self.assertEqual(updated['record_version'], 3)
        self.assertEqual((d / '000002.json').read_text(), 'orphan')
        with self.assertRaises(TafError): store.update('SCP-001', old, 1)
        self.assertEqual(store.read('SCP-001')['objective'], 'test')

    def test_lock_and_corrupt_head(self):
        self.init(); store = Store(self.root)
        with lock(store.base / 'locks/store.lock'):
            with self.assertRaises(TafError) as cm: store.update('SCP-001', store.read('SCP-001'), 1)
            self.assertEqual(cm.exception.exit_code, 2)
        (store.path('SCP-001') / 'HEAD').write_text('bad')
        with self.assertRaises(TafError): store.read('SCP-001')

    def test_cli_json(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        p = subprocess.run([sys.executable, '-m', 'taf.cli', 'init', '--project', str(self.root), '--json'], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)['domain_result'], 'initialized')

if __name__ == '__main__': unittest.main()
