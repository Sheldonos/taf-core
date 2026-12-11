"""Full operator-recorded audit journey through the CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from taf.core import Store, initialize, repo
from taf import records
from test_model import make

class RunCliJourney(unittest.TestCase):
    def test_full_journey(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as payloads:
            root=Path(d); subprocess.run(['git','init','-q',d],check=True); initialize(*repo(root)); store=Store(root)
            scope=store.read('SCP-001'); scope=records.update(store,scope['id'],dict(scope,objective='Discover release',purpose_kind='discovery',target_environments=['local']),1); records.transition(store,scope['id'],'active','Scope defined',scope['record_version'])
            def add(kind,**kw): return records.add(store,make(kind,**kw))
            def edit(r,**kw): return records.update(store,r['id'],dict(r,**kw),r['record_version'])
            def move(r,state,**kw): return records.transition(store,r['id'],state,'fixture',r['record_version'],**kw)
            e=add('evidence'); u=add('use_case'); c=add('capability',use_case_refs=[u['id']]); c=move(c,'missing')
            u=edit(u,capability_refs=[c['id']]); u=move(u,'active')
            a=add('asset',capability_refs=[c['id']]); a=move(a,'active'); c=edit(c,asset_refs=[a['id']]); c=move(c,'implemented')
            f=add('finding',evidence_refs=[e['id']],affected_refs=[u['id']]); f=move(f,'confirmed')
            ch=add('change',addresses_refs=[f['id']],affected_asset_refs=[a['id']]); ch=move(ch,'planned'); ch=move(ch,'in_progress'); ch=move(ch,'completed')
            f=move(f,'in_progress'); f=move(f,'fixed_pending_verification')
            v=add('verification',target_refs=[f['id'],u['id']],evidence_refs=[e['id']]); f=move(f,'verified_fixed',verification=v['id'])
            env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
            count=0
            def cli(*args,body=None):
                nonlocal count
                extra=[]
                if body is not None:
                    count+=1; path=Path(payloads)/f'{count}.json'; path.write_text(json.dumps(body)); extra=['--file',str(path)]
                p=subprocess.run([sys.executable,'-m','taf.cli',*args,*extra,'--project',str(root),'--json'],env=env,capture_output=True,text=True,timeout=30)
                result=json.loads(p.stdout); self.assertEqual(p.returncode,0,p.stdout+p.stderr); return result
            out=cli('run','start','--profile','full_baseline','--scope','SCP-001','--baseline','BASE-001','--objective','Assess','--environment','local')
            rid=out['record_refs'][0]; version=out['record_version']
            def gate(key,details,state='pass'):
                nonlocal version
                out=cli('run','gate','set',rid,'--gate',key,'--state',state,'--reason','recorded','--expected-version',str(version),body=details); version=out['record_version']
            out=cli('run','link',rid,'--record',f['id'],'--expected-version',str(version)); version=out['record_version']
            gate('repository_discovery',{'evidence_refs':[e['id']],'architecture_map_ref':e['id']})
            inv={'checklist':{'name':'audit-checklist.md','version_or_digest':'v1','availability':'available'},'declared_areas':['auth']}
            out=cli('run','audit-inventory',rid,'--expected-version',str(version),body=inv); version=out['record_version']
            out=cli('run','audit-area',rid,'--area','auth','--expected-version',str(version),body={'disposition':'no_issue_found','inspection_basis':'source reviewed'}); version=out['record_version']
            gate('technical_audit',{'evidence_refs':[e['id']]}); gate('product_decisions',{'inspection_basis':'linked inventory reviewed'},'not_applicable')
            gate('scope_definition',{'record_refs':['SCP-001']}); gate('gap_analysis',{'record_refs':[c['id']]}); gate('design',{'record_refs':[a['id']]}); gate('remediation',{'record_refs':[ch['id']]})
            gate('independent_verification',{'record_refs':[v['id']],'verifier':'reviewer','independent_of_implementation':False}); gate('validation',{'record_refs':[v['id']]}); gate('user_journeys',{'record_refs':[v['id']]}); gate('triage',{'record_refs':[f['id']]})
            report={'recorded_recommendation':{'value':'go','recommended_by':'reviewer','rationale':'recorded'},'open_findings':[],'unresolved_gates':[],'omissions':[],'limitations':[],'reviewed_records':[f['id'],v['id'],e['id']]}
            out=cli('run','complete',rid,'--expected-version',str(version),body=report)
            self.assertEqual(out['domain_result'],'run_completed'); self.assertEqual(out['recorded_recommendation'],'go')
            out=cli('run','status',rid); self.assertEqual(out['run']['status'],'completed'); self.assertIn('does not assess evidence freshness',out['limitations'][0])

if __name__=='__main__': unittest.main()
