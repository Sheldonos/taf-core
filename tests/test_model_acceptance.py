"""Cross-record acceptance journeys and process-level concurrency."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from taf import records
from taf.core import Store, TafError, initialize, repo
from test_model import make


class ModelAcceptance(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        initialize(*repo(self.root)); self.store=Store(self.root)
    def tearDown(self): self.tmp.cleanup()
    def add(self,k,**kw): return records.add(self.store,make(k,**kw))
    def edit(self,r,**kw): return records.update(self.store,r['id'],dict(r,**kw),r['record_version'])
    def move(self,r,to,**kw): return records.transition(self.store,r['id'],to,'acceptance',r['record_version'],**kw)

    def test_reference_journey(self):
        # Create drafts first, then bind their real allocated IDs.
        u=self.add('use_case'); req=self.add('requirement',use_case_refs=[u['id']]); req=self.move(req,'active')
        c=self.add('capability',use_case_refs=[u['id']],requirement_refs=[req['id']]); c=self.move(c,'missing')
        u=self.edit(u,capability_refs=[c['id']]); u=self.move(u,'active')
        asset=self.add('asset',capability_refs=[c['id']]); asset=self.move(asset,'active')
        c=self.edit(c,asset_refs=[asset['id']]); c=self.move(c,'implemented')
        evidence=self.add('evidence'); f=self.add('finding',evidence_refs=[evidence['id']],affected_refs=[u['id'],req['id'],c['id'],asset['id']]); f=self.move(f,'confirmed')
        decision=self.add('decision',affected_refs=[f['id']]); decision=self.move(decision,'awaiting_decision')
        decision=self.edit(decision,selected_option='A',rationale='correct status',decision_maker='owner'); decision=self.move(decision,'decided')
        change=self.add('change',addresses_refs=[f['id'],req['id'],decision['id']],affected_asset_refs=[asset['id']]); change=self.move(change,'planned'); change=self.move(change,'in_progress'); change=self.move(change,'completed')
        f=self.move(f,'in_progress'); f=self.move(f,'fixed_pending_verification')
        with self.assertRaises(TafError): self.move(f,'verified_fixed')
        v=self.add('verification',target_refs=[f['id'],req['id']],evidence_refs=[evidence['id']],context={'baseline_ref':'BASE-001','environment':'local'})
        f=self.move(f,'verified_fixed',verification=v['id'])
        result=records.validate(self.store)
        self.assertNotEqual(result['domain_result'],'invalid',result['diagnostics'])
        self.assertIn('freshness',result['limitations'][0]); self.assertEqual(f['status'],'verified_fixed')
        # Historical revisions remain readable on disk.
        old=json.loads((self.store.path(f['id'])/'revisions/000001.json').read_text()); self.assertEqual(old['status'],'suspected')

    def test_supersession_cycle_and_incomplete(self):
        a=self.add('decision',supersedes_ref='DEC-002'); b=self.add('decision',supersedes_ref=a['id'])
        result=records.validate(self.store)
        codes=[d['code'] for d in result['diagnostics']]
        self.assertIn('SUPERSESSION_CYCLE',codes); self.assertIn('INCOMPLETE_SUPERSESSION',codes)

    def test_error_and_draft_incomplete_both_reported(self):
        u=self.add('use_case',capability_refs=['CAP-999'])
        # Corruption can be introduced by non-TAF writers; validation must find it.
        d=self.store.path(u['id']); p=d/'revisions/000001.json'; r=json.loads(p.read_text()); r['unexpected']=1; p.write_text(json.dumps(r))
        out=records.validate(self.store)
        self.assertEqual(out['domain_result'],'invalid')
        self.assertIn('error',[x['severity'] for x in out['diagnostics']]); self.assertIn('incomplete',[x['severity'] for x in out['diagnostics']])

    def test_legacy_records_not_rewritten(self):
        scope=self.store.read('SCP-001'); scope=self.store.update(scope['id'],dict(scope,exclusions=['legacy']),1)
        path=self.store.path(scope['id'])/'revisions/000002.json'; before=path.read_bytes()
        result=records.validate(self.store); self.assertIn('LEGACY_EXCLUSION',[x['code'] for x in result['diagnostics']]); self.assertEqual(before,path.read_bytes())

    def test_process_creators_unique_ids(self):
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        f=self.root/'u.json'; f.write_text(json.dumps(make('use_case')))
        cmd=[sys.executable,'-m','taf.cli','record','add','--file',str(f),'--project',str(self.root),'--json']
        a=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
        b=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
        results=[]
        for p in (a,b):
            out,err=p.communicate(timeout=20); result=json.loads(out)
            if p.returncode==2:
                retry=subprocess.run(cmd,capture_output=True,text=True,env=env,timeout=20); self.assertEqual(retry.returncode,0,retry.stdout+retry.stderr); result=json.loads(retry.stdout)
            else: self.assertEqual(p.returncode,0,out+err)
            results.extend(result['record_refs'])
        self.assertEqual(set(results),{'UC-001','UC-002'})

    def test_concurrent_update_two_processes(self):
        u=self.add('use_case'); f=self.root/'u.json'; f.write_text(json.dumps(dict(u,goal='updated')))
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        cmd=[sys.executable,'-m','taf.cli','record','update',u['id'],'--file',str(f),'--expected-version','1','--project',str(self.root),'--json']
        a=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env); b=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
        exits=[]
        for p in (a,b): p.communicate(timeout=20); exits.append(p.returncode)
        self.assertEqual(exits.count(0),1); self.assertTrue(any(x in (2,3) for x in exits))
        self.assertEqual(self.store.read(u['id'])['record_version'],2)

    def test_increment1_fixture_compatibility(self):
        import shutil
        shutil.rmtree(self.root / '.taf')
        fixture=Path(__file__).parent / 'fixtures/increment1-store'
        shutil.copytree(fixture, self.root / '.taf')
        store=Store(self.root); store.check(); before=store.read('SCP-001')
        self.assertEqual(before['exclusions'], ['legacy exclusion'])
        self.assertIn('LEGACY_EXCLUSION', [d['code'] for d in records.validate(store)['diagnostics']])
        converted=dict(before, exclusions=[{'description':'legacy exclusion','reason':'documented'}])
        updated=records.update(store, before['id'], converted, before['record_version'])
        self.assertEqual(updated['record_version'], 3)
        self.assertEqual(json.loads((store.path('SCP-001')/'revisions/000002.json').read_text())['exclusions'], ['legacy exclusion'])

    def test_invalid_field_types_produce_diagnostics(self):
        from taf.model import validate_record
        values=[None, 1, [], {}, [{'bad':'value'}]]
        for kind in ('use_case','requirement','finding','capability','asset','decision','change','evidence','verification'):
            base=make(kind); base['status']={'finding':'confirmed','verification':'completed','evidence':'captured','change':'completed','decision':'decided','capability':'implemented','asset':'active','requirement':'active','use_case':'active'}[kind]
            for field in list(base):
                for value in values:
                    item=dict(base); item[field]=value
                    with self.subTest(kind=kind,field=field,value=value):
                        self.assertIsInstance(validate_record(item,{}), list)

    def test_scope_creation_and_active_contract(self):
        scope=records.add(self.store, {'type':'scope','title':'Release scope','purpose_kind':'use_case_assessment','objective':'Prepare','included_use_cases':[],'target_environments':['local'],'exclusions':[]})
        with self.assertRaises(TafError): self.move(scope,'active')
        self.assertEqual(scope['id'],'SCP-002')

    def test_store_lock_blocks_validation_and_transition(self):
        from taf.core import lock
        u=self.add('use_case'); path=self.store.base/'locks/store.lock'
        with lock(path):
            with self.assertRaises(TafError) as e: records.validate(self.store)
            self.assertEqual(e.exception.code,'LOCK_HELD')
            with self.assertRaises(TafError) as e: self.move(u,'deferred')
            self.assertEqual(e.exception.code,'LOCK_HELD')
        self.assertEqual(self.store.read(u['id'])['status'],'draft')

    def test_absolute_evidence_path_rejected(self):
        with self.assertRaises(TafError):
            self.add('evidence', location={'kind':'repository_path','path':'/etc/passwd'}, observation=None)

    def test_invalid_nested_reference_is_reported(self):
        f=self.add('finding'); e=self.add('evidence')
        with self.assertRaises(TafError): self.add('verification', target_refs=[f['id']], evidence_refs=[e['id']], context={'environment':'local','baseline_ref':'UC-001'})

    def test_malformed_record_does_not_prevent_other_diagnostics(self):
        u=self.add('use_case',capability_refs=['CAP-999']); f=self.add('finding')
        (self.store.path(f['id'])/'revisions/000001.json').write_text('invalid json')
        result=records.validate(self.store)
        self.assertEqual(result['domain_result'],'invalid')
        self.assertIn('CORRUPT_RECORD',[d['code'] for d in result['diagnostics']])
        self.assertIn('REF_NOT_FOUND',[d['code'] for d in result['diagnostics']])
        single=records.validate(self.store,f['id']); self.assertEqual(single['diagnostics'][0]['code'],'CORRUPT_RECORD')

    def test_evidence_capture_time_and_contract_shape(self):
        with self.assertRaises(TafError): self.add('evidence',capture_context={'environment':'local'})
        with self.assertRaises(TafError): self.add('evidence',capture_context={'environment':'local','observed_at':'not-a-time'})
        with self.assertRaises(TafError): self.add('capability',contract={'inputs':[],'surprise':'value'})

    def test_draft_malformed_fields_are_errors(self):
        with self.assertRaises(TafError): self.add('use_case', actor=['not a string'])
        with self.assertRaises(TafError): self.add('decision', options=[{'id':'A','description':'ok','unknown':True}])

    def test_corrupted_evidence_cannot_close_finding(self):
        e=self.add('evidence'); f=self.add('finding', evidence_refs=[e['id']]); f=self.move(f,'confirmed'); f=self.move(f,'in_progress'); f=self.move(f,'fixed_pending_verification')
        v=self.add('verification', target_refs=[f['id']], evidence_refs=[e['id']])
        path=self.store.path(e['id'])/'revisions/000001.json'; value=json.loads(path.read_text()); value.pop('captured_by'); path.write_text(json.dumps(value))
        with self.assertRaises(TafError): self.move(f,'verified_fixed',verification=v['id'])
        self.assertEqual(self.store.read(f['id'])['status'],'fixed_pending_verification')

    def test_stored_envelope_timestamp_is_validated(self):
        u=self.add('use_case'); path=self.store.path(u['id'])/'revisions/000001.json'
        value=json.loads(path.read_text()); value['created_at']='not-a-time'; path.write_text(json.dumps(value))
        result=records.validate(self.store,u['id'])
        self.assertTrue(any(d['field']=='created_at' and d['severity']=='error' for d in result['diagnostics']))

    def test_nested_unknown_rejected(self):
        with self.assertRaises(TafError): self.add('asset',location={'kind':'repository_path','path':'ok','unexpected':'x'})

if __name__=='__main__': unittest.main()
