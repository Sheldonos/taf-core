"""Deterministic evidence selection and citation boundaries."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from taf import intake


class Intake(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, text):
        file = self.root / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(text, encoding='utf8')
        return file

    def scan(self):
        return intake.scan(self.root, 'Finish Acme onboarding')

    def test_ranking_limits_and_retrieval(self):
        path = self.write('handoff.md', '# Welcome\n' + ('\n'.join(
            f'- [ ] Review file {i}' for i in range(40))) + '\nOwner: Acme onboarding team\n')
        self.write('lib/check.py', 'raise Exception("never run code")')
        report = self.scan()
        self.assertEqual(report, self.scan())
        self.assertFalse(report['truncated'])
        best = report['sources'][0]
        self.assertEqual(best['path'], 'handoff.md')
        self.assertEqual(best['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(len(best['excerpts']), 12)
        self.assertEqual(best['excerpts'][-1], {'line': 42, 'text': 'Owner: Acme onboarding team'})
        self.assertEqual(intake.cite(self.root, 'handoff.md', 38)['text'], '- [ ] Review file 36')
        self.assertRaises(ValueError, intake.cite, self.root, 'handoff.md', 43)
        self.assertRaises(ValueError, intake.cite, self.root, 'handoff.md', True)
        path.write_text('Owner: Someone new')
        self.assertNotEqual(intake.cite(self.root, 'handoff.md', 1)['sha256'], best['sha256'])

    def test_structured_sources(self):
        self.write('review.csv', '\ufeffOwner,Task\n"Alice, A","Review\nnotes"\nJanet,Sign off\n')
        self.write('next.tsv', 'Task\tDue\nPublish\tJune\n')
        self.write('people.json', '[{"owner": "Jim"}, {"project": "Acme", "status": "open"}]')
        self.assertEqual(intake.cite(self.root, 'review.csv', 2)['text'],
                         'Owner: Alice, A | Task: Review notes')
        self.assertEqual(intake.cite(self.root, 'review.csv', 4)['text'], 'Owner: Janet | Task: Sign off')
        self.assertEqual(intake.cite(self.root, 'next.tsv', 2)['text'], 'Task: Publish | Due: June')
        self.assertEqual(intake.cite(self.root, 'people.json', 2)['text'], 'project: Acme | status: open')
        self.assertEqual(self.scan()['skipped'], [])

    def test_safe_office_parts(self):
        with zipfile.ZipFile(self.root / 'report.docx', 'w') as z:
            z.writestr('word/document.xml', '<doc><p><t>Owner: </t><t>Julia</t></p></doc>')
            z.writestr('../do-not-extract.txt', 'irrelevant')
        with zipfile.ZipFile(self.root / 'orders.xlsx', 'w') as z:
            z.writestr('xl/sharedStrings.xml', '<sst><si><t>Owner</t></si></sst>')
            z.writestr('xl/worksheets/sheet1.xml',
                       '<d><row><c t="s" r="A1"><v>0</v></c></row>'
                       '<row r="7"><c t="inlineStr" r="A7"><is><t>Julia</t></is></c></row></d>')
        self.assertEqual(intake.cite(self.root, 'report.docx', 1)['text'], 'Owner: Julia')
        self.assertEqual(intake.cite(self.root, 'orders.xlsx', 2)['text'], 'Sheet 1 row 7 | Owner: Julia')
        with zipfile.ZipFile(self.root / 'other.docx', 'w') as z:
            z.writestr('word/document.xml', '<!DOCTYPE x><doc/>')
        self.assertEqual(self.scan()['skipped'], [{'path': 'other.docx', 'reason': 'unsafe_xml'}])
        with zipfile.ZipFile(self.root / 'orders.xlsx', 'a') as z:
            z.writestr('xl/workbook.xml', '<workbook><sheet state="hidden"/></workbook>')
        self.assertRaisesRegex(ValueError, 'office_hidden', intake.cite, self.root, 'orders.xlsx', 2)

    def test_secret_and_control_characters_outside_preview(self):
        for unsafe in ('SECRET_ACCESS_KEY=private-marker', 'github_pat_' + 'a' * 40,
                       'Bearer ' + 'b' * 30, 'my password is private-marker', '\x1b[31m'):
            with self.subTest(unsafe=unsafe):
                self.write('memo.md', 'public\n' * 40 + unsafe)
                self.assertFalse(self.scan()['sources'])
                self.assertRaises(ValueError, intake.cite, self.root, 'memo.md', 1)

    def test_unsafe_and_malformed_sources(self):
        self.write('normal.md', 'Owner: one')
        self.write('.env.prod', 'private-marker')
        self.write('.taf/state.json', '{"field":"private-marker"}')
        self.write('node_modules/mod/file.js', 'private-marker')
        self.write('my-credentials.txt', 'private-marker')
        self.write('incident.log.md', ('public\n' * 40) + 'API_KEY=private-marker')
        self.write('data.json', '{"aws_secret_access_key": "private-marker"}')
        self.write('copy.txt', 'this file is a hard link')
        os.link(self.root / 'copy.txt', self.root / 'also.txt')
        self.write('garbled.docx', 'not a zip')
        self.write('nonsense.json', '{')
        self.write('embedded.txt', 'a\x00b')
        self.write('image.pdf', 'unsupported')
        (self.root / 'alias.md').symlink_to('normal.md')
        (self.root / 'alias').symlink_to('.taf')
        os.mkfifo(self.root / 'pipe.txt')
        report = self.scan()
        self.assertEqual([s['path'] for s in report['sources']], ['normal.md'])
        self.assertNotIn('private-marker', json.dumps(report))
        for path in ('../normal.md', '/normal.md', './normal.md', 'alias.md', 'alias/state.json',
                     '.taf/state.json', 'node_modules/mod/file.js', 'incident.log.md',
                     'copy.txt', 'pipe.txt', 'data.json', 'image.pdf', 'my-credentials.txt'):
            with self.subTest(path=path):
                self.assertRaises(ValueError, intake.cite, self.root, path, 1)

    def test_git_ignore_and_nested_repo(self):
        subprocess.run(['git', '-C', self.root, 'init', '-q'], check=True)
        self.write('.gitignore', 'inbox/private*.md\n')
        self.write('inbox/private copy.md', 'private-marker')
        self.write('inbox/work.md', 'Owner: Frank')
        self.write('nested/.git/config', '')
        self.write('nested/prose.txt', 'private-marker')
        report = self.scan()
        self.assertEqual([x['path'] for x in report['sources']], ['inbox/work.md'])
        self.assertNotIn('private-marker', json.dumps(report))
        self.assertRaises(ValueError, intake.cite, self.root, 'inbox/private copy.md', 1)
        self.assertRaises(ValueError, intake.cite, self.root, 'nested/prose.txt', 1)
        with patch('taf.intake.subprocess.run', side_effect=OSError):
            self.assertEqual(self.scan()['sources'], [])
            self.assertRaises(ValueError, intake.cite, self.root, 'inbox/work.md', 1)

    def test_explicit_limits(self):
        self.write('large.md', 'x' * (intake.MAX_FILE + 1))
        self.write('other.md', 'x' * 500)
        self.write('Acme.md', 'summary')
        with patch('taf.intake.MAX_FILES', 1):
            report = self.scan()
            self.assertTrue(report['truncated'])
            self.assertEqual(report['sources'][0]['path'], 'Acme.md')
            self.assertEqual([x['reason'] for x in report['skipped']], ['oversize', 'scan_limit'])
            self.assertEqual(len(intake.cite(self.root, 'other.md', 1)['text']), 320)
            self.assertRaises(ValueError, intake.cite, self.root, 'large.md', 1)
        with patch('taf.intake.MAX_ENTRIES', 1):
            self.assertTrue(self.scan()['truncated'])
