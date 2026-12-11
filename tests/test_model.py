"""Increment 2 model, reference, and transition acceptance tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from taf.core import Store, TafError, initialize, repo
from taf import records


def make(kind, **kw):
    defaults = {
      'use_case': {'title':'Release','actor':'Engineer','goal':'Prepare','entry_points':['request'],'acceptance_criteria':['correct'],'failure_recovery_reason':'No persisted work','capability_refs':[]},
      'requirement': {'title':'Correct status','statement':'HOLD is distinct','origin':{'kind':'user_instruction','description':'request'},'acceptance_criteria':['distinct'],'use_case_refs':[]},
      'finding': {'title':'Status mismatch','classification':'defect','severity':'high','observation':'HOLD exits zero','expected_behavior':'Nonzero','evidence_refs':[],'affected_refs':[],'verification_refs':[]},
      'capability': {'title':'Readiness','purpose':'Report status','contract':{'inputs':[],'outputs':[],'behavior':[],'failure_behavior':[]},'use_case_refs':[],'requirement_refs':[],'asset_refs':[],'gap_reason':'Not yet implemented'},
      'asset': {'title':'Command','kind':'command','purpose':'Run check','location':{'kind':'repository_path','path':'src/cli.py'},'capability_refs':[],'responsibility':'Project command','contract':{'inputs':[]}},
      'decision': {'title':'Exit status','context':'HOLD','decision_kind':'product','options':[{'id':'A','description':'nonzero'},{'id':'B','description':'zero'}], 'selected_option':None,'rationale':None,'decision_maker':None,'affected_refs':[]},
      'change': {'title':'Fix status','summary':'Fix HOLD','addresses_refs':[],'affected_asset_refs':[],'implementation_context':'git:123','verification_refs':[]},
      'evidence': {'title':'Output','kind':'test_output','description':'Observed status','capture_context':{'environment':'local','observed_at':'2026-12-10T15:00:00Z'},'observation':'exit 1','captured_by':'tester','limitations':[]},
      'verification': {'title':'Check','claim':'HOLD fails','target_refs':[],'method':{'kind':'test','procedure':'run test'},'result':'pass','context':{'external_description':'git:123','environment':'local'},'attestation':{'recorded_by':'tester','performed_by':'tester','independent_of_implementation':False},'evidence_refs':[],'limitations':[]},
    }
    return {'type':kind,**defaults[kind],**kw}

class ModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        initialize(*repo(self.root)); self.store=Store(self.root)
    def tearDown(self): self.tmp.cleanup()
    def add(self,kind,**kwargs): return records.add(self.store,make(kind,**kwargs))
    def change(self,r,**kwargs): return records.update(self.store,r['id'],dict(r,**kwargs),r['record_version'])
    def move(self,r,to,**kw): return records.transition(self.store,r['id'],to,'test reason',r['record_version'],**kw)
    def test_all_record_types_and_append_only(self):
        created={}
        for k in ('use_case','requirement','finding','capability','asset','decision','change','evidence'):
            created[k]=self.add(k)
        v=self.add('verification',target_refs=[created['finding']['id']],evidence_refs=[created['evidence']['id']])
        self.assertEqual(v['id'],'VER-001')
        for r in (v,created['evidence']):
            with self.assertRaises(TafError): records.update(self.store,r['id'],r,1)
    def test_use_case_capability_draft_bootstrap(self):
        u=self.add('use_case'); c=self.add('capability',use_case_refs=[u['id']]); c=self.move(c,'missing')
        u=self.change(u,capability_refs=[c['id']]); u=self.move(u,'active'); self.assertEqual(u['status'],'active')
        with self.assertRaises(TafError): self.move(c,'retired')
    def test_draft_missing_vs_wrong_prefix(self):
        u=self.add('use_case',capability_refs=['CAP-999']); result=records.validate(self.store)
        self.assertEqual(result['domain_result'],'valid_with_incomplete_drafts')
        with self.assertRaises(TafError): self.move(u,'active')
        with self.assertRaises(TafError): self.add('use_case',capability_refs=['EVD-999'])
    def test_finding_verification_guard_and_reopen(self):
        f=self.add('finding')
        with self.assertRaises(TafError): self.move(f,'confirmed')
        e=self.add('evidence'); f=self.change(f,evidence_refs=[e['id']]); f=self.move(f,'confirmed'); f=self.move(f,'in_progress'); f=self.move(f,'fixed_pending_verification')
        with self.assertRaises(TafError): self.move(f,'verified_fixed')
        v=self.add('verification',target_refs=[f['id']],evidence_refs=[e['id']]); f=self.move(f,'verified_fixed',verification=v['id'])
        self.assertEqual(f['status'],'verified_fixed'); self.assertEqual(self.move(f,'confirmed')['status'],'confirmed')
    def test_pass_without_evidence_and_invalid_context(self):
        f=self.add('finding')
        with self.assertRaises(TafError): self.add('verification',target_refs=[f['id']])
        e=self.add('evidence')
        with self.assertRaises(TafError): self.add('verification',target_refs=[f['id']],evidence_refs=[e['id']],context={'environment':'local'})
    def test_decision_supersession_and_cycle(self):
        d=self.add('decision'); d=self.move(d,'awaiting_decision')
        with self.assertRaises(TafError): self.move(d,'decided')
        d=self.change(d,selected_option='A',rationale='reliable',decision_maker='owner'); d=self.move(d,'decided')
        with self.assertRaises(TafError): self.change(d,selected_option='B')
        n=self.add('decision',supersedes_ref=d['id']); n=self.move(n,'awaiting_decision'); n=self.change(n,selected_option='B',rationale='changed',decision_maker='owner'); n=self.move(n,'decided')
        self.assertIn('INCOMPLETE_SUPERSESSION',[x['code'] for x in records.validate(self.store)['diagnostics']])
        d=self.move(d,'superseded',replacement=n['id']); self.assertNotIn('INCOMPLETE_SUPERSESSION',[x['code'] for x in records.validate(self.store)['diagnostics']])
    def test_completed_change_immutable(self):
        f=self.add('finding'); c=self.add('change',addresses_refs=[f['id']]); c=self.move(c,'planned'); c=self.move(c,'in_progress'); c=self.move(c,'completed')
        with self.assertRaises(TafError): self.change(c,implementation_context='git:456')
    def test_reference_type_and_path(self):
        with self.assertRaises(TafError): self.add('use_case',capability_refs=['EVD-001'])
        with self.assertRaises(TafError): self.add('asset',location={'kind':'repository_path','path':'../secret'})
    def test_invalid_update_status_and_stale_version(self):
        u=self.add('use_case')
        with self.assertRaises(TafError): self.change(u,status='active')
        u2=self.change(u,goal='new goal')
        with self.assertRaises(TafError): self.change(u,goal='stale')
        self.assertEqual(self.store.read(u['id'])['record_version'],u2['record_version'])
    def test_concurrent_create(self):
        def create(i):
            try: return self.add('use_case',title=f'case {i}')['id']
            except TafError as e: return e.code
        with ThreadPoolExecutor(max_workers=2) as pool: out=list(pool.map(create,range(2)))
        self.assertEqual(len(set(out)),2); self.assertTrue(any(x.startswith('UC-') for x in out))
    def test_transition_interruption_preserves_head(self):
        u=self.add('use_case'); from taf import records as module
        real=module.write_new
        def broken(path,data):
            if path.name=='HEAD': raise OSError('failure')
            return real(path,data)
        with patch('taf.records.write_new',side_effect=broken):
            with self.assertRaises(OSError): self.move(u,'deferred')
        self.assertEqual(self.store.read(u['id'])['record_version'],1)
    def test_legacy_scope_and_validation(self):
        s=self.store.read('SCP-001'); s=self.store.update('SCP-001',dict(s,exclusions=['legacy']),1)
        out=records.validate(self.store); self.assertIn('LEGACY_EXCLUSION',[d['code'] for d in out['diagnostics']])
        with self.assertRaises(TafError): self.change(s,objective='new')
    def test_cli_add_list_validate(self):
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        f=self.root/'input.json'; f.write_text(json.dumps(make('use_case')))
        def run(*args):
            p=subprocess.run([sys.executable,'-m','taf.cli',*args,'--project',str(self.root),'--json'],env=env,capture_output=True,text=True)
            return p.returncode,json.loads(p.stdout)
        code,out=run('record','add','--file',str(f)); self.assertEqual(code,0,out); self.assertEqual(out['record_refs'],['UC-001'])
        code,out=run('record','list','--type','use_case'); self.assertEqual(out['records'][0]['id'],'UC-001')
        code,out=run('validate'); self.assertEqual(code,0,out); self.assertNotIn('ready',out['domain_result'])

if __name__=='__main__': unittest.main()
