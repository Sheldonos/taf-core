"""A delivery can borrow local TAF history without activating or modifying it."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from taf.core import Store
from taf.delivery_records import read_records


class DeliveryRecordsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root)

    def fixture(self):
        fixture = Path(__file__).parent / 'fixtures/increment4-store.json'
        for path, content in json.loads(fixture.read_text()).items():
            dest = self.store.base / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content)

    def test_missing_store_does_not_initialize_or_invoke_git(self):
        with patch('subprocess.run', side_effect=AssertionError):
            self.assertEqual(read_records(self.root, 'onboard'), {'records': [], 'truncated': False})
        self.assertFalse(self.store.base.exists())

    def test_current_heads_and_only_typed_refs(self):
        self.fixture()
        self.store.create('requirement', 'REQ', {
            'status': 'active', 'title': 'Vendor intake', 'statement': 'Map supplier accounts',
            'acceptance_criteria': ['One supplier per account', 'Flag duplicates'],
            'use_case_refs': ['UC-001'], 'metadata': {'evidence_refs': ['EVD-001'], 'key': 'hidden'},
        })
        lock = self.store.base / 'locks/store.lock'
        lock.unlink()
        with patch('subprocess.run', side_effect=AssertionError):
            result = read_records(self.root, 'finish vendor intake')
        self.assertFalse(lock.exists())
        self.assertFalse(result['truncated'])
        first = result['records'][0]
        self.assertEqual(first['id'], 'REQ-001')
        self.assertEqual(first['refs'], ['UC-001'])
        for phrase in ('Map supplier accounts', 'One supplier per account', 'Flag duplicates'):
            self.assertIn(phrase, first['detail'])
        by_id = {record['id']: record for record in result['records']}
        self.assertEqual(by_id['UC-001']['version'], 3)
        self.assertEqual(by_id['UC-001']['refs'], ['CAP-001'])
        self.assertIn('result: pass', by_id['VER-001']['detail'])
        for omitted in ('/fixture/release', 'hidden', 'src/cli.py', 'run test', 'tester'):
            self.assertNotIn(omitted, json.dumps(result))

    def test_no_rebinding_of_historical_pins(self):
        self.fixture()
        old = self.store.read('UC-001')
        directory = self.store.path('UC-001')
        (directory / 'revisions/000004.json').write_text(json.dumps(dict(old, record_version=4)))
        (directory / 'HEAD').write_text('4\n')
        result = read_records(self.root, 'COV-001')
        self.assertTrue(result['truncated'])
        self.assertEqual(result['records'][0]['id'], 'COV-001')
        self.assertEqual(result['records'][0]['refs'], ['SCP-001'])

    def test_symlinked_store_and_children(self):
        self.fixture()
        for path, link_id in ((self.store.base, None), (self.store.base / 'manifest.json', None),
                              (self.store.base / 'records', None), (self.store.base / 'records/use_case', 'UC-001'),
                              (self.store.path('UC-001'), 'UC-001'), (self.store.path('UC-001') / 'HEAD', 'UC-001'),
                              (self.store.path('UC-001') / 'revisions', 'UC-001'),
                              (self.store.path('UC-001') / 'revisions/000003.json', 'UC-001')):
            with self.subTest(path=path):
                target = self.root / 'outside-store'
                path.rename(target)
                path.symlink_to(target)
                try:
                    result = read_records(self.root, 'Release')
                    self.assertTrue(result['truncated'])
                    ids = [r['id'] for r in result['records']]
                    if link_id:
                        self.assertNotIn(link_id, ids)
                    else:
                        self.assertEqual(ids, [])
                finally:
                    path.unlink()
                    target.rename(path)

    def test_bad_or_sensitive_records_do_not_hide_other_heads(self):
        self.fixture()
        (self.store.path('CAP-001') / 'HEAD').write_text('../other\n')
        (self.store.path('UC-001') / 'revisions/000003.json').write_text('{"id": "secret"}')
        self.store.create('requirement', 'REQ', {
            'status': 'draft', 'title': 'Credentials', 'statement': 'password=never-print-this'})
        result = read_records(self.root, 'Check')
        self.assertTrue(result['truncated'])
        self.assertNotIn('never-print-this', json.dumps(result))
        ids = {r['id'] for r in result['records']}
        self.assertFalse(ids & {'REQ-001', 'UC-001', 'CAP-001'})
        self.assertIn('VER-001', ids)

    def test_rank_before_truncation(self):
        self.fixture()
        for i in range(25):
            self.store.create('requirement', 'REQ', {'status': 'draft', 'title': f'Unrelated {i}'})
        self.store.create('requirement', 'REQ', {
            'status': 'draft', 'title': 'Onboard Kelso', 'statement': 'abc ' * 200,
            'use_case_refs': ['UC-001']})
        result = read_records(self.root, 'finish onboarding Kelso')
        self.assertTrue(result['truncated'])
        rows = result['records']
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]['id'], 'REQ-026')
        self.assertLessEqual(len(rows[0]['detail']), 320)
        self.assertEqual(rows[1]['id'], 'UC-001')
