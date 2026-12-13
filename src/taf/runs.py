"""Finite operator-reported audit runs; this module does not perform audits.

Runs are one-record atomic updates. Reports pin exact historical revisions.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path
from .core import TafError, baseline_fields, load, lock, now, repo
from .model import PREFIX, diag, nonempty, validate_record
from .records import snapshot, write_locked

STAGES = ('repository_discovery','technical_audit','product_decisions','remediation','independent_verification','validation','user_journeys','triage','release_report')
PHASES = {
 'initiate': ('initiate',),
 'audit_discover': ('repository_discovery','technical_audit'),
 'define_scope': ('product_decisions','scope_definition'),
 'analyze_gaps': ('gap_analysis',),
 'design': ('design',),
 'implement': ('remediation',),
 'verify': ('independent_verification',),
 'validate_journeys': ('validation','user_journeys'),
 'assess': ('triage','release_report'),
}
GATES = tuple(g for group in PHASES.values() for g in group)
# Passing requires a passed or applicable N/A prerequisite. Triage is different:
# it follows dispositions, and may address failed or blocked earlier stages.
DEPS = {
 'repository_discovery': ('initiate',), 'technical_audit': ('repository_discovery',),
 'product_decisions': ('technical_audit',), 'scope_definition': ('technical_audit',),
 'gap_analysis': ('scope_definition',), 'design': ('gap_analysis',),
 'remediation': ('design','product_decisions'), 'independent_verification': ('remediation',),
 'validation': ('independent_verification',), 'user_journeys': ('validation',),
 'triage': (), 'release_report': ('triage',),
}
PASS_TYPES = {
 'repository_discovery': {'asset','evidence'}, 'scope_definition': {'scope','use_case'},
 'gap_analysis': {'capability','finding'}, 'design': {'asset','decision'},
 'remediation': {'change'}, 'independent_verification': {'verification'},
 'validation': {'verification'}, 'user_journeys': {'verification'},
}
STATES = {'not_run','in_progress','pass','fail','blocked','not_applicable','omitted'}
PROFILES = {'full_baseline','scoped_assessment','change_reassessment'}
TERMINAL = {'pass','fail','blocked','not_applicable','omitted'}
MAX_BYTES = 10*1024*1024
NO_FRESHNESS = 'This run tracks operator-reported work. It does not assess evidence freshness or compute readiness. Use taf assess for a scoped decision.'


def pin(store, ref, expected_types=None):
    """Resolve a typed record ID or a pinned {record_id, record_version}."""
    if isinstance(ref,str):
        rec=store.read(ref)
    elif isinstance(ref,dict) and set(ref)=={'record_id','record_version'} and isinstance(ref['record_id'],str) and type(ref['record_version']) is int and ref['record_version']>0:
        rec=read_revision(store,ref['record_id'],ref['record_version'])
    else: raise TafError('INVALID_REFERENCE','Reference must be an ID or an exact revision.',3)
    if expected_types and rec.get('type') not in expected_types: raise TafError('REFERENCE_TYPE','Reference has an invalid record type.',3)
    return {'record_id':rec['id'],'record_version':rec['record_version']}


def read_revision(store,rid,version):
    if not isinstance(rid,str) or type(version) is not int or version<1: raise TafError('INVALID_REFERENCE','Invalid revision reference.',3)
    rec=load(store.path(rid)/'revisions'/f'{version:06d}.json')
    if not isinstance(rec,dict) or rec.get('id')!=rid or rec.get('record_version')!=version or rec.get('type')!=store.read(rid).get('type'):
        raise TafError('STORE_INVALID',f'Invalid historical revision for {rid}.',3)
    return rec


def pin_many(store,refs,types=None):
    if not isinstance(refs,list): raise TafError('INVALID_INPUT','References must be an array.',3)
    return [pin(store,r,types) for r in refs]


def get_run(store,rid,expected=None,open_only=True):
    r=store.read(rid)
    if r.get('type')!='run': raise TafError('REFERENCE_TYPE','Expected a run.',3)
    if expected is not None and r['record_version']!=expected: raise TafError('UPDATE_CONFLICT','Run version changed.',3)
    if open_only and r['status'] not in ('running','paused','blocked'): raise TafError('INVALID_TRANSITION','Run is terminal.',3)
    return r


def write_run(store,old,new):
    if len(json.dumps(new,ensure_ascii=True).encode())>MAX_BYTES: raise TafError('RUN_TOO_LARGE','Run exceeds the 10 MB limit.',3)
    return write_locked(store,old,new)


def start(store, profile, scope, baseline, objective, environment, title=None, details=None, continues=None, impact_id=None, plan_digest=None):
    if profile not in PROFILES or not nonempty(objective) or not nonempty(environment): raise TafError('INVALID_INPUT','A valid profile, objective, and environment are required.',3)
    if impact_id and profile!='change_reassessment':
        raise TafError('INVALID_INPUT','An impact requires a change reassessment.',3)
    if plan_digest and not impact_id:
        raise TafError('INVALID_INPUT','Select an impact before supplying a plan digest.',3)
    if impact_id and details is None:
        details={'description':'Reassess '+impact_id,'selection_rationale':'All actions in the pinned plan','excluded_areas':[]}
    if details is None: details={}
    if not isinstance(details,dict): raise TafError('INVALID_INPUT','Run details must be an object.',3)
    allowed={'description','change_refs','selection_rationale','excluded_areas','reused_evidence_refs','reuse_rationale'}
    if set(details)-allowed: raise TafError('INVALID_INPUT','Unknown change-reassessment fields.',3)
    if profile!='change_reassessment' and details: raise TafError('INVALID_INPUT','Change details require the change_reassessment profile.',3)
    if profile=='change_reassessment' and (not nonempty(details.get('description')) or not nonempty(details.get('selection_rationale')) or not isinstance(details.get('excluded_areas'),list)):
        raise TafError('INVALID_INPUT','Change reassessment requires a trigger, selection rationale, and excluded areas.',3)
    if profile=='change_reassessment' and (any(not nonempty(x) for x in details['excluded_areas']) or (details.get('reused_evidence_refs') and not nonempty(details.get('reuse_rationale')))):
        raise TafError('INVALID_INPUT','Excluded areas must be strings and reused evidence needs a rationale.',3)
    with lock(store.base/'locks/store.lock'):
        scope_ref=pin(store,scope,{'scope'}); baseline_ref=pin(store,baseline,{'baseline'})
        scope_record=read_revision(store,scope_ref['record_id'],scope_ref['record_version'])
        if scope_record.get('status')!='active' or any(d['severity']=='error' for d in validate_record(scope_record,snapshot(store))):
            raise TafError('SCOPE_NOT_ACTIVE','Activate a valid scope before starting a run.',3)
        if details.get('change_refs') is not None: details['change_refs']=pin_many(store,details['change_refs'],{'change'})
        if details.get('reused_evidence_refs') is not None: details['reused_evidence_refs']=pin_many(store,details['reused_evidence_refs'],{'evidence'})
        stamp=now(); gates={key:{'state':'not_run','events':[]} for key in GATES}
        gates['initiate']={'state':'pass','reason':'Run context recorded.','record_refs':[scope_ref,baseline_ref], 'evidence_refs':[], 'events':[{'state':'pass','at':stamp,'reason':'Run context recorded.'}]}
        continuation=pin(store,continues,{'run'}) if continues else None
        fields={'title':title or objective,'status':'running','profile':profile,'objective':objective,
                'scope_snapshot':scope_ref,'baseline_snapshot':baseline_ref,'environment':environment,
                'gates':gates,'audit_inventory':None,'audit_coverage':{},'checkpoints':[],
                'report':None,'limitations':[],'change_trigger':details if profile=='change_reassessment' else None,
                'continues_run_ref':continuation,'context_review':None,'linked_records':[]}
        if impact_id:
            from .reassessment import start_locked
            fields['reassessment_basis']=start_locked(store,impact_id,scope_ref,baseline_ref,environment,details,plan_digest)
        return store.create('run','RUN',fields)


def ref_types(store,refs,types=None):
    return [read_revision(store,p['record_id'],p['record_version']).get('type') for p in pin_many(store,refs,types)]


def dependency_ok(run,key):
    gates=run['gates']
    if key=='triage':
        return all(gates[s]['state'] in TERMINAL for s in STAGES[:7])
    return all(gates[d]['state'] in ('pass','not_applicable') for d in DEPS.get(key,()))


def prevent_stale_dependents(run,key,state):
    """Passed gates must be reopened before changing their prerequisites."""
    if run['gates'][key]['state'] not in ('pass','not_applicable') or state in ('pass','not_applicable'):
        return
    affected={key}; changed=True
    while changed:
        changed=False
        for name,item in run['gates'].items():
            deps=item.get('dependencies',[]) if name.startswith('custom_') else list(DEPS.get(name,()))
            if name=='triage': deps=list(STAGES[:7])
            if name not in affected and any(x in affected for x in deps): affected.add(name); changed=True
    stale=[name for name in affected-{key} if run['gates'][name]['state'] in ('pass','not_applicable')]
    if stale: raise TafError('DEPENDENT_GATE_PASSED','Reopen passed dependent gates first: '+', '.join(sorted(stale)),3)


def refs_of_type(store,refs,kind):
    return any(read_revision(store,p['record_id'],p['record_version']).get('type')==kind for p in refs)


def product_findings(store,run):
    result=[]
    for ref in run.get('linked_records',[]):
        r=read_revision(store,ref['record_id'],ref['record_version'])
        if r['type']!='finding': continue
        if store.read(r['id'])['record_version']!=r['record_version']:
            raise TafError('FINDING_INVENTORY_STALE','Relink changed findings before evaluating product decisions.',3)
        if r.get('classification')=='product_decision' and r.get('status') not in ('false_positive','verified_fixed'): result.append(r)
    return result


def set_gate(store,rid,key,state,reason,expected,details=None):
    if key not in GATES: raise TafError('UNKNOWN_GATE','Unknown gate key.',3)
    if state not in STATES or state=='not_run' or not nonempty(reason): raise TafError('INVALID_GATE','Valid state and reason are required.',3)
    if key=='release_report' and state=='pass': raise TafError('INVALID_GATE','The final report gate is passed atomically when the run is completed.',3)
    if details is None: details={}
    allowed={'record_refs','evidence_refs','blocker_refs','next_action','instruction_reference','operator_attestation','prior_evidence_refs','limitation','inspection_basis','preexisting','prior_failure_evidence_refs','verifier','independent_of_implementation','independence_required','architecture_map_ref'}
    if not isinstance(details,dict) or set(details)-allowed: raise TafError('INVALID_GATE','Unknown or invalid gate details.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status']!='running': raise TafError('INVALID_TRANSITION','Run must be running.',3)
        run=copy.deepcopy(old)
        prevent_stale_dependents(run,key,state)
        refs=pin_many(store,details.get('record_refs',[]))
        evidence=pin_many(store,details.get('evidence_refs',[]),{'evidence'})
        blockers=pin_many(store,details.get('blocker_refs',[]),{'finding','decision'})
        prior=pin_many(store,details.get('prior_evidence_refs',[]),{'evidence'})
        prior_failure=pin_many(store,details.get('prior_failure_evidence_refs',[]),{'evidence'})
        architecture=pin(store,details['architecture_map_ref'],{'asset','evidence'}) if details.get('architecture_map_ref') else None
        if state=='not_applicable' and not dependency_ok(run,key): raise TafError('GATE_DEPENDENCY','Required prerequisite is not satisfied.',3)
        if state=='pass':
            if not dependency_ok(run,key): raise TafError('GATE_DEPENDENCY','Required prerequisite is not satisfied.',3)
            if not refs and not evidence and key!='product_decisions': raise TafError('GATE_EVIDENCE_REQUIRED','A passing gate requires record or evidence references.',3)
            if key in PASS_TYPES and not any(refs_of_type(store,refs,kind) for kind in PASS_TYPES[key]) and not (key=='repository_discovery' and evidence):
                raise TafError('GATE_EVIDENCE_REQUIRED','Gate requires a reference of the applicable type.',3)
            if key=='repository_discovery' and not architecture: raise TafError('GATE_EVIDENCE_REQUIRED','Record the architecture map reference.',3)
            if key=='remediation':
                changes=[read_revision(store,p['record_id'],p['record_version']) for p in refs if refs_of_type(store,[p],'change')]
                if not changes or any(c.get('status')!='completed' for c in changes): raise TafError('GATE_EVIDENCE_REQUIRED','Remediation requires completed change records.',3)
            if key in ('independent_verification','validation','user_journeys'):
                checks=[read_revision(store,p['record_id'],p['record_version']) for p in refs if refs_of_type(store,[p],'verification')]
                if not checks or any(c.get('result') not in ('pass','not_applicable') for c in checks) or not any(c.get('result')=='pass' for c in checks):
                    raise TafError('GATE_EVIDENCE_REQUIRED','A passing gate requires passing applicable verification records.',3)
                if key=='independent_verification':
                    for ref in run.get('linked_records',[]):
                        finding=read_revision(store,ref['record_id'],ref['record_version'])
                        if finding['type']!='finding' or finding.get('status')=='false_positive' or finding.get('classification') in ('product_decision','external_dependency'): continue
                        if finding.get('status')!='verified_fixed' or not any(finding['id'] in c.get('target_refs',[]) for c in checks):
                            raise TafError('GATE_EVIDENCE_REQUIRED','Linked findings require recorded verification or an explicit non-pass disposition.',3)
            if key=='scope_definition' and any(p['record_id']==run['scope_snapshot']['record_id'] and p!=run['scope_snapshot'] for p in refs):
                raise TafError('SCOPE_CHANGED','Scope is pinned; start a new run for changed scope.',3)
            if key=='scope_definition' and run['scope_snapshot'] not in refs:
                raise TafError('SCOPE_CHANGED','Scope definition must reference the pinned scope revision.',3)
            if key=='user_journeys':
                verified=[read_revision(store,p['record_id'],p['record_version']) for p in refs if refs_of_type(store,[p],'verification')]
                if not any(any(str(t).startswith('UC-') for t in v.get('target_refs',[])) for v in verified): raise TafError('GATE_EVIDENCE_REQUIRED','Journey verification must target a use case.',3)
            if (run.get('context_review') or {}).get('state') in ('repository_changed','comparison_indeterminate') and not run['context_review'].get('operator_disposition'):
                raise TafError('CONTEXT_REVIEW_REQUIRED','Record an operator disposition for changed context before passing a gate.',3)
        if state=='fail' and not (refs_of_type(store,refs,'finding') or refs_of_type(store,refs,'verification')):
            raise TafError('GATE_EVIDENCE_REQUIRED','A failed gate requires a finding or verification.',3)
        if state=='blocked' and not (blockers and nonempty(details.get('next_action'))): raise TafError('BLOCKER_REQUIRED','A blocked gate requires a blocker and next action.',3)
        if state in ('pass','not_applicable') and key=='product_decisions' and not nonempty(details.get('inspection_basis')):
            raise TafError('FINDING_INVENTORY_REQUIRED','Record the basis for the run finding inventory.',3)
        if state=='not_applicable' and key=='product_decisions':
            findings=product_findings(store,run)
            if findings: raise TafError('DECISION_PENDING','Decision-required findings exist.',3)
        if state=='not_applicable' and (key in ('initiate','release_report') or (run['profile']=='full_baseline' and key in ('repository_discovery','technical_audit'))):
            raise TafError('INVALID_GATE','This required stage cannot be marked not applicable.',3)
        if state=='omitted' and not (nonempty(details.get('instruction_reference')) and nonempty(details.get('operator_attestation')) and prior and nonempty(details.get('limitation'))):
            raise TafError('OMISSION_INCOMPLETE','Omission requires attestation, instruction reference, prior evidence, and limitation.',3)
        if details.get('preexisting') and (not evidence or not prior_failure): raise TafError('PREEXISTING_EVIDENCE_REQUIRED','Pre-existing failure requires current and prior evidence.',3)
        if state=='pass' and key=='technical_audit':
            inv=run.get('audit_inventory')
            if not isinstance(inv,dict) or inv.get('checklist',{}).get('availability')!='available' or not inv.get('declared_areas'):
                raise TafError('AUDIT_INVENTORY_REQUIRED','An available checklist and declared areas are required.',3)
            if any(run['audit_coverage'].get(a,{}).get('disposition') not in ('finding','no_issue_found','not_applicable') for a in inv['declared_areas']):
                raise TafError('AUDIT_COVERAGE_INCOMPLETE','Every declared area requires a completed disposition.',3)
        if state=='pass' and key=='product_decisions':
            findings=product_findings(store,run)
            decisions=[read_revision(store,p['record_id'],p['record_version']) for p in refs if read_revision(store,p['record_id'],p['record_version']).get('type')=='decision']
            if any(not any(x.get('status')=='decided' and f['id'] in x.get('affected_refs',[]) for x in decisions) for f in findings):
                raise TafError('DECISION_PENDING','Decision-required findings need a linked decided decision.',3)
        if state=='pass' and key=='independent_verification':
            independent=details.get('independent_of_implementation')
            if not nonempty(details.get('verifier')) or not (type(independent) is bool or independent=='unknown'):
                raise TafError('VERIFIER_REQUIRED','Verifier and independence statement are required.',3)
            if details.get('independence_required') and details.get('independent_of_implementation') is not True:
                raise TafError('INDEPENDENCE_REQUIRED','This gate requires a separate reviewer.',3)
        event={'state':state,'reason':reason,'record_refs':refs,'evidence_refs':evidence,'blocker_refs':blockers,'updated_at':now()}
        for k in allowed-{'record_refs','evidence_refs','blocker_refs','prior_evidence_refs','prior_failure_evidence_refs','architecture_map_ref'}:
            if k in details: event[k]=details[k]
        if architecture: event['architecture_map_ref']=architecture
        if prior: event['prior_evidence_refs']=prior
        if prior_failure: event['prior_failure_evidence_refs']=prior_failure
        previous=run['gates'][key]; history=list(previous.get('events',[])); history.append(copy.deepcopy(event)); event['events']=history
        run['gates'][key]=event
        return write_run(store,old,run)


def set_inventory(store,rid,data,expected):
    if not isinstance(data,dict) or set(data)-{'checklist','declared_areas'}: raise TafError('INVALID_AUDIT','Invalid inventory.',3)
    c=data.get('checklist'); areas=data.get('declared_areas')
    if not isinstance(c,dict) or set(c)-{'name','version_or_digest','availability'} or not nonempty(c.get('name')) or not nonempty(c.get('version_or_digest')) or c.get('availability') not in ('available','unavailable'):
        raise TafError('INVALID_AUDIT','Checklist identity, version and availability are required.',3)
    if not isinstance(areas,list) or (c['availability']=='available' and not areas) or any(not nonempty(x) for x in areas) or len(set(areas))!=len(areas): raise TafError('INVALID_AUDIT','Declare unique audit areas.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status']!='running': raise TafError('INVALID_TRANSITION','Run must be running.',3)
        run=copy.deepcopy(old)
        if run['audit_coverage'] and run.get('audit_inventory')!=data: raise TafError('INVALID_AUDIT','Inventory is fixed after coverage is recorded.',3)
        run['audit_inventory']=data
        return write_run(store,old,run)


def set_area(store,rid,area,data,expected):
    if not isinstance(data,dict) or set(data)-{'disposition','finding_refs','evidence_refs','inspection_basis','reason','next_action'}: raise TafError('INVALID_AUDIT','Invalid coverage entry.',3)
    disposition=data.get('disposition')
    if disposition not in ('finding','no_issue_found','not_applicable','blocked','not_run'): raise TafError('INVALID_AUDIT','Invalid coverage disposition.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if old['status']!='running': raise TafError('INVALID_TRANSITION','Run must be running.',3)
        if run['gates']['technical_audit']['state']=='pass': raise TafError('GATE_REOPEN_REQUIRED','Reopen the technical audit before changing its coverage.',3)
        if not run.get('audit_inventory') or area not in run['audit_inventory']['declared_areas']: raise TafError('INVALID_AUDIT','Area is not in declared inventory.',3)
        finding=pin_many(store,data.get('finding_refs',[]),{'finding'}); evidence=pin_many(store,data.get('evidence_refs',[]),{'evidence'})
        if disposition=='finding' and not (finding and evidence): raise TafError('INVALID_AUDIT','Finding disposition requires finding and evidence.',3)
        if disposition=='no_issue_found' and not nonempty(data.get('inspection_basis')): raise TafError('INVALID_AUDIT','Inspection basis is required.',3)
        if disposition in ('not_applicable','blocked') and not nonempty(data.get('reason')): raise TafError('INVALID_AUDIT','Reason is required.',3)
        if disposition=='blocked' and not nonempty(data.get('next_action')): raise TafError('INVALID_AUDIT','Next action is required.',3)
        entry=dict(data,finding_refs=finding,evidence_refs=evidence,updated_at=now())
        run['audit_coverage'][area]=entry
        linked={x['record_id']:x for x in run.get('linked_records',[])}
        for ref in finding: linked[ref['record_id']]=ref
        run['linked_records']=list(linked.values())
        return write_run(store,old,run)


def add_custom_gate(store,rid,key,dependencies,expected):
    if not isinstance(key,str) or not key.startswith('custom_') or not key.replace('_','').isalnum(): raise TafError('INVALID_GATE','Custom key must start with custom_.',3)
    if not isinstance(dependencies,list) or not dependencies: raise TafError('INVALID_GATE','At least one dependency is required.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if old['status']!='running' or key in run['gates']: raise TafError('INVALID_GATE','Run must be running and key must be unique.',3)
        if any(x not in run['gates'] for x in dependencies): raise TafError('INVALID_GATE','Unknown dependency.',3)
        run['gates'][key]={'state':'not_run','events':[],'dependencies':dependencies}
        return write_run(store,old,run)


def set_custom_gate(store,rid,key,state,reason,expected,details=None):
    if details is None: details={}
    if not isinstance(details,dict): raise TafError('INVALID_GATE','Gate details must be an object.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if old['status']!='running' or key not in run['gates'] or not key.startswith('custom_'): raise TafError('INVALID_GATE','Unknown custom gate or run not running.',3)
        if state not in STATES-{'not_run'} or not nonempty(reason): raise TafError('INVALID_GATE','Valid state and reason are required.',3)
        if set(details)-{'record_refs','evidence_refs','blocker_refs','next_action','instruction_reference','operator_attestation','prior_evidence_refs','limitation','context_independent','independence_rationale'}: raise TafError('INVALID_GATE','Unknown custom gate details.',3)
        refs=pin_many(store,details.get('record_refs',[])); evidence=pin_many(store,details.get('evidence_refs',[]),{'evidence'}); blockers=pin_many(store,details.get('blocker_refs',[]),{'finding','decision'}); prior=pin_many(store,details.get('prior_evidence_refs',[]),{'evidence'})
        previous=run['gates'][key]
        prevent_stale_dependents(run,key,state)
        if state=='pass' and (not all(run['gates'][x]['state'] in ('pass','not_applicable') for x in previous['dependencies']) or not (refs or evidence)): raise TafError('GATE_DEPENDENCY','Custom gate requires satisfied dependencies and references.',3)
        if state=='blocked' and not (blockers and nonempty(details.get('next_action'))): raise TafError('BLOCKER_REQUIRED','Blocker and next action are required.',3)
        if state=='fail' and not (refs_of_type(store,refs,'finding') or refs_of_type(store,refs,'verification')): raise TafError('GATE_EVIDENCE_REQUIRED','Failure requires finding or verification.',3)
        if state=='omitted' and not (prior and nonempty(details.get('instruction_reference')) and nonempty(details.get('operator_attestation')) and nonempty(details.get('limitation'))): raise TafError('OMISSION_INCOMPLETE','Omission details are required.',3)
        if state=='pass' and (run.get('context_review') or {}).get('state') in ('repository_changed','comparison_indeterminate') and not run['context_review'].get('operator_disposition'):
            if details.get('context_independent') is not True or not nonempty(details.get('independence_rationale')): raise TafError('CONTEXT_REVIEW_REQUIRED','Record an operator disposition or attest why this custom gate is independent.',3)
        event={'state':state,'reason':reason,'record_refs':refs,'evidence_refs':evidence,'blocker_refs':blockers,'dependencies':previous['dependencies'],'updated_at':now()}
        for field in ('next_action','instruction_reference','operator_attestation','limitation','context_independent','independence_rationale'):
            if field in details: event[field]=details[field]
        if prior: event['prior_evidence_refs']=prior
        history=list(previous.get('events',[])); history.append(copy.deepcopy(event)); event['events']=history; run['gates'][key]=event
        return write_run(store,old,run)


def link(store,rid,refs,expected):
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status']!='running': raise TafError('INVALID_TRANSITION','Run must be running.',3)
        run=copy.deepcopy(old); pinned=pin_many(store,refs)
        existing={x['record_id']:x for x in run.get('linked_records',[])}
        if run['gates']['product_decisions']['state'] in ('pass','not_applicable'):
            if any(read_revision(store,p['record_id'],p['record_version']).get('type')=='finding' and existing.get(p['record_id'])!=p for p in pinned):
                raise TafError('GATE_REOPEN_REQUIRED','Reopen the product-decision gate before changing the finding inventory.',3)
        for p in pinned: existing[p['record_id']]=p
        run['linked_records']=list(existing.values())
        return write_run(store,old,run)


def checkpoint(store,rid,data,expected):
    if not isinstance(data,dict) or set(data)-{'reason','next_actions','limitations'} or not nonempty(data.get('reason')) or not isinstance(data.get('next_actions',[]),list) or not isinstance(data.get('limitations',[]),list):
        raise TafError('INVALID_CHECKPOINT','Reason and action/limitation arrays are required.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if old['status'] not in ('running','blocked'): raise TafError('INVALID_TRANSITION','Run must be active.',3)
        entries=run['checkpoints']; entries.append({'id':f'CP-{len(entries)+1:03d}','created_at':now(),'baseline_ref':run['baseline_snapshot'],
            'completed_gate_keys':[k for k,v in run['gates'].items() if v['state'] in ('pass','not_applicable')],
            'pending_gate_keys':[k for k,v in run['gates'].items() if v['state'] not in ('pass','not_applicable')],
            'terminal_gate_keys':[k for k,v in run['gates'].items() if v['state'] in TERMINAL],
            'reason':data['reason'],'next_actions':data.get('next_actions',[]),'limitations':data.get('limitations',[])})
        return write_run(store,old,run)


def pause(store,rid,reason,expected):
    if not nonempty(reason): raise TafError('INVALID_TRANSITION','A pause reason is required.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status'] not in ('running','blocked'): raise TafError('INVALID_TRANSITION','Only an active run can be paused.',3)
        run=copy.deepcopy(old); run['status']='paused'; run.setdefault('limitations',[]).append('Paused: '+reason)
        return write_run(store,old,run)


def set_run_state(store,rid,state,reason,expected):
    if state not in ('blocked','failed','cancelled') or not nonempty(reason): raise TafError('INVALID_TRANSITION','Valid state and reason are required.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if state=='blocked':
            if old['status']!='running': raise TafError('INVALID_TRANSITION','Only a running run can be blocked.',3)
            runnable=[]
            for key,item in run['gates'].items():
                if item['state']=='in_progress': runnable.append(key)
                elif item['state']=='not_run':
                    deps=item.get('dependencies',[]) if key.startswith('custom_') else DEPS.get(key,())
                    if key!='triage' and all(run['gates'][x]['state'] in ('pass','not_applicable') for x in deps): runnable.append(key)
            if runnable: raise TafError('INDEPENDENT_WORK_AVAILABLE','Runnable gates remain: '+', '.join(runnable),3)
        run['status']=state; run['limitations'].append(f'{state}: {reason}')
        return write_run(store,old,run)


def resume(store,rid,expected,disposition=None):
    # Capture outside the store lock, then reject stale expected versions.
    from .comparison import observe, compare
    original=get_run(store,rid,expected)
    previous=read_revision(store,original['baseline_snapshot']['record_id'],original['baseline_snapshot']['record_version'])
    if previous.get('impact_manifest') or previous['capture_policy']['declared_relevant_paths']:
        observed=observe(store.root,previous)
    else:
        observed=baseline_fields(store.root)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status'] not in ('paused','blocked'): raise TafError('INVALID_TRANSITION','Only a paused or blocked run can resume.',3)
        baseline=read_revision(store,old['baseline_snapshot']['record_id'],old['baseline_snapshot']['record_version'])
        if not baseline.get('capture_complete') or not observed.get('capture_complete'):
            comparison='comparison_indeterminate'
        elif baseline.get('repository_state')==observed.get('repository_state') and baseline.get('capture_policy')==observed.get('capture_policy'):
            comparison='repository_match'
        else: comparison='repository_changed'
        run=copy.deepcopy(old); run['status']='running'; run['context_review']={'state':comparison,'observed_at':now(),'operator_disposition':disposition,
            'limitation':'Repository fingerprint only; external services and runtime environments were not assessed.'}
        if previous.get('impact_manifest') or run.get('reassessment_basis'):
            review=compare(store.root,baseline,observed)
            run['context_review']['impact_preview']=review
            if review['comparison_state'] in ('indeterminate','incompatible'):
                run['context_review']['state']='comparison_indeterminate'
            elif review['comparison_state']=='changed':
                run['context_review']['state']='repository_changed'
        return write_run(store,old,run)


def context_disposition(store,rid,reason,expected):
    if not nonempty(reason): raise TafError('INVALID_INPUT','Operator disposition is required.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected); run=copy.deepcopy(old)
        if not run.get('context_review'): raise TafError('INVALID_TRANSITION','No context comparison has been recorded.',3)
        run['context_review']['operator_disposition']=reason
        return write_run(store,old,run)


def phase_view(run):
    out={}
    for phase,keys in PHASES.items():
        states=[run['gates'][k]['state'] for k in keys]
        if all(x=='not_applicable' for x in states): state='not_applicable'
        elif all(x in ('pass','not_applicable') for x in states): state='pass'
        elif 'fail' in states: state='fail'
        elif 'in_progress' in states: state='in_progress'
        elif 'blocked' in states:
            runnable=any(run['gates'][k]['state']=='not_run' and dependency_ok(run,k) for k in keys)
            state='in_progress' if runnable else 'blocked'
        elif 'omitted' in states: state='omitted'
        elif any(x in ('pass','not_applicable') for x in states): state='in_progress'
        else: state='not_run'
        out[phase]=state
    return out


def status(store,rid):
    with lock(store.base/'locks/store.lock'):
        run=get_run(store,rid,open_only=False)
        return {'run':run,'phases':phase_view(run),'limitations':[NO_FRESHNESS]}


def complete(store,rid,report,expected):
    if not isinstance(report,dict): raise TafError('INVALID_REPORT','Report must be an object.',3)
    allowed={'action_results','recorded_recommendation','open_findings','unresolved_gates','omissions','limitations','reviewed_records','reused_evidence_refs'}
    if set(report)-allowed: raise TafError('INVALID_REPORT','Unknown report field.',3)
    recommendation=report.get('recorded_recommendation')
    if not isinstance(recommendation,dict) or recommendation.get('value') not in ('go','go_with_conditions','no_go') or not nonempty(recommendation.get('recommended_by')) or not nonempty(recommendation.get('rationale')):
        raise TafError('INVALID_REPORT','Recommendation, reviewer and rationale are required.',3)
    if recommendation['value']=='go_with_conditions' and (not isinstance(recommendation.get('conditions'),list) or not recommendation['conditions'] or any(not nonempty(x) for x in recommendation['conditions'])):
        raise TafError('INVALID_REPORT','Go with conditions requires explicit conditions.',3)
    for field in ('open_findings','unresolved_gates','omissions','limitations','reviewed_records'):
        if not isinstance(report.get(field),list): raise TafError('INVALID_REPORT',f'{field} must be an array.',3)
    with lock(store.base/'locks/store.lock'):
        old=get_run(store,rid,expected)
        if old['status']!='running': raise TafError('INVALID_TRANSITION','Run must be running.',3)
        run=copy.deepcopy(old)
        if run.get('reassessment_basis'):
            from .reassessment import complete_locked
            report=complete_locked(store,run,report)
        elif 'action_results' in report:
            raise TafError('INVALID_REPORT','Action results require a pinned reassessment plan.',3)
        context=run.get('context_review') or {}
        if context.get('state') in ('repository_changed','comparison_indeterminate'):
            if not nonempty(context.get('operator_disposition')): raise TafError('CONTEXT_REVIEW_REQUIRED','A changed or indeterminate context needs an operator disposition.',3)
            if not any('freshness' in str(x).lower() for x in report['limitations']): raise TafError('INVALID_REPORT','Changed context requires an evidence-freshness limitation.',3)
        missing=[k for k,v in run['gates'].items() if k!='release_report' and v['state'] not in TERMINAL]
        if missing: raise TafError('GATES_INCOMPLETE','Gates without a terminal disposition: '+', '.join(missing),3)
        if run['gates']['triage']['state'] not in TERMINAL: raise TafError('GATES_INCOMPLETE','Triage has no terminal disposition.',3)
        unresolved={k for k,v in run['gates'].items() if v['state'] in ('fail','blocked')}
        entries=report['unresolved_gates']; listed=set()
        for item in entries:
            if not isinstance(item,dict) or item.get('gate') not in unresolved or not nonempty(item.get('next_action')) or not (nonempty(item.get('owner')) or nonempty(item.get('owner_unknown_reason'))):
                raise TafError('INVALID_REPORT','Each unresolved gate needs an action and owner or unknown-owner reason.',3)
            listed.add(item['gate'])
        if unresolved-listed: raise TafError('INVALID_REPORT','All failed or blocked gates must be reported.',3)
        omitted={k for k,v in run['gates'].items() if v['state']=='omitted'}
        if any(not isinstance(x,str) for x in report['omissions']) or not omitted.issubset(set(report['omissions'])): raise TafError('INVALID_REPORT','All omitted gates must be reported.',3)
        if (unresolved or omitted) and recommendation['value']!='no_go': raise TafError('INVALID_REPORT','Unresolved or omitted gates require a recorded No-Go for this scope.',3)
        reviewed=pin_many(store,report['reviewed_records'])
        open_findings=[]; listed_findings=set()
        for item in report['open_findings']:
            if not isinstance(item,dict) or not nonempty(item.get('next_action')) or not nonempty(item.get('impact')) or not (nonempty(item.get('owner')) or nonempty(item.get('owner_unknown_reason'))) or item.get('priority') not in ('must_fix_before_beta','should_fix_during_beta','post_beta','known_external_dependency'):
                raise TafError('INVALID_REPORT','Open findings need priority, impact, next action and owner or unknown-owner reason.',3)
            if item['priority']=='must_fix_before_beta':
                valid_effort=(type(item.get('effort_hours')) in (int,float) and item['effort_hours']>=0) or nonempty(item.get('effort_unknown_reason'))
                if not valid_effort or item.get('technical_risk') not in ('low','medium','high','unknown') or not isinstance(item.get('dependencies'),list): raise TafError('INVALID_REPORT','Must-fix findings require effort, risk and dependencies.',3)
                if item.get('technical_risk')=='unknown' and not nonempty(item.get('risk_unknown_reason')): raise TafError('INVALID_REPORT','Unknown risk requires a reason.',3)
            ref=pin(store,item.get('finding_ref'),{'finding'}); listed_findings.add(ref['record_id']); open_findings.append(dict(item,finding_ref=ref))
        # Find in-scope findings referenced anywhere in the run, then require a
        # current explicit disposition. No unlinked project finding is assumed in scope.
        finding_ids=set()
        def collect(obj):
            if isinstance(obj,dict):
                if isinstance(obj.get('record_id'),str) and obj['record_id'].startswith('FND-'): finding_ids.add(obj['record_id'])
                for value in obj.values(): collect(value)
            elif isinstance(obj,list):
                for value in obj: collect(value)
        collect(run)
        pinned_report={p['record_id']:p['record_version'] for p in reviewed}
        pinned_report.update({x['finding_ref']['record_id']:x['finding_ref']['record_version'] for x in open_findings})
        for fid in finding_ids:
            current=store.read(fid)
            if pinned_report.get(fid)!=current['record_version']: raise TafError('INVALID_REPORT',f'Current disposition of {fid} must be pinned in the report.',3)
            if current.get('status') not in ('verified_fixed','false_positive') and fid not in listed_findings:
                raise TafError('INVALID_REPORT',f'Open finding {fid} is missing from the report.',3)
        # Embed every exact reference on which the run record relies, not just
        # the operator's selected reviewed-record list.
        all_refs={(p['record_id'],p['record_version']):p for p in reviewed}
        def collect_pins(obj):
            if isinstance(obj,dict):
                if set(obj)=={'record_id','record_version'}:
                    ref=pin(store,obj); all_refs[(ref['record_id'],ref['record_version'])]=ref
                else:
                    for value in obj.values(): collect_pins(value)
            elif isinstance(obj,list):
                for value in obj: collect_pins(value)
        collect_pins(run)
        collect_pins(report.get('action_results',[]))
        reviewed=list(all_refs.values())
        reused=pin_many(store,report.get('reused_evidence_refs',[]),{'evidence'})
        reused+=run.get('change_trigger',{}).get('reused_evidence_refs',[]) if isinstance(run.get('change_trigger'),dict) else []
        if reused and not any('freshness' in str(x).lower() for x in report['limitations']): raise TafError('INVALID_REPORT','Reused evidence requires a freshness limitation.',3)
        final=dict(report,reviewed_records=reviewed,open_findings=open_findings,reused_evidence_refs=reused,
                   scope_ref=run['scope_snapshot'],baseline_ref=run['baseline_snapshot'],finalized_at=now())
        if run['gates']['release_report']['state'] in ('not_run','in_progress'):
            previous=run['gates']['release_report']; event={'state':'pass','reason':'Final report recorded.','record_refs':[run['scope_snapshot'],run['baseline_snapshot']], 'evidence_refs':[], 'blocker_refs':[], 'updated_at':now()}
            history=list(previous.get('events',[])); history.append(copy.deepcopy(event)); event['events']=history; run['gates']['release_report']=event
        run['report']=final; run['status']='completed'
        return write_run(store,old,run)


def run_diagnostics(run, records):
    """Structural validation only; historical references are checked by the service."""
    ds=[]
    def err(code,field,msg): ds.append(diag(code,'error',run,field,msg))
    if not isinstance(run.get('profile'),str) or run['profile'] not in PROFILES: err('INVALID_RUN','profile','Invalid run profile.')
    for field in ('objective','environment'):
        if not nonempty(run.get(field)): err('INVALID_RUN',field,'A nonempty value is required.')
    for field,kind in (('scope_snapshot','scope'),('baseline_snapshot','baseline')):
        p=run.get(field)
        if not isinstance(p,dict) or set(p)!={'record_id','record_version'} or not isinstance(p.get('record_id'),str) or type(p.get('record_version')) is not int or p['record_version']<1:
            err('INVALID_RUN',field,'An exact revision reference is required.')
        elif p['record_id'] not in records or records[p['record_id']].get('type')!=kind:
            err('INVALID_RUN',field,'Referenced record is missing or has the wrong type.')
    gates=run.get('gates')
    if not isinstance(gates,dict) or not set(GATES).issubset(gates):
        err('INVALID_RUN','gates','All built-in gates are required.'); return ds
    for key,item in gates.items():
        if not isinstance(item,dict) or not isinstance(item.get('state'),str) or item['state'] not in STATES:
            err('INVALID_GATE','gates',f'Invalid gate {key}.'); continue
        deps=item.get('dependencies',[]) if key.startswith('custom_') else DEPS.get(key,())
        if not isinstance(deps,(list,tuple)) or any(not isinstance(x,str) or x not in gates for x in deps): err('INVALID_GATE','gates',f'Invalid dependencies for {key}.')
        state=item['state']
        if state not in ('not_run','in_progress') and not nonempty(item.get('reason')): err('INVALID_GATE','gates',f'Gate {key} requires a reason.')
        if state=='pass' and key!='product_decisions' and not (item.get('record_refs') or item.get('evidence_refs')): err('INVALID_GATE','gates',f'Passed gate {key} requires references.')
        if state=='pass' and key=='repository_discovery' and not item.get('architecture_map_ref'): err('INVALID_GATE','gates','Repository discovery requires an architecture map reference.')
        if state=='blocked' and not (item.get('blocker_refs') and nonempty(item.get('next_action'))): err('INVALID_GATE','gates',f'Blocked gate {key} requires a blocker and next action.')
        if state=='omitted' and not (nonempty(item.get('instruction_reference')) and nonempty(item.get('operator_attestation')) and item.get('prior_evidence_refs') and nonempty(item.get('limitation'))): err('INVALID_GATE','gates',f'Omitted gate {key} requires attestation and evidence.')
        if state=='not_applicable' and (key in ('initiate','release_report') or (run.get('profile')=='full_baseline' and key in ('repository_discovery','technical_audit'))): err('INVALID_GATE','gates',f'Gate {key} cannot be not applicable.')
    # Iterative topological elimination avoids recursion limits on large runs.
    pending={}
    for key,item in gates.items():
        deps=item.get('dependencies',[]) if key.startswith('custom_') and isinstance(item,dict) else DEPS.get(key,())
        pending[key]={d for d in deps if isinstance(d,str) and d in gates} if isinstance(deps,(list,tuple)) else set()
    ready=[key for key,deps in pending.items() if not deps]; removed=0
    while ready:
        key=ready.pop(); removed+=1
        for name,deps in pending.items():
            if key in deps:
                deps.remove(key)
                if not deps: ready.append(name)
    if removed!=len(pending): err('GATE_CYCLE','gates','Gate dependencies contain a cycle.')
    inventory=run.get('audit_inventory'); coverage=run.get('audit_coverage')
    if not isinstance(coverage,dict):
        err('INVALID_AUDIT','audit_coverage','Audit coverage must be an object.')
    else:
        areas=inventory.get('declared_areas',[]) if isinstance(inventory,dict) else []
        if not isinstance(areas,list) or any(not nonempty(a) for a in areas):
            err('INVALID_AUDIT','audit_inventory','Audit areas must be nonempty strings.'); areas=[]
        for area,entry in coverage.items():
            if area not in areas or not isinstance(entry,dict):
                err('INVALID_AUDIT','audit_coverage',f'Invalid or undeclared audit area {area}.'); continue
            disposition=entry.get('disposition')
            if disposition not in ('finding','no_issue_found','not_applicable','blocked','not_run'): err('INVALID_AUDIT','audit_coverage',f'Invalid disposition for {area}.')
            if disposition=='finding' and not (entry.get('finding_refs') and entry.get('evidence_refs')): err('INVALID_AUDIT','audit_coverage',f'Finding area {area} needs finding and evidence.')
            if disposition=='no_issue_found' and not nonempty(entry.get('inspection_basis')): err('INVALID_AUDIT','audit_coverage',f'Area {area} needs an inspection basis.')
            if disposition in ('not_applicable','blocked') and not nonempty(entry.get('reason')): err('INVALID_AUDIT','audit_coverage',f'Area {area} needs a reason.')
    if not any(d['code'] in ('INVALID_GATE','GATE_CYCLE','INVALID_AUDIT') for d in ds):
        for key,item in gates.items():
            if item['state'] not in ('pass','not_applicable') or key=='initiate': continue
            deps=item.get('dependencies',[]) if key.startswith('custom_') else DEPS.get(key,())
            if key=='triage':
                if any(gates[s]['state'] not in TERMINAL for s in STAGES[:7]): err('GATE_DEPENDENCY','gates','Triage has unfinished audit stages.')
            elif key=='release_report':
                if gates['triage']['state'] not in TERMINAL: err('GATE_DEPENDENCY','gates','Report precedes triage disposition.')
            elif any(gates[d]['state'] not in ('pass','not_applicable') for d in deps): err('GATE_DEPENDENCY','gates',f'Passed gate {key} has an unsatisfied dependency.')
        if gates['technical_audit']['state']=='pass':
            inv=run.get('audit_inventory'); coverage=run.get('audit_coverage')
            if not isinstance(inv,dict) or not isinstance(inv.get('checklist'),dict) or inv['checklist'].get('availability')!='available' or not inv.get('declared_areas') or not isinstance(coverage,dict) or any(coverage.get(a,{}).get('disposition') not in ('finding','no_issue_found','not_applicable') for a in inv['declared_areas']):
                err('AUDIT_COVERAGE_INCOMPLETE','audit_coverage','Technical audit coverage is incomplete.')
    if run.get('status')=='completed':
        report=run.get('report')
        if not isinstance(report,dict): err('INVALID_RUN','report','Completed run requires a final report.')
        elif report.get('scope_ref')!=run.get('scope_snapshot') or report.get('baseline_ref')!=run.get('baseline_snapshot'): err('INVALID_RUN','report','Report context must match run snapshots.')
        if any(not isinstance(item,dict) or item.get('state') not in TERMINAL for item in gates.values()): err('GATES_INCOMPLETE','gates','Completed run has unfinished gates.')
    return ds


def validate_pins(store,run):
    """Check every exact reference in the run, including historical revisions."""
    ds=[]
    def walk(obj,path):
        if isinstance(obj,dict):
            if set(obj)=={'record_id','record_version'}:
                try: pin(store,obj)
                except TafError as e: ds.append(diag('MISSING_REVISION','error',run,path,str(e)))
            else:
                for k,v in obj.items(): walk(v,f'{path}.{k}' if path else k)
        elif isinstance(obj,list):
            for i,v in enumerate(obj): walk(v,f'{path}[{i}]')
    walk(run,'')
    return ds
