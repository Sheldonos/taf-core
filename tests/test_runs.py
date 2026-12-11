"""Increment 3 audit-run tracking acceptance tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from taf import records, runs
from taf.core import Store, TafError, initialize, repo
from test_model import make


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        initialize(*repo(self.root)); self.store=Store(self.root)
        scope=self.store.read('SCP-001'); scope=records.update(self.store,scope['id'],dict(scope,objective='Discover release',purpose_kind='discovery',target_environments=['local']),1)
        records.transition(self.store,scope['id'],'active','Scope defined',scope['record_version'])
        self.run=runs.start(self.store,'full_baseline','SCP-001','BASE-001','Audit local release','local')
    def tearDown(self): self.tmp.cleanup()
    def add(self,k,**kw): return records.add(self.store,make(k,**kw))
    def move(self,r,to,**kw): return records.transition(self.store,r['id'],to,'test',r['record_version'],**kw)
    def gate(self,key,state='pass',reason='recorded',details=None):
        self.run=runs.set_gate(self.store,self.run['id'],key,state,reason,self.run['record_version'],details or {})
        return self.run
    def evidence(self): return self.add('evidence')
    def ready_audit(self):
        e=self.evidence(); self.gate('repository_discovery',details={'evidence_refs':[e['id']],'architecture_map_ref':e['id']})
        inv={'checklist':{'name':'audit-checklist.md','version_or_digest':'sha256:test','availability':'available'},'declared_areas':['auth']}
        self.run=runs.set_inventory(self.store,self.run['id'],inv,self.run['record_version'])
        self.run=runs.set_area(self.store,self.run['id'],'auth',{'disposition':'no_issue_found','inspection_basis':'source inspected'},self.run['record_version'])
        self.gate('technical_audit',details={'evidence_refs':[e['id']]})
        return e
    def test_start_atomic_slots_and_scope_pins(self):
        self.assertEqual(self.run['status'],'running'); self.assertEqual(set(self.run['gates']),set(runs.GATES))
        self.assertEqual(self.run['scope_snapshot'],{'record_id':'SCP-001','record_version':3})
        scope=self.store.read('SCP-001'); records.update(self.store,scope['id'],dict(scope,objective='changed'),scope['record_version'])
        self.assertEqual(self.store.read(self.run['id'])['scope_snapshot']['record_version'],3)
        self.assertNotEqual(records.validate(self.store)['domain_result'],'invalid')
    def test_change_profile_requires_inputs(self):
        with self.assertRaises(TafError): runs.start(self.store,'change_reassessment','SCP-001','BASE-001','change','local')
    def test_inventory_coverage_and_stage_dependencies(self):
        e=self.evidence()
        with self.assertRaises(TafError): self.gate('technical_audit',details={'evidence_refs':[e['id']]})
        self.gate('repository_discovery',details={'evidence_refs':[e['id']],'architecture_map_ref':e['id']})
        inv={'checklist':{'name':'checklist','version_or_digest':'v1','availability':'available'},'declared_areas':['auth','build']}
        self.run=runs.set_inventory(self.store,self.run['id'],inv,self.run['record_version'])
        with self.assertRaises(TafError): runs.set_area(self.store,self.run['id'],'auth',{'disposition':'no_issue_found'},self.run['record_version'])
        self.run=runs.set_area(self.store,self.run['id'],'auth',{'disposition':'no_issue_found','inspection_basis':'read source'},self.run['record_version'])
        with self.assertRaises(TafError): self.gate('technical_audit',details={'evidence_refs':[e['id']]})
        self.run=runs.set_area(self.store,self.run['id'],'build',{'disposition':'not_applicable','reason':'no build'},self.run['record_version'])
        self.gate('technical_audit',details={'evidence_refs':[e['id']]})
        with self.assertRaises(TafError): self.gate('product_decisions','not_applicable',details={})
        self.gate('product_decisions','not_applicable',details={'inspection_basis':'No decision findings in declared inventory'})
    def test_omission_requires_all_fields(self):
        e=self.evidence()
        with self.assertRaises(TafError): self.gate('repository_discovery','omitted',details={'operator_attestation':'requested'})
        self.gate('repository_discovery','omitted',details={'operator_attestation':'user requested','instruction_reference':'chat turn','prior_evidence_refs':[e['id']],'limitation':'not inspected'})
        with self.assertRaises(TafError): self.gate('technical_audit',details={'evidence_refs':[e['id']]})
    def test_product_decision_blocks_but_custom_independent_proceeds(self):
        e=self.ready_audit(); f=self.add('finding',classification='product_decision')
        f=records.update(self.store,f['id'],dict(f,evidence_refs=[e['id']]),f['record_version']); f=self.move(f,'confirmed')
        self.run=runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])
        with self.assertRaises(TafError): self.gate('product_decisions','not_applicable',details={'inspection_basis':'inventory checked'})
        self.gate('product_decisions','blocked',details={'blocker_refs':[f['id']],'next_action':'choose'})
        self.run=runs.add_custom_gate(self.store,self.run['id'],'custom_independent',['technical_audit'],self.run['record_version'])
        self.run=runs.set_custom_gate(self.store,self.run['id'],'custom_independent','pass','done',self.run['record_version'],{'evidence_refs':[e['id']]})
        self.assertEqual(self.run['status'],'running')
        self.assertEqual(self.run['gates']['custom_independent']['state'],'pass')
        d=self.add('decision',affected_refs=[f['id']]); d=self.move(d,'awaiting_decision'); d=records.update(self.store,d['id'],dict(d,selected_option='A',rationale='chosen',decision_maker='owner'),d['record_version']); d=self.move(d,'decided')
        self.gate('product_decisions','pass',details={'record_refs':[d['id']],'inspection_basis':'inventory reviewed'})
        self.assertEqual(self.run['gates']['product_decisions']['state'],'pass')
    def test_unknown_dependencies_and_cycles(self):
        with self.assertRaises(TafError): runs.add_custom_gate(self.store,self.run['id'],'custom_bad',['unknown'],self.run['record_version'])
        self.run=runs.add_custom_gate(self.store,self.run['id'],'custom_a',['initiate'],self.run['record_version'])
        raw=copy_run(self.run); raw['gates']['custom_a']['dependencies']=['custom_a']
        self.assertIn('GATE_CYCLE',[x['code'] for x in runs.run_diagnostics(raw,{})])
    def test_fail_gate_needs_reference_and_prior_failure_evidence(self):
        e=self.evidence()
        with self.assertRaises(TafError): self.gate('repository_discovery','fail',details={'evidence_refs':[e['id']]})
        with self.assertRaises(TafError): self.gate('repository_discovery','blocked',details={'next_action':'wait'})
        with self.assertRaises(TafError): self.gate('repository_discovery','pass',details={'evidence_refs':[e['id']],'preexisting':True})
    def test_pause_resume_match_and_changed(self):
        self.run=runs.checkpoint(self.store,self.run['id'],{'reason':'pause','next_actions':['continue']},self.run['record_version'])
        self.run=runs.pause(self.store,self.run['id'],'pause',self.run['record_version'])
        self.run=runs.resume(self.store,self.run['id'],self.run['record_version']); self.assertEqual(self.run['context_review']['state'],'repository_match')
        self.run=runs.pause(self.store,self.run['id'],'pause',self.run['record_version']); (self.root/'new').write_text('changed')
        self.run=runs.resume(self.store,self.run['id'],self.run['record_version']); self.assertEqual(self.run['context_review']['state'],'repository_changed')
        e=self.evidence()
        with self.assertRaises(TafError): self.gate('repository_discovery',details={'evidence_refs':[e['id']],'architecture_map_ref':e['id']})
        self.run=runs.context_disposition(self.store,self.run['id'],'Independent inspection will be repeated.',self.run['record_version'])
        self.gate('repository_discovery',details={'evidence_refs':[e['id']],'architecture_map_ref':e['id']})
    def test_resume_indeterminate(self):
        self.run=runs.pause(self.store,self.run['id'],'pause',self.run['record_version'])
        observed={'repository_state':{},'capture_policy':{},'capture_complete':False,'limitations':[{'code':'blocked'}]}
        with patch('taf.runs.baseline_fields',return_value=observed): self.run=runs.resume(self.store,self.run['id'],self.run['record_version'])
        self.assertEqual(self.run['context_review']['state'],'comparison_indeterminate')
    def test_concurrent_run_updates(self):
        version=self.run['record_version']; rid=self.run['id']
        def write(i):
            try: return runs.checkpoint(self.store,rid,{'reason':f'checkpoint {i}'},version)['record_version']
            except TafError as e: return e.code
        with ThreadPoolExecutor(max_workers=2) as pool: out=list(pool.map(write,range(2)))
        self.assertEqual(out.count(version+1),1); self.assertTrue(any(x in ('LOCK_HELD','UPDATE_CONFLICT') for x in out))
    def test_interrupted_run_revision(self):
        from taf import records as svc
        original=svc.write_new
        def interrupted(path,data):
            if path.name=='HEAD': raise OSError('injected')
            return original(path,data)
        with patch('taf.records.write_new',side_effect=interrupted):
            with self.assertRaises(OSError): runs.checkpoint(self.store,self.run['id'],{'reason':'test'},1)
        self.assertEqual(self.store.read(self.run['id'])['record_version'],1)
    def test_complete_requires_report_and_terminal_gates(self):
        report={'recorded_recommendation':{'value':'no_go','recommended_by':'owner','rationale':'blocked'},'open_findings':[],'unresolved_gates':[],'omissions':[],'limitations':[],'reviewed_records':[]}
        with self.assertRaises(TafError): runs.complete(self.store,self.run['id'],report,self.run['record_version'])
    def test_no_go_with_unresolved_and_historical_pins(self):
        e=self.evidence(); f=self.add('finding',evidence_refs=[e['id']]); self.run=runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])
        for key in runs.GATES:
            if key!='initiate': self.gate(key,'blocked',details={'blocker_refs':[f['id']],'next_action':'Investigate'})
        unresolved=[{'gate':k,'next_action':'Investigate','owner':'owner'} for k,v in self.run['gates'].items() if v['state']=='blocked']
        report={'recorded_recommendation':{'value':'no_go','recommended_by':'owner','rationale':'blocked'},
                'open_findings':[{'finding_ref':f['id'],'priority':'must_fix_before_beta','impact':'Journey blocked','next_action':'repair','owner':'owner','effort_hours':2,'technical_risk':'low','dependencies':[]}],
                'unresolved_gates':unresolved,'omissions':[],'limitations':[],'reviewed_records':[e['id']]}
        self.run=runs.complete(self.store,self.run['id'],report,self.run['record_version']); self.assertEqual(self.run['status'],'completed')
        f2=records.update(self.store,f['id'],dict(f,observation='changed later'),f['record_version'])
        pinned=self.run['report']['open_findings'][0]['finding_ref']; self.assertEqual(pinned['record_version'],1); self.assertEqual(f2['record_version'],2)
        self.assertNotEqual(records.validate(self.store)['domain_result'],'invalid')
        (self.store.path(f['id'])/'revisions/000001.json').unlink()
        self.assertIn('MISSING_REVISION',[d['code'] for d in records.validate(self.store)['diagnostics']])
    def test_validate_missing_run_gates_and_limit(self):
        raw=copy_run(self.run); del raw['gates']['technical_audit']
        self.assertIn('INVALID_RUN',[d['code'] for d in runs.run_diagnostics(raw,{})])
        raw=copy_run(self.run); raw['limitations']=['x'*(10*1024*1024)]
        with self.assertRaises(TafError): runs.write_run(self.store,self.run,raw)
    def test_full_baseline_journey_and_pinned_history(self):
        e=self.ready_audit()
        u=self.add('use_case'); c=self.add('capability',use_case_refs=[u['id']]); c=self.move(c,'missing')
        u=records.update(self.store,u['id'],dict(u,capability_refs=[c['id']]),u['record_version']); u=self.move(u,'active')
        asset=self.add('asset',capability_refs=[c['id']]); asset=self.move(asset,'active')
        c=records.update(self.store,c['id'],dict(c,asset_refs=[asset['id']]),c['record_version']); c=self.move(c,'implemented')
        f=self.add('finding',evidence_refs=[e['id']],affected_refs=[u['id']]); f=self.move(f,'confirmed')
        change=self.add('change',addresses_refs=[f['id']],affected_asset_refs=[asset['id']]); change=self.move(change,'planned'); change=self.move(change,'in_progress'); change=self.move(change,'completed')
        f=self.move(f,'in_progress'); f=self.move(f,'fixed_pending_verification')
        v=self.add('verification',target_refs=[f['id'],u['id']],evidence_refs=[e['id']]); f=self.move(f,'verified_fixed',verification=v['id'])
        self.run=runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])
        self.gate('product_decisions','not_applicable',details={'inspection_basis':'linked inventory checked'})
        self.gate('scope_definition',details={'record_refs':['SCP-001']})
        self.gate('gap_analysis',details={'record_refs':[c['id']]}); self.gate('design',details={'record_refs':[asset['id']]})
        self.gate('remediation',details={'record_refs':[change['id']]})
        self.gate('independent_verification',details={'record_refs':[v['id']],'verifier':'reviewer','independent_of_implementation':False})
        self.gate('validation',details={'record_refs':[v['id']]})
        with self.assertRaises(TafError):
            runs.complete(self.store,self.run['id'],{'recorded_recommendation':{'value':'go','recommended_by':'owner','rationale':'checked'},'open_findings':[],'unresolved_gates':[],'omissions':[],'limitations':[],'reviewed_records':[f['id']]},self.run['record_version'])
        self.gate('user_journeys',details={'record_refs':[v['id']]}); self.gate('triage',details={'record_refs':[f['id']]})
        report={'recorded_recommendation':{'value':'go','recommended_by':'owner','rationale':'checked'},'open_findings':[],'unresolved_gates':[],'omissions':[],'limitations':[],'reviewed_records':[f['id'],v['id'],e['id']]}
        self.run=runs.complete(self.store,self.run['id'],report,self.run['record_version']); self.assertEqual(self.run['status'],'completed')
        self.assertEqual(self.run['report']['recorded_recommendation']['value'],'go'); self.assertNotEqual(records.validate(self.store)['domain_result'],'invalid')
        with self.assertRaises(TafError): runs.checkpoint(self.store,self.run['id'],{'reason':'after'},self.run['record_version'])

    def test_failing_verification_cannot_pass_validation_gate(self):
        e=self.evidence(); f=self.add('finding'); v=self.add('verification',target_refs=[f['id']],evidence_refs=[e['id']],result='fail')
        with self.assertRaises(TafError): self.gate('validation',details={'record_refs':[v['id']]})

    def test_linked_finding_changed_requires_relink(self):
        e=self.ready_audit(); f=self.add('finding',classification='product_decision',evidence_refs=[e['id']]); self.run=runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])
        records.update(self.store,f['id'],dict(f,observation='new'),f['record_version'])
        with self.assertRaises(TafError) as problem: self.gate('product_decisions','not_applicable',details={'inspection_basis':'inventory'})
        self.assertEqual(problem.exception.code,'FINDING_INVENTORY_STALE')

    def test_changing_passed_prerequisite_requires_reopening_dependents(self):
        e=self.ready_audit()
        with self.assertRaises(TafError) as problem: self.gate('repository_discovery','in_progress')
        self.assertEqual(problem.exception.code,'DEPENDENT_GATE_PASSED')
        self.gate('technical_audit','in_progress'); self.gate('repository_discovery','in_progress')

    def test_start_interrupted_before_head_reserves_id(self):
        from taf import core
        original=core.write_new
        def interrupted(path,data):
            if path.name=='HEAD' and path.parent.name=='RUN-002': raise OSError('injected')
            return original(path,data)
        with patch('taf.core.write_new',side_effect=interrupted):
            with self.assertRaises(OSError): runs.start(self.store,'full_baseline','SCP-001','BASE-001','Second','local')
        result=runs.start(self.store,'full_baseline','SCP-001','BASE-001','Third','local')
        self.assertEqual(result['id'],'RUN-003'); self.assertFalse((self.store.path('RUN-002')/'HEAD').exists())

    def test_active_scope_required_and_scope_change_detected(self):
        draft=records.add(self.store,{'type':'scope','title':'Draft'})
        with self.assertRaises(TafError) as e: runs.start(self.store,'scoped_assessment',draft['id'],'BASE-001','Audit','local')
        self.assertEqual(e.exception.code,'SCOPE_NOT_ACTIVE')
        self.ready_audit(); scope=self.store.read('SCP-001'); records.update(self.store,scope['id'],dict(scope,objective='changed'),scope['record_version'])
        with self.assertRaises(TafError) as e: self.gate('scope_definition',details={'record_refs':['SCP-001']})
        self.assertEqual(e.exception.code,'SCOPE_CHANGED')

    def test_coverage_and_finding_inventory_cannot_change_after_gate_pass(self):
        e=self.ready_audit()
        with self.assertRaises(TafError): runs.set_area(self.store,self.run['id'],'auth',{'disposition':'blocked','reason':'changed','next_action':'inspect'},self.run['record_version'])
        self.gate('product_decisions','not_applicable',details={'inspection_basis':'checked'})
        f=self.add('finding')
        with self.assertRaises(TafError): runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])

    def test_phase_view_shows_independent_work(self):
        e=self.ready_audit(); f=self.add('finding',classification='product_decision')
        self.gate('product_decisions','blocked',details={'blocker_refs':[f['id']],'next_action':'choose'})
        self.assertEqual(runs.phase_view(self.run)['define_scope'],'in_progress')
        with self.assertRaises(TafError): runs.set_run_state(self.store,self.run['id'],'blocked','waiting',self.run['record_version'])

    def test_changed_context_allows_attested_independent_gate(self):
        e=self.ready_audit(); self.run=runs.add_custom_gate(self.store,self.run['id'],'custom_local',['technical_audit'],self.run['record_version'])
        self.run=runs.pause(self.store,self.run['id'],'pause',self.run['record_version']); (self.root/'change').write_text('x')
        self.run=runs.resume(self.store,self.run['id'],self.run['record_version'])
        with self.assertRaises(TafError): runs.set_custom_gate(self.store,self.run['id'],'custom_local','pass','done',self.run['record_version'],{'evidence_refs':[e['id']]})
        self.run=runs.set_custom_gate(self.store,self.run['id'],'custom_local','pass','done',self.run['record_version'],{'evidence_refs':[e['id']],'context_independent':True,'independence_rationale':'Separate fixture'})
        self.assertTrue(self.run['gates']['custom_local']['context_independent'])

    def test_two_processes_update_same_run(self):
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        with tempfile.TemporaryDirectory() as d:
            payload=Path(d)/'checkpoint.json'; payload.write_text(json.dumps({'reason':'concurrent'}))
            cmd=[sys.executable,'-m','taf.cli','run','checkpoint',self.run['id'],'--file',str(payload),'--expected-version','1','--project',str(self.root),'--json']
            a=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env); b=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
            results=[]
            for process in (a,b):
                out,err=process.communicate(timeout=20); self.assertTrue(out,err); results.append(process.returncode)
            self.assertEqual(results.count(0),1); self.assertTrue(any(x in (2,3) for x in results))
            self.assertEqual(self.store.read(self.run['id'])['record_version'],2)

    def test_validation_detects_tampered_gate(self):
        e=self.ready_audit(); path=self.store.path(self.run['id'])/'revisions'/f"{self.run['record_version']:06d}.json"
        value=json.loads(path.read_text()); value['gates']['repository_discovery'].pop('architecture_map_ref'); path.write_text(json.dumps(value))
        result=records.validate(self.store)
        self.assertIn('INVALID_GATE',[d['code'] for d in result['diagnostics']])

    def test_report_gate_is_atomic_with_completion(self):
        with self.assertRaises(TafError): self.gate('release_report',details={'record_refs':['SCP-001']})
        self.assertEqual(self.store.read(self.run['id'])['gates']['release_report']['state'],'not_run')

    def test_cli_completion_with_no_go_is_successful_tracking(self):
        e=self.evidence(); f=self.add('finding',evidence_refs=[e['id']]); self.run=runs.link(self.store,self.run['id'],[f['id']],self.run['record_version'])
        for key in runs.GATES:
            if key!='initiate': self.gate(key,'blocked',details={'blocker_refs':[f['id']],'next_action':'Investigate'})
        unresolved=[{'gate':k,'next_action':'Investigate','owner':'owner'} for k,v in self.run['gates'].items() if v['state']=='blocked']
        report={'recorded_recommendation':{'value':'no_go','recommended_by':'owner','rationale':'blocked'}, 'open_findings':[{'finding_ref':f['id'],'priority':'post_beta','impact':'Issue','next_action':'Investigate','owner':'owner'}], 'unresolved_gates':unresolved,'omissions':[],'limitations':[],'reviewed_records':[e['id']]}
        with tempfile.TemporaryDirectory() as d:
            payload=Path(d)/'report.json'; payload.write_text(json.dumps(report))
            env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
            p=subprocess.run([sys.executable,'-m','taf.cli','run','complete',self.run['id'],'--file',str(payload),'--expected-version',str(self.run['record_version']),'--project',str(self.root),'--json'],capture_output=True,text=True,env=env)
            self.assertEqual(p.returncode,0,p.stdout+p.stderr); out=json.loads(p.stdout)
            self.assertEqual(out['domain_result'],'run_completed'); self.assertEqual(out['recorded_recommendation'],'no_go')

    def test_na_dependent_must_be_reopened_before_prerequisite(self):
        self.ready_audit(); self.gate('product_decisions','not_applicable',details={'inspection_basis':'none'})
        with self.assertRaises(TafError) as e: self.gate('technical_audit','in_progress')
        self.assertEqual(e.exception.code,'DEPENDENT_GATE_PASSED')
        self.gate('product_decisions','in_progress'); self.gate('technical_audit','in_progress')

    def test_scope_gate_requires_the_pinned_scope(self):
        self.ready_audit(); other=records.add(self.store,{'type':'scope','title':'other'})
        with self.assertRaises(TafError) as e: self.gate('scope_definition',details={'record_refs':[other['id']]})
        self.assertEqual(e.exception.code,'SCOPE_CHANGED')

    def test_increment2_store_fixture_remains_compatible(self):
        import shutil
        shutil.rmtree(self.root/'.taf'); shutil.copytree(Path(__file__).parent/'fixtures/increment2-store',self.root/'.taf')
        store=Store(self.root); store.check(); old=store.read('UC-001'); self.assertEqual(old['title'],'Legacy use case')
        result=records.validate(store); self.assertIn('REF_NOT_FOUND',[d['code'] for d in result['diagnostics']])
        self.assertEqual(store.read('UC-001'),old)

    def test_scoped_run_may_mark_out_of_scope_audit_stages_not_applicable(self):
        run=runs.start(self.store,'scoped_assessment','SCP-001','BASE-001','Documentation review','local')
        run=runs.set_gate(self.store,run['id'],'repository_discovery','not_applicable','Outside selected scope',run['record_version'])
        run=runs.set_gate(self.store,run['id'],'technical_audit','not_applicable','Outside selected scope',run['record_version'])
        self.assertEqual(run['gates']['technical_audit']['state'],'not_applicable')
        with self.assertRaises(TafError): self.gate('repository_discovery','not_applicable')

    def test_invalid_gate_details_are_rejected(self):
        for details in ([], [1], 'bad'):
            with self.subTest(details=details):
                with self.assertRaises(TafError): runs.set_gate(self.store,self.run['id'],'repository_discovery','in_progress','reason',self.run['record_version'],details)
        with self.assertRaises(TafError): runs.start(self.store,'full_baseline','SCP-001','BASE-001','Audit','local',details=[])

    def test_cli_start_and_status(self):
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        def cli(*args):
            p=subprocess.run([sys.executable,'-m','taf.cli',*args,'--project',str(self.root),'--json'],capture_output=True,text=True,env=env); return p.returncode,json.loads(p.stdout)
        code,out=cli('run','start','--profile','scoped_assessment','--scope','SCP-001','--baseline','BASE-001','--objective','review','--environment','local')
        self.assertEqual(code,0,out); rid=out['record_refs'][0]
        code,out=cli('run','status',rid); self.assertEqual(code,0,out); self.assertEqual(out['run']['id'],rid)


def copy_run(r):
    import copy
    return copy.deepcopy(r)

if __name__=='__main__': unittest.main()
