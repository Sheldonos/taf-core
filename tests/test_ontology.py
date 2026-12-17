import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from taf.intake import scan
from taf.ontology import build_map


def source(path, *lines):
    return {'path': path, 'sha256': hashlib.sha256('\n'.join(lines).encode()).hexdigest(),
            'excerpts': [{'line': i, 'text': t} for i, t in enumerate(lines, 1)]}


def triples(graph):
    names = {n['id']: n['label'] for n in graph['nodes']}
    return {(names[e['from']], e['relation'], names[e['to']]) for e in graph['edges']}


class OntologyTests(unittest.TestCase):
    def test_distinct_ticket_statuses_do_not_conflict_with_the_goal(self):
        rows = source('recipients.tsv', 'Ticket: 12 | Status: Done', 'Ticket: 13 | Status: Open')
        graph = build_map('Fix intake', [rows])
        self.assertFalse(graph['conflicts'])
        self.assertIn(('Ticket 12', 'has_status', 'Done'), triples(graph))
        self.assertIn(('Ticket 13', 'has_status', 'Open'), triples(graph))
        more = source('later.csv', 'Ticket ID: 12 | Status: Reopened')
        self.assertEqual(len(build_map('Fix intake', [rows, more])['conflicts']), 1)

    def test_real_intake_mixed_formats(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / 'guide.md').write_text(
                '# Project: Raven\n## Workflow — Onboarding\n- **Owner**: Bea\n'
                '- **Task:** Set up account\nSystem: CRM\n- [x] Verify access\n'
                '## Acceptance criteria\n- Form signed\n- Access granted\n')
            (root / 'tasks.csv').write_text(
                'Owner,Task,Dependency,Status,Due Date\n'
                'Sam,Send kit,Set up account,Pending,Friday\n')
            (root / 'policy.json').write_text(
                '{"task":"Send kit","rule":"No unapproved mail","approver":"Pat"}')
            graph = build_map('Finish onboarding', scan(root, 'Finish onboarding')['sources'])
        self.assertEqual(graph['nodes'][0]['type'], 'deliverable')
        self.assertTrue({
            ('Finish onboarding', 'includes', 'Raven'),
            ('Raven', 'includes', 'Onboarding'),
            ('Onboarding', 'owned_by', 'Bea'),
            ('Onboarding', 'has_step', 'Set up account'),
            ('Set up account', 'uses', 'CRM'),
            ('Verify access', 'has_status', 'checked'),
            ('Onboarding', 'accepted_when', 'Form signed'),
            ('Onboarding', 'accepted_when', 'Access granted'),
            ('Send kit', 'depends_on', 'Set up account'),
            ('Send kit', 'owned_by', 'Sam'),
            ('Send kit', 'due_on', 'Friday'),
            ('Send kit', 'has_status', 'Pending'),
            ('Send kit', 'follows_rule', 'No unapproved mail'),
            ('Send kit', 'approved_by', 'Pat'),
        }.issubset(triples(graph)))
        self.assertFalse(graph['conflicts'])
        self.assertTrue(all(e['methods'] == ['extracted'] for e in graph['edges']))

    def test_owner_conflict_aliases_and_freshness(self):
        a = source('a.md', 'Sam owns setup.', 'Setup uses Billing.')
        b = source('b.csv', 'Task: SETUP | Assignee: sam | Tool: Payroll', 'Task: setup | Owner: Kim')
        g = build_map('Launch', [a, b])
        self.assertEqual(g, build_map('Launch', [b, a]))
        [conflict] = g['conflicts']
        self.assertEqual(conflict['relation'], 'owned_by')
        refs = {item['label']: item['sources'] for item in conflict['values']}
        self.assertEqual(refs['Sam'], [{'path': s['path'], 'line': 1, 'sha256': s['sha256']}
                                       for s in (a, b)])
        self.assertEqual(refs['Kim'][0]['line'], 2)
        a['sha256'] = 'f' * 64
        self.assertNotEqual(conflict['id'], build_map('Launch', [a, b])['conflicts'][0]['id'])

    def test_owner_fields_follow_table_subject(self):
        data = source('directory.csv', 'System: IdP | Owner: Dee', 'System: CRM | Owner: Ari',
                      'Customer: Leo | Owner: Andy', 'Customer: Ed | Owner: Val')
        graph = build_map('Onboard', [data])
        self.assertFalse(graph['conflicts'])
        self.assertIn(('IdP', 'owned_by', 'Dee'), triples(graph))
        self.assertIn(('Ed', 'owned_by', 'Val'), triples(graph))

    def test_scoped_tasks_and_proposals(self):
        data = source('tracker.csv', 'Customer: Acme | Task: Launch | Owner: Ana',
                      'Customer: Beta | Task: Launch | Owner: Bo')
        claim = dict(subject_type='task', subject='Launch', relation='owned_by',
                     object_type='actor', object='Zee', path='tracker.csv', line=2)
        self.assertFalse(build_map('Kickoff', [data])['conflicts'])
        graph = build_map('Kickoff', [data], [claim])
        [conflict] = graph['conflicts']
        self.assertEqual({item['label'] for item in conflict['values']}, {'Bo', 'Zee'})

    def test_code_and_truncated_claims_do_not_generate_assertions(self):
        assets = [source('app.py', 'status = user.status', 'policy = DEFAULT',
                         'raise ValueError("This requires Python")'),
                  source('notes.md', 'Requirement: Always ensure the…', 'It works. Some tool uses CRM.')]
        self.assertEqual(build_map('Ship', assets)['edges'], [])

    def test_supplemental_claim_needs_real_locator_and_is_only_a_proposal(self):
        note = source('notes.md', 'Taylor usually looks after the portal.')
        claim = dict(subject_type='system', subject='Portal', relation='owned_by',
                     object_type='actor', object='Taylor', path='notes.md', line=1)
        graph = build_map('Prepare release', [note], [claim, claim])
        [edge] = graph['edges']
        self.assertEqual(edge['methods'], ['proposed'])
        self.assertEqual(edge['sources'], [{'path': 'notes.md', 'line': 1, 'sha256': note['sha256']}])
        for change in (dict(line=True), dict(line=4), dict(path='../notes.md'), dict(path=[]),
                       dict(subject=''), dict(object=None), dict(object='x' * 501),
                       dict(relation='not a relation'), dict(subject_type=7), dict(verified=True)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_map('Prepare release', [note], [{**claim, **change}])

    def test_empty_and_malformed_sources(self):
        self.assertEqual(build_map('Prepare release', [])['edges'], [])
        for bad in (None, {}, [None], [source('../x', 'OK')], [source('x'), source('x')],
                    [dict(source('x'), sha256='fake')], [dict(source('x'), excerpts=[None])]):
            with self.subTest(sources=bad), self.assertRaises(ValueError):
                build_map('Prepare release', bad)
