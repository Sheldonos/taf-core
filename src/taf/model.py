"""Increment 2 record contracts, references and state rules.

Validation is structural: it does not establish that a check ran, that evidence
proves a claim, or that evidence remains fresh in a later context.
"""
from __future__ import annotations
import re
from datetime import datetime
from pathlib import PurePosixPath

COMMON = {'id','type','record_version','title','status','created_at','updated_at','owner','metadata','transition_history'}
FIELDS = {
 'impact': {'configuration','prior_readiness_refs','policy','scope_ref','environment','source_baseline_ref','target_baseline_ref','source_run_ref','changes','assessments','unknown_items','limitations','truncated','comparison_state','path_resolution','commit_changed','source_refs','target_refs','input_digest','recommended_level'},
 'applicability': {'policy','verification_ref','evidence_ref','target_ref','scope_ref','target_baseline_ref','environment','impact_refs','decision','state','reason','assessed_by','resolved_change_keys','basis_digest','replacement_ref','supersedes_ref','configuration_digest'},
 'readiness': {'scope_ref','target_baseline_ref','environment','policy','policy_digest','evaluated_at','gates','blockers','conditions','exclusions','limitations','inputs','freshness','configuration_digest','run_ref','supersedes_ref'},
 'coverage_assertion': {'assertion_kind','scope_ref','use_case_ref','environment','category','value','verification_ref','reason','recorded_by','supersedes_ref'},
 'run': {'profile','objective','scope_snapshot','baseline_snapshot','environment','gates','audit_inventory','audit_coverage','checkpoints','report','limitations','change_trigger','continues_run_ref','context_review','linked_records','reassessment_basis'},
 'project': {'purpose','repository'},
 'scope': {'objective','purpose_kind','included_use_cases','target_environments','exclusions','required_gates','freshness_policy'},
 'baseline': {'repository_state','capture_policy','capture_complete','limitations','impact_manifest','model_refs'},
 'use_case': {'actor','goal','entry_points','preconditions','expected_outcomes','acceptance_criteria','failure_recovery','failure_recovery_reason','capability_refs'},
 'requirement': {'statement','origin','acceptance_criteria','use_case_refs','basis_confirmed'},
 'finding': {'classification','severity','observation','expected_behavior','expected_behavior_reason','evidence_refs','affected_refs','verification_refs'},
 'capability': {'purpose','contract','use_case_refs','requirement_refs','asset_refs','gap_reason'},
 'asset': {'kind','purpose','location','capability_refs','responsibility','contract','dependency_refs'},
 'decision': {'context','decision_kind','option_reason','options','selected_option','rationale','decision_maker','affected_refs','supersedes_ref','superseded_by_ref'},
 'change': {'summary','addresses_refs','affected_asset_refs','implementation_context','verification_refs','supersedes_ref'},
 'verification': {'claim','verification_basis','target_refs','method','result','context','attestation','evidence_refs','limitations','reason','supersedes_ref'},
 'evidence': {'kind','description','capture_context','location','observation','captured_by','limitations','digest','supersedes_ref'},
}
PREFIX = {'impact':'IMP','applicability':'APP','readiness':'RDY','project':'PRJ','scope':'SCP','baseline':'BASE','use_case':'UC','requirement':'REQ','finding':'FND','capability':'CAP','asset':'AST','decision':'DEC','change':'CHG','verification':'VER','evidence':'EVD','run':'RUN','coverage_assertion':'COV'}
STATUS = {
 'impact':{'recorded'}, 'applicability':{'assessed'}, 'readiness':{'go','go_with_conditions','no_go'},
 'coverage_assertion': {'recorded'},
 'run': {'pending','running','paused','blocked','completed','failed','cancelled'},
 'project': {'active','retired'}, 'scope': {'draft','active','retired'}, 'baseline': {'captured'},
 'use_case': {'draft','active','deferred','retired'}, 'requirement': {'draft','active','deferred','retired'},
 'finding': {'suspected','confirmed','in_progress','fixed_pending_verification','verified_fixed','deferred','blocked','false_positive'},
 'capability': {'draft','missing','partial','implemented','blocked','not_applicable','retired'},
 'asset': {'draft','active','blocked','retired'}, 'decision': {'draft','awaiting_decision','decided','superseded','withdrawn'},
 'change': {'draft','planned','in_progress','completed','blocked','abandoned'},
 'verification': {'completed'}, 'evidence': {'captured'},
}
REFS = {
 'applicability':{'supersedes_ref':{'applicability'}}, 'readiness':{'supersedes_ref':{'readiness'}},
 'coverage_assertion': {'supersedes_ref': {'coverage_assertion'}},
 'scope': {'included_use_cases': {'use_case'}}, 'use_case': {'capability_refs': {'capability'}},
 'requirement': {'use_case_refs': {'use_case'}},
 'finding': {'evidence_refs': {'evidence'},'affected_refs': {'use_case','requirement','capability','asset'},'verification_refs': {'verification'}},
 'capability': {'use_case_refs': {'use_case'},'requirement_refs': {'requirement'},'asset_refs': {'asset'}},
 'asset': {'capability_refs': {'capability'},'dependency_refs':{'asset'}},
 'decision': {'affected_refs': {'use_case','requirement','finding','capability','asset'},'supersedes_ref': {'decision'},'superseded_by_ref': {'decision'}},
 'change': {'addresses_refs': {'finding','requirement','decision'},'affected_asset_refs': {'asset'},'verification_refs': {'verification'},'supersedes_ref': {'change'}},
 'verification': {'target_refs': {'finding','requirement','capability','asset','use_case'},'evidence_refs': {'evidence'},'supersedes_ref': {'verification'}},
 'evidence': {'supersedes_ref': {'evidence'}},
}
LISTS = {'scope': {'included_use_cases','target_environments','exclusions'}, 'use_case': {'entry_points','preconditions','expected_outcomes','acceptance_criteria','failure_recovery','capability_refs'}, 'requirement': {'acceptance_criteria','use_case_refs'}, 'finding': {'evidence_refs','affected_refs','verification_refs'}, 'capability': {'use_case_refs','requirement_refs','asset_refs'}, 'asset': {'capability_refs','dependency_refs'}, 'decision': {'options','affected_refs'}, 'change': {'addresses_refs','affected_asset_refs','verification_refs'}, 'verification': {'target_refs','evidence_refs','limitations'}, 'evidence': {'limitations'}}
FINDING = {'suspected':{'confirmed','false_positive'}, 'confirmed':{'in_progress','deferred','blocked'}, 'in_progress':{'fixed_pending_verification','blocked','deferred'}, 'fixed_pending_verification':{'verified_fixed','in_progress','blocked'}, 'verified_fixed':{'confirmed'}, 'blocked':{'confirmed'}, 'deferred':{'confirmed'}, 'false_positive':set()}
DECISION = {'draft':{'awaiting_decision','withdrawn'}, 'awaiting_decision':{'decided','withdrawn'}, 'decided':{'superseded'}, 'superseded':set(), 'withdrawn':set()}
TRANSITIONS = {
 'project': {'active':{'retired'}, 'retired':set()},
 'scope': {'draft':{'active','retired'}, 'active':{'retired'}, 'retired':set()},
 'use_case': {'draft':{'active','deferred','retired'}, 'active':{'deferred','retired'}, 'deferred':{'active','retired'}, 'retired':set()},
 'requirement': {'draft':{'active','deferred','retired'}, 'active':{'deferred','retired'}, 'deferred':{'active','retired'}, 'retired':set()},
 'finding': FINDING,
 'capability': {'draft':{'missing','partial','implemented','blocked','not_applicable','retired'}, 'missing':{'partial','implemented','blocked','retired'}, 'partial':{'implemented','blocked','missing','retired'}, 'implemented':{'partial','blocked','retired'}, 'blocked':{'missing','partial','implemented','retired'}, 'not_applicable':{'retired'}, 'retired':set()},
 'asset': {'draft':{'active','blocked','retired'}, 'active':{'blocked','retired'}, 'blocked':{'active','retired'}, 'retired':set()},
 'decision': DECISION,
 'change': {'draft':{'planned','abandoned'}, 'planned':{'in_progress','blocked','abandoned'}, 'in_progress':{'completed','blocked','abandoned'}, 'blocked':{'planned','in_progress','abandoned'}, 'completed':set(), 'abandoned':set()},
}
KINDS = {'workflow','rule','command','skill','mode','integration','prompt','logic','test','fixture','document','configuration'}
FCLASS = {'defect','missing_capability','conflict','product_decision','external_dependency','unverified_claim','other'}


def diag(code, severity, rec, field, message):
    return {'code':code,'severity':severity,'record_id':rec.get('id'), 'field':field,'message':message}


def nonempty(value): return isinstance(value,str) and bool(value.strip())


def safe_path(value):
    if not nonempty(value): return False
    p = PurePosixPath(value)
    return not p.is_absolute() and '..' not in p.parts and '\x00' not in value


def validate_record(rec, records, *, creating=False, legacy=False):
    """Return diagnostics for a record against a consistent record snapshot."""
    d=[]
    if not isinstance(rec,dict): return [diag('INVALID_RECORD','error',{},'', 'Record must be a JSON object.')]
    kind=rec.get('type'); status=rec.get('status'); rid=rec.get('id')
    if not isinstance(kind,str) or kind not in FIELDS: return [diag('INVALID_TYPE','error',rec,'type','Unknown record type.')]
    def error(code, field, msg, incomplete=False): d.append(diag(code,'incomplete' if incomplete else 'error',rec,field,msg))
    def required(field, cond=None):
        val=rec.get(field); ok=nonempty(val) if cond is None else cond
        if not ok: error('REQUIRED_FIELD',field,f'{field} is required.', status=='draft')
    extras=set(rec)-COMMON-FIELDS[kind]
    if extras: error('UNKNOWN_FIELD', sorted(extras)[0], 'Unknown top-level field.')
    if not nonempty(rec.get('title')): error('REQUIRED_FIELD','title','Title must be nonempty.')
    if not isinstance(status,str) or status not in STATUS[kind]: error('INVALID_STATUS','status','Invalid status for record type.')
    if rid is not None:
        if not isinstance(rid,str) or not re.fullmatch(re.escape(PREFIX[kind])+r'-\d{3,}',rid): error('INVALID_FIELD','id','Record ID does not match its type.')
        if type(rec.get('record_version')) is not int or rec['record_version'] < 1: error('INVALID_FIELD','record_version','Record version must be a positive integer.')
        for field in ('created_at','updated_at'):
            try:
                timestamp=datetime.fromisoformat(rec.get(field,'').replace('Z','+00:00'))
                if timestamp.utcoffset() is None or timestamp.utcoffset().total_seconds()!=0: raise ValueError('not UTC')
            except (TypeError,ValueError,AttributeError): error('INVALID_FIELD',field,'Timestamp must be RFC 3339 UTC.')
    if 'transition_history' in rec and not isinstance(rec['transition_history'],list): error('INVALID_FIELD','transition_history','Transition history must be an array.')
    if 'metadata' in rec and not isinstance(rec['metadata'],dict): error('INVALID_FIELD','metadata','Metadata must be an object.')
    for field in LISTS.get(kind,set()):
        if field in rec and not isinstance(rec[field],list): error('INVALID_FIELD',field,'Field must be an array.')
    text_fields={
      'project': {'purpose'}, 'scope': {'objective','purpose_kind'},
      'use_case': {'actor','goal','failure_recovery_reason'}, 'requirement': {'statement'},
      'finding': {'classification','severity','observation','expected_behavior','expected_behavior_reason'},
      'capability': {'purpose','gap_reason'}, 'asset': {'kind','purpose','responsibility'},
      'decision': {'context','decision_kind','option_reason','selected_option','rationale','decision_maker'},
      'change': {'summary','implementation_context'}, 'verification': {'claim','result','reason'},
      'evidence': {'kind','description','observation','captured_by'},
    }
    for field in text_fields.get(kind,set()):
        if field in rec and rec[field] is not None and not isinstance(rec[field],str): error('INVALID_FIELD',field,'Field must be a string or null.')
    # Drafts remain savable but visibly incomplete when required content is absent.
    draft_required={'scope':['objective'], 'use_case':['actor','goal','entry_points','acceptance_criteria','capability_refs'],
                    'requirement':['statement','origin','acceptance_criteria'], 'capability':['purpose','contract'],
                    'asset':['purpose','location','contract'], 'decision':['context','options'], 'change':['summary']}
    if status=='draft':
        for field in draft_required.get(kind,[]):
            if not rec.get(field): error('REQUIRED_FIELD',field,f'{field} is required before activation.',True)
    if rec.get('owner') is not None and not nonempty(rec.get('owner')): error('INVALID_FIELD','owner','Owner must be a nonempty string or null.')
    nested={
      'requirement': {'origin': {'kind','description','reference'}},
      'capability': {'contract': {'inputs','outputs','behavior','failure_behavior'}},
      'asset': {'location': {'kind','path','reference','reason','match'},
                'contract': {'inputs','outputs','dependencies','side_effects','behavior','failure_behavior','trigger','triggers','steps','branches','checkpoints','handoffs','terminal_states','recovery','scope','precedence','enforcement','invocation','arguments','defaults','errors','references','tools','stop_conditions','mission','allowed_tools','authority','output_contract','transport','schemas','authentication','health','timeout','intended_user','constraints'}},
      'verification': {'method': {'kind','procedure'}, 'context': {'environment','baseline_ref','external_description','configuration'},
                       'attestation': {'recorded_by','performed_by','independent_of_implementation'}},
      'evidence': {'location': {'kind','path','uri'}, 'digest': {'algorithm','value'},
                   'capture_context': {'observed_at','environment','baseline_ref','external_description','configuration','project_revision','artifact_digest'}},
    }
    for field,allowed in nested.get(kind,{}).items():
        val=rec.get(field)
        if val is not None and (not isinstance(val,dict) or bool(set(val)-allowed)):
            error('INVALID_FIELD',field,'Expected an object with only supported fields.')
    text_arrays={'scope':{'target_environments'}, 'use_case':{'entry_points','preconditions','expected_outcomes','acceptance_criteria'},
                 'requirement':{'acceptance_criteria'}, 'verification':{'limitations'}, 'evidence':{'limitations'}}
    for field in text_arrays.get(kind,set()):
        val=rec.get(field,[])
        if isinstance(val,list) and any(not nonempty(x) for x in val): error('INVALID_FIELD',field,'Entries must be nonempty strings.')
    if kind=='use_case' and isinstance(rec.get('failure_recovery',[]),list):
        for item in rec.get('failure_recovery',[]):
            if not isinstance(item,dict) or set(item)!={'condition','expected_behavior'} or not all(nonempty(v) for v in item.values()): error('INVALID_FIELD','failure_recovery','Each entry requires condition and expected_behavior.')
    if kind in ('project','scope','baseline') and legacy:
        pass
    if kind=='scope':
        purpose=rec.get('purpose_kind','discovery');
        if purpose not in ('discovery','use_case_assessment'): error('INVALID_FIELD','purpose_kind','Invalid scope purpose.')
        exc=rec.get('exclusions',[])
        if isinstance(exc,list):
            for item in exc:
                if isinstance(item,str) and legacy: d.append(diag('LEGACY_EXCLUSION','warning',rec,'exclusions','Convert string exclusions when updating.'))
                elif not isinstance(item,dict) or set(item)!={'description','reason'} or not all(nonempty(item[k]) for k in item): error('INVALID_FIELD','exclusions','Exclusions require description and reason.')
        if status=='active':
            required('objective'); required('target_environments',isinstance(rec.get('target_environments'),list) and bool(rec['target_environments']) and all(nonempty(x) for x in rec['target_environments']))
            if purpose=='use_case_assessment': required('included_use_cases',bool(rec.get('included_use_cases')))
    if kind=='use_case' and status=='active':
        for f in ('actor','goal'): required(f)
        for f in ('entry_points','acceptance_criteria','capability_refs'): required(f,isinstance(rec.get(f),list) and bool(rec[f]))
        if not rec.get('failure_recovery') and not nonempty(rec.get('failure_recovery_reason')): required('failure_recovery',False)
    if kind=='requirement':
        if status=='active':
            required('statement'); required('acceptance_criteria',isinstance(rec.get('acceptance_criteria'),list) and bool(rec['acceptance_criteria']))
            origin=rec.get('origin'); required('origin',isinstance(origin,dict) and origin.get('kind') in ('user_instruction','finding','existing_contract','operational_constraint','inferred') and (nonempty(origin.get('description')) or nonempty(origin.get('reference'))))
            if isinstance(origin,dict) and origin.get('kind')=='inferred' and rec.get('basis_confirmed') is not True: error('INFERRED_UNCONFIRMED','basis_confirmed','Inferred requirement must be confirmed.')
    if kind=='finding':
        if not isinstance(rec.get('classification'),str) or rec['classification'] not in FCLASS: error('INVALID_FIELD','classification','Invalid finding classification.')
        if rec.get('severity') not in ('critical','high','medium','low','unknown'): error('INVALID_FIELD','severity','Invalid severity.')
        required('observation')
        if status not in ('suspected',):
            required('evidence_refs',isinstance(rec.get('evidence_refs'),list) and bool(rec['evidence_refs']))
            if not nonempty(rec.get('expected_behavior')) and not nonempty(rec.get('expected_behavior_reason')): required('expected_behavior',False)
    if kind=='capability' and status!='draft':
        required('purpose'); required('use_case_refs',bool(rec.get('use_case_refs') or rec.get('requirement_refs')))
        if status in ('missing','blocked','not_applicable'): required('gap_reason')
        if status=='implemented': required('asset_refs',bool(rec.get('asset_refs')))
        contract=rec.get('contract')
        if not isinstance(contract,dict) or not {'inputs','outputs','behavior','failure_behavior'} <= set(contract): error('INVALID_FIELD','contract','Contract requires inputs, outputs, behavior and failure_behavior.')
    if kind in ('capability','asset') and rec.get('contract') is not None and not isinstance(rec.get('contract'),dict): error('INVALID_FIELD','contract','Contract must be an object.')
    if kind=='asset':
        if not isinstance(rec.get('kind'),str) or rec['kind'] not in KINDS: error('INVALID_FIELD','kind','Invalid asset kind.')
        loc=rec.get('location')
        if isinstance(loc,dict) and loc.get('kind')=='repository_path' and not safe_path(loc.get('path')): error('INVALID_PATH','location','Repository path must be safe and relative.')
        if status=='active':
            required('purpose'); required('capability_refs',bool(rec.get('capability_refs') or nonempty(rec.get('responsibility'))))
            loc=rec.get('location'); required('location',isinstance(loc,dict) and loc.get('kind') in ('repository_path','external_reference','none'))
            if isinstance(loc,dict):
                if loc.get('kind')=='external_reference' and not nonempty(loc.get('reference')): required('location',False)
                if loc.get('kind')=='none' and not nonempty(loc.get('reason')): required('location',False)
            required('contract',isinstance(rec.get('contract'),dict) and bool(rec['contract']))
    if kind=='decision':
        options=rec.get('options')
        if isinstance(options,list):
            if any(not isinstance(o,dict) or set(o)-{'id','description'} or not nonempty(o.get('id')) or not nonempty(o.get('description')) for o in options): error('INVALID_FIELD','options','Each option requires id and description.')
            elif len({o['id'] for o in options}) != len(options): error('INVALID_FIELD','options','Option IDs must be unique.')
    if kind=='decision' and status not in ('draft','withdrawn'):
        required('context'); options=rec.get('options'); required('options',isinstance(options,list) and bool(options))
        if rec.get('decision_kind') not in ('product','other'): error('INVALID_FIELD','decision_kind','Decision kind must be product or other.')
        if isinstance(options,list):
            if rec.get('decision_kind')=='product' and len(options)<2: error('INVALID_FIELD','options','Product decisions require two options.')
            if rec.get('decision_kind')=='other' and len(options)<2 and not nonempty(rec.get('option_reason')): error('REQUIRED_FIELD','option_reason','Explain why only one option is recorded.')
        if status in ('decided','superseded'):
            required('rationale'); required('decision_maker')
            if not isinstance(options,list) or not any(isinstance(o,dict) and o.get('id')==rec.get('selected_option') and nonempty(rec.get('selected_option')) for o in options): error('INVALID_FIELD','selected_option','Select a listed option.')
            if status=='superseded': required('superseded_by_ref')
    if kind=='change' and status not in ('draft','abandoned'):
        required('summary')
        if status=='completed':
            required('addresses_refs',bool(rec.get('addresses_refs'))); required('implementation_context')
    if kind=='verification':
        required('claim'); required('target_refs',bool(rec.get('target_refs')))
        method=rec.get('method'); required('method',isinstance(method,dict) and nonempty(method.get('kind')) and nonempty(method.get('procedure')))
        result=rec.get('result')
        if result not in ('pass','fail','blocked','not_run','not_applicable'): error('INVALID_FIELD','result','Invalid verification result.')
        if result in ('pass','fail'): required('evidence_refs',bool(rec.get('evidence_refs')))
        if result in ('blocked','not_run','not_applicable'): required('reason')
        ctx=rec.get('context'); required('context',isinstance(ctx,dict) and nonempty(ctx.get('environment')) and (nonempty(ctx.get('baseline_ref')) or nonempty(ctx.get('external_description'))))
        if isinstance(ctx,dict) and ctx.get('baseline_ref'):
            reference(rec,'context.baseline_ref',ctx['baseline_ref'],{'baseline'},records,d,False)
        att=rec.get('attestation'); required('attestation',isinstance(att,dict) and nonempty(att.get('recorded_by')) and nonempty(att.get('performed_by')) and (type(att.get('independent_of_implementation')) is bool or att.get('independent_of_implementation')=='unknown'))
    if kind=='evidence':
        for f in ('kind','description','captured_by'): required(f)
        capture=rec.get('capture_context')
        context_ok=isinstance(capture,dict) and nonempty(capture.get('observed_at')) and any(nonempty(capture.get(f)) for f in ('environment','baseline_ref','external_description'))
        if context_ok:
            try:
                timestamp=datetime.fromisoformat(capture['observed_at'].replace('Z','+00:00'))
                context_ok=timestamp.utcoffset() is not None
            except ValueError: context_ok=False
        required('capture_context',context_ok)
        if isinstance(capture,dict) and capture.get('baseline_ref'):
            reference(rec,'capture_context.baseline_ref',capture['baseline_ref'],{'baseline'},records,d,False)
        if not rec.get('location') and not nonempty(rec.get('observation')): required('observation',False)
        loc=rec.get('location')
        if loc is not None:
            if not isinstance(loc,dict) or loc.get('kind') not in ('repository_path','external_uri'): error('INVALID_FIELD','location','Invalid evidence location.')
            elif loc['kind']=='repository_path' and not safe_path(loc.get('path')): error('INVALID_PATH','location','Repository path must be safe and relative.')
            elif loc['kind']=='external_uri' and not nonempty(loc.get('uri')): required('location',False)
    for field,allowed in REFS.get(kind,{}).items():
        val=rec.get(field)
        if val is None: continue
        values=val if field in LISTS.get(kind, set()) else [val]
        if not isinstance(values,list): continue
        for item in values: reference(rec,field,item,allowed,records,d,status=='draft')
    # Active contracts require eligible target states.
    checks=[]
    if kind=='scope' and status=='active' and rec.get('purpose_kind','discovery')=='use_case_assessment': checks=[('included_use_cases',{'active'})]
    if kind=='use_case' and status=='active': checks=[('capability_refs',{'missing','partial','implemented','blocked'})]
    if kind=='capability' and status=='implemented': checks=[('asset_refs',{'active','blocked'})]
    for field,eligible in checks:
        for target in rec.get(field,[]) if isinstance(rec.get(field),list) else []:
            if isinstance(target,str) and target in records and records[target].get('status') not in eligible: error('TARGET_STATE',field,f'{target} is not in an eligible state.')
    if (kind=='capability' and status not in ('draft','retired')) or (kind=='asset' and status=='active'):
        for field in (('use_case_refs','requirement_refs') if kind=='capability' else ('capability_refs',)):
            for target in rec.get(field,[]) if isinstance(rec.get(field),list) else []:
                if isinstance(target,str) and target in records and records[target].get('status')=='retired': error('TARGET_STATE',field,f'{target} is not in an eligible state.')
    if kind in ('asset','scope','verification','evidence','impact','applicability','readiness','baseline'):
        from .assessment import diagnostics
        d.extend(diagnostics(rec,records))
    if kind=='coverage_assertion':
        from .assertions import assertion_diagnostics
        d.extend(assertion_diagnostics(rec,records))
    if kind=='run':
        from .runs import run_diagnostics
        d.extend(run_diagnostics(rec,records))
    return d


def reference(rec,field,item,allowed,records,d,draft):
    if not isinstance(item,str) or not re.fullmatch(r'[A-Z]+-\d{3,}',item):
        d.append(diag('INVALID_REFERENCE','error',rec,field,'Reference must be a valid record ID.')); return
    possible={PREFIX[x] for x in allowed}
    if item.rsplit('-',1)[0] not in possible:
        d.append(diag('REFERENCE_TYPE','error',rec,field,f'{item} has a disallowed type.')); return
    target=records.get(item)
    if target is None:
        d.append(diag('REF_NOT_FOUND','incomplete' if draft else 'error',rec,field,f'Referenced record {item} does not exist.')); return
    if target.get('type') not in allowed: d.append(diag('REFERENCE_TYPE','error',rec,field,f'{item} has a disallowed type.'))


def model_diagnostics(records):
    result=[]
    for rec in records.values(): result.extend(validate_record(rec,records,legacy=rec.get('type') in ('project','scope','baseline')))
    # Supersession is directed and must not cycle. Decision links must be reciprocal.
    for rec in records.values():
        if rec.get('type') not in ('decision','change','verification','evidence','coverage_assertion','applicability','readiness'): continue
        seen=set(); cur=rec
        while cur and isinstance(cur.get('supersedes_ref'),str):
            if cur['id'] in seen:
                result.append(diag('SUPERSESSION_CYCLE','error',rec,'supersedes_ref','Supersession cycle detected.')); break
            seen.add(cur['id']); cur=records.get(cur['supersedes_ref'])
        if rec['type']=='decision' and isinstance(rec.get('supersedes_ref'),str):
            old=records.get(rec['supersedes_ref'])
            if old and (old.get('status')!='superseded' or old.get('superseded_by_ref')!=rec['id']): result.append(diag('INCOMPLETE_SUPERSESSION','error',rec,'supersedes_ref','Prior decision does not point back to replacement.'))
        if rec['type']=='decision' and rec.get('status')=='superseded' and isinstance(rec.get('superseded_by_ref'),str):
            new=records.get(rec.get('superseded_by_ref'))
            if new and new.get('supersedes_ref')!=rec['id']: result.append(diag('INCOMPLETE_SUPERSESSION','error',rec,'superseded_by_ref','Replacement does not point back.'))
    return result
