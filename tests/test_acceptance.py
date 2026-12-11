"""Increment 1 acceptance coverage; each repository is isolated."""
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from taf import core
from taf.core import Store, TafError, capture, initialize, repo


def g(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        g(self.root, 'init', '-q')
        g(self.root, 'config', 'user.name', 'Test')
        g(self.root, 'config', 'user.email', 'test@example.invalid')
        (self.root / 'tracked').write_text('original\n')
        g(self.root, 'add', 'tracked'); g(self.root, 'commit', '-qm', 'initial')

    def tearDown(self): self.tmp.cleanup()
    def init(self): return initialize(*repo(self.root))

    def test_init_initial_records_and_repeat(self):
        result = self.init(); self.assertEqual(result['record_refs'], ['PRJ-001', 'SCP-001', 'BASE-001'])
        store = Store(self.root); before = (store.base / 'manifest.json').read_bytes()
        self.assertEqual(store.read('BASE-001')['repository_state']['working_tree'], 'clean')
        self.assertEqual(self.init()['domain_result'], 'already_initialized')
        self.assertEqual(before, (store.base / 'manifest.json').read_bytes())

    def test_unborn_staged_addition(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); g(root, 'init', '-q'); (root / 'new').write_text('new'); g(root, 'add', 'new')
            result = capture(root)['repository_state']
            self.assertEqual(result['head_state'], 'unborn'); self.assertIsNone(result['commit'])
            self.assertNotEqual(result['staged_diff_digest'], core.sha(b''))

    def test_existing_invalid_and_unsupported_are_untouched(self):
        (self.root / '.taf').mkdir(); (self.root / '.taf' / 'sentinel').write_text('keep')
        with self.assertRaises(TafError): self.init()
        self.assertEqual((self.root / '.taf' / 'sentinel').read_text(), 'keep')
        (self.root / '.taf' / 'manifest.json').write_text('{"schema_version":"99"}')
        with self.assertRaises(TafError) as e: self.init()
        self.assertEqual(e.exception.code, 'UNSUPPORTED_SCHEMA')

    def test_two_initializers(self):
        def start(_):
            try: return self.init()['domain_result']
            except TafError as e: return e.code
        with ThreadPoolExecutor(max_workers=2) as pool: outcomes = list(pool.map(start, range(2)))
        self.assertEqual(outcomes.count('initialized'), 1)
        self.assertIn(next(x for x in outcomes if x != 'initialized'), ('LOCK_HELD', 'already_initialized'))
        Store(self.root).check()

    def test_linked_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / 'linked'
            g(self.root, 'worktree', 'add', '-qb', 'linked', str(target))
            root, gd = repo(target); self.assertEqual(root, target.resolve()); self.assertNotEqual(gd, self.root / '.git')
            self.assertEqual(initialize(root, gd)['domain_result'], 'initialized')

    def test_empty_staged_unstaged_add_delete_mode(self):
        clean = capture(self.root)['repository_state']; self.assertEqual(clean['staged_diff_digest'], core.sha(b''))
        (self.root / 'new').write_text('added'); g(self.root, 'add', 'new')
        (self.root / 'tracked').unlink(); g(self.root, 'add', '-u'); (self.root / 'new').write_text('modified')
        state = capture(self.root)['repository_state']
        self.assertNotEqual(state['staged_diff_digest'], core.sha(b'')); self.assertNotEqual(state['unstaged_diff_digest'], core.sha(b''))
        g(self.root, 'reset', '-q', 'HEAD'); g(self.root, 'checkout', '--', 'tracked')
        before = capture(self.root)['repository_state']['unstaged_diff_digest']
        g(self.root, 'config', 'core.filemode', 'true')
        (self.root / 'tracked').chmod(0o755)
        after = capture(self.root)['repository_state']['unstaged_diff_digest']; self.assertNotEqual(before, after)

    def test_reserved_ignored_and_include(self):
        (self.root / '.gitignore').write_text('private\n'); (self.root / 'private').write_text('secret')
        (self.root / '.taf-init-old').mkdir(); (self.root / '.taf-init-old' / 'x').write_text('x')
        self.init(); result = capture(self.root); entries = result['repository_state']['untracked_entries']
        self.assertEqual([e['path']['value'] for e in entries], ['.gitignore'])
        inc = capture(self.root, ['private']); self.assertIn('private', [e['path']['value'] for e in inc['repository_state']['untracked_entries']])
        for bad in ('../outside', '/tmp/outside', '.taf/manifest.json'):
            with self.assertRaises(TafError): capture(self.root, [bad])

    def test_symlink_and_injected_read_failure(self):
        (self.root / 'link').symlink_to('/tmp')
        data = capture(self.root)['repository_state']['untracked_entries']; self.assertEqual(data[0]['kind'], 'symlink')
        with self.assertRaises(TafError): capture(self.root, ['link/outside'])
        with patch('taf.core.entry', return_value={'path': {'encoding': 'utf8', 'value': 'bad'}, 'kind': 'unavailable', 'error': 'FILE_UNREADABLE'}):
            result = capture(self.root)
        self.assertFalse(result['capture_complete']); self.assertEqual(result['limitations'][0]['code'], 'FILE_UNREADABLE')

    def test_unstable_capture(self):
        with patch('taf.core.capture_once', side_effect=[{'x': 1, 'limitations': []}, {'x': 2, 'limitations': []}, {'x': 3, 'limitations': []}]):
            result = capture(self.root)
        self.assertFalse(result['capture_complete']); self.assertEqual(result['limitations'][0]['code'], 'BASELINE_UNSTABLE')

    def test_no_external_diff(self):
        (self.root / 'tracked').write_text('modified')
        marker = self.root / 'external-was-run'
        g(self.root, 'config', 'diff.external', f'touch {marker}')
        capture(self.root); self.assertFalse(marker.exists())

    def test_store_versions_orphans_and_validation(self):
        self.init(); store = Store(self.root); old = store.read('SCP-001')
        revisions = store.path('SCP-001') / 'revisions'; (revisions / '000002.json').write_text('orphan')
        new = store.update('SCP-001', dict(old, objective='goal'), 1)
        self.assertEqual(new['record_version'], 3); self.assertEqual((revisions / '000002.json').read_text(), 'orphan')
        with self.assertRaises(TafError) as e: store.update('SCP-001', old, 1)
        self.assertEqual(e.exception.code, 'UPDATE_CONFLICT')
        with self.assertRaises(TafError): store.update('SCP-001', dict(new, typo=True), 3)
        with self.assertRaises(TafError): store.update('BASE-001', {}, 1)
        duplicate = self.root / 'duplicate.json'; duplicate.write_text('{"x":1,"x":2}')
        with self.assertRaises(TafError): core.load(duplicate)

    def test_lock_release_and_corrupt_head(self):
        self.init(); store = Store(self.root); path = store.base / 'locks/store.lock'
        with core.lock(path):
            with self.assertRaises(TafError) as e:
                with core.lock(path): pass
            self.assertEqual(e.exception.code, 'LOCK_HELD')
        with core.lock(path): pass
        self.assertTrue(path.exists()); (store.path('SCP-001') / 'HEAD').write_text('broken')
        with self.assertRaises(TafError): store.read('SCP-001')

    def test_concurrent_writers(self):
        self.init(); store = Store(self.root); old = store.read('SCP-001')
        def write(i):
            try: return store.update('SCP-001', dict(old, objective=str(i)), 1)['record_version']
            except TafError as e: return e.code
        with ThreadPoolExecutor(max_workers=2) as pool: results = list(pool.map(write, range(2)))
        self.assertEqual(results.count(2), 1); self.assertTrue(any(r in ('LOCK_HELD', 'UPDATE_CONFLICT') for r in results))

    def test_syncdir_unsupported_and_failure(self):
        with patch('taf.core.os.fsync', side_effect=OSError(errno.EINVAL, 'unsupported')):
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter('always'); self.assertFalse(core.syncdir(self.root)); self.assertTrue(w)
        with patch('taf.core.os.fsync', side_effect=OSError(errno.EIO, 'io failure')):
            with self.assertRaises(OSError): core.syncdir(self.root)

    def test_dirty_and_uninitialized_submodule(self):
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / 'sub'; sub.mkdir(); g(sub, 'init', '-q')
            g(sub, 'config', 'user.name', 'Test'); g(sub, 'config', 'user.email', 'test@example.invalid')
            (sub / 'file').write_text('initial'); g(sub, 'add', 'file'); g(sub, 'commit', '-qm', 'sub')
            g(self.root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(sub), 'module')
            g(self.root, 'commit', '-qam', 'submodule')
            (self.root / 'module' / 'file').write_text('changed')
            result = capture(self.root); self.assertTrue(result['repository_state']['submodules'][0]['dirty'])
            self.assertTrue(result['capture_complete'])
            g(self.root, 'submodule', 'deinit', '-f', '--', 'module')
            result = capture(self.root)
            self.assertFalse(result['capture_complete']); self.assertIsNone(result['repository_state']['submodules'][0]['commit'])

    def test_incomplete_baseline_creation_does_not_break_store(self):
        self.init(); store = Store(self.root)
        (store.base / 'records/baseline/BASE-002/revisions').mkdir(parents=True)
        store.check(); valid, incomplete = store.baselines()
        self.assertEqual([x['id'] for x in valid], ['BASE-001']); self.assertEqual(incomplete, ['BASE-002'])
        with core.lock(store.base / 'locks/store.lock'):
            rec = store.create('baseline', 'BASE', core.baseline_fields(self.root))
        self.assertEqual(rec['id'], 'BASE-003')

    def test_failed_init_does_not_publish_partial_store(self):
        with patch('taf.core.os.rename', side_effect=OSError('injected failure')):
            with self.assertRaises(OSError): self.init()
        self.assertFalse((self.root / '.taf').exists())

    def test_path_encoding_roundtrip_synthetic(self):
        import base64
        item = core.encode_path(b'newline\n-invalid-\xff')
        self.assertEqual(item['encoding'], 'base64')
        self.assertEqual(base64.b64decode(item['value']), b'newline\n-invalid-\xff')

    def test_lock_released_after_process_terminates(self):
        self.init(); lock_path = self.root / '.taf/locks/store.lock'
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        script = "from taf.core import lock; import sys,time; from pathlib import Path; c=lock(Path(sys.argv[1])); c.__enter__(); print('locked', flush=True); time.sleep(60)"
        process = subprocess.Popen([sys.executable, '-c', script, str(lock_path)], stdout=subprocess.PIPE, text=True, env=env)
        try:
            self.assertEqual(process.stdout.readline().strip(), 'locked')
            with self.assertRaises(TafError):
                with core.lock(lock_path): pass
        finally:
            process.terminate(); process.wait(timeout=5); process.stdout.close()
        self.assertTrue(lock_path.exists())
        with core.lock(lock_path): pass

    def test_malformed_manifest_value_and_head(self):
        self.init(); manifest = self.root / '.taf/manifest.json'; manifest.write_text('[]')
        with self.assertRaises(TafError) as e: Store(self.root).check()
        self.assertEqual(e.exception.code, 'STORE_INVALID')

    def test_cli_reference_journey(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        def run(*args):
            p = subprocess.run([sys.executable, '-m', 'taf.cli', *args, '--project', str(self.root), '--json'], capture_output=True, text=True, env=env)
            return p.returncode, json.loads(p.stdout), p.stderr
        code, result, err = run('init'); self.assertEqual(code, 0, err)
        (self.root / 'tracked').write_text('change')
        code, result, err = run('baseline', 'capture'); self.assertEqual(code, 0, err); self.assertEqual(result['record_refs'], ['BASE-002'])
        code, result, err = run('status'); self.assertEqual(code, 0, err); self.assertEqual(result['latest_baseline'], 'BASE-002')
        self.assertNotIn('readiness', json.dumps(result).lower())
        code, result, err = run('record', 'show', 'SCP-001'); record = result['record']; record['objective'] = 'goal'
        input_file = self.root / 'scope.json'; input_file.write_text(json.dumps(record))
        code, result, err = run('record', 'update', 'SCP-001', '--file', str(input_file), '--expected-version', '1'); self.assertEqual(code, 0, err)
        code, result, err = run('record', 'update', 'SCP-001', '--file', str(input_file), '--expected-version', '1'); self.assertEqual(code, 3); self.assertEqual(result['diagnostics'][0]['code'], 'UPDATE_CONFLICT')

if __name__ == '__main__': unittest.main()
