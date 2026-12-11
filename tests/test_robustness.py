import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from taf.core import Store, TafError, initialize, repo

class RobustnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        initialize(*repo(self.root)); self.store = Store(self.root)
    def tearDown(self): self.tmp.cleanup()
    def test_interrupted_before_head_preserves_old(self):
        old = self.store.read('SCP-001')
        from taf import core
        real = core.write_new
        def interrupted(path, data):
            if path.name == 'HEAD': raise OSError('injected failure')
            return real(path, data)
        with patch('taf.core.write_new', side_effect=interrupted):
            with self.assertRaises(OSError): self.store.update('SCP-001', dict(old, objective='x'), 1)
        self.assertEqual(self.store.read('SCP-001')['record_version'], 1)
        self.assertEqual(self.store.update('SCP-001', dict(old, objective='y'), 1)['record_version'], 3)
    def test_baseline_immutable(self):
        with self.assertRaises(TafError): self.store.update('BASE-001', {}, 1)
    def test_json_invalid_args(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        p = subprocess.run([sys.executable,'-m','taf.cli','status','--invalid','--json'],capture_output=True,text=True,env=env)
        self.assertEqual(p.returncode, 3); self.assertEqual(json.loads(p.stdout)['diagnostics'][0]['code'], 'INVALID_INPUT')
    def test_symlink_parent_rejected(self):
        from taf.core import capture
        (self.root/'linked').symlink_to('/tmp')
        with self.assertRaises(TafError): capture(self.root, ['linked/file'])

if __name__ == '__main__': unittest.main()

class PathTests(unittest.TestCase):
    def test_non_utf8_untracked_name(self):
        from taf.core import capture
        import base64
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['git', 'init', '-q', d], check=True)
            raw = os.fsencode(d) + b'/bad-\xff'
            try:
                fd = os.open(raw, os.O_WRONLY | os.O_CREAT, 0o600)
            except OSError as e:
                self.skipTest(f'Filesystem cannot create non-UTF-8 name: {e}')
            os.write(fd, b'data'); os.close(fd)
            entries = capture(Path(d))['repository_state']['untracked_entries']
            self.assertEqual(base64.b64decode(entries[0]['path']['value']), b'bad-\xff')
            self.assertEqual(entries[0]['path']['encoding'], 'base64')
