"""Locked record operations and whole-model validation."""
from __future__ import annotations
from .core import TafError, jsonbytes, lock, now, syncdir, write_new
from .model import (COMMON, FIELDS, PREFIX, REFS, STATUS, TRANSITIONS,
                    model_diagnostics, validate_record)

APPEND_ONLY = {'baseline','verification','evidence','coverage_assertion','impact','applicability','readiness'}
INITIAL = {'scope':'draft','use_case':'draft','requirement':'draft','finding':'suspected','capability':'draft','asset':'draft','decision':'draft','change':'draft','verification':'completed','evidence':'captured'}
LIMITATION = 'Structural validation does not establish behavioral correctness or evidence freshness.'


def snapshot(store):
    records = {}
    for kind, prefix in PREFIX.items():
        for rid in store.ids(kind, prefix):
            if not (store.path(rid) / 'HEAD').exists():
                continue
            records[rid] = store.read(rid)
    return records


def errors(diags): return [d for d in diags if d['severity']=='error']


def fail_diagnostics(diags):
    e = errors(diags)
    if e:
        exc = TafError('INVALID_RECORD', e[0]['message'], 3)
        exc.diagnostics = e
        raise exc


def add(store, value, *, confirmed_scope=None):
    if not isinstance(value,dict): raise TafError('INVALID_RECORD','Input must be a JSON object.',3)
    kind=value.get('type')
    if not isinstance(kind,str) or kind not in INITIAL: raise TafError('INVALID_TYPE','Record type cannot be created using this command.',3)
    forbidden={'id','record_version','created_at','updated_at','transition_history'} & value.keys()
    if forbidden: raise TafError('INVALID_RECORD','Store-controlled fields are not accepted on creation.',3)
    status=value.get('status', INITIAL[kind])
    if status != INITIAL[kind]: raise TafError('INVALID_STATUS',f'New {kind} records must begin as {INITIAL[kind]}.',3)
    candidate=dict(value,status=status)
    with lock(store.base/'locks/store.lock'):
        records=snapshot(store)
        if confirmed_scope is not None:
            from .assessment import confirm_basis
            confirm_basis(store,candidate,records,confirmed_scope)
        elif 'verification_basis' in candidate:
            raise TafError('INVALID_RECORD','Use taf verify record to confirm a verification basis.',3)
        # Validation does not depend on an ID for a new record.
        fail_diagnostics(validate_record(candidate,records,creating=True))
        fields={k:v for k,v in candidate.items() if k!='type'}
        if kind not in APPEND_ONLY: fields['transition_history']=[]
        return store.create(kind,PREFIX[kind],fields)


def write_locked(store, old, value):
    rid=old['id']; d=store.path(rid); revs=d/'revisions'
    import re
    nums=[int(p.stem) for p in revs.iterdir() if re.fullmatch(r'\d{6,}\.json',p.name)]
    n=max([old['record_version'],*nums])+1
    rec=dict(value,record_version=n,updated_at=now())
    write_new(revs/f'{n:06d}.json',jsonbytes(rec)); syncdir(revs)
    write_new(d/'HEAD',f'{n}\n'.encode()); syncdir(d)
    return rec


def update(store,rid,value,expected):
    if not isinstance(value,dict): raise TafError('INVALID_RECORD','Input must be a JSON object.',3)
    with lock(store.base/'locks/store.lock'):
        records=snapshot(store); old=records.get(rid)
        if old is None: raise TafError('RECORD_NOT_FOUND',f'Record {rid} does not exist.',3)
        if old['record_version']!=expected: raise TafError('UPDATE_CONFLICT','Record version changed.',3)
        kind=old['type']
        if kind in APPEND_ONLY or kind=='run': raise TafError('IMMUTABLE_RECORD','Use run commands for run records; append-only records cannot be updated.',3)
        for f in ('id','type','created_at','status','record_version','updated_at','transition_history'):
            if f in value and value[f]!=old.get(f): raise TafError('IMMUTABLE_FIELD',f'{f} is store-controlled or requires a transition.',3)
        # Input is a full replacement, but store-managed fields may be omitted.
        candidate=dict(value)
        for f in ('id','type','created_at','status','record_version','updated_at','transition_history'):
            if f in old: candidate[f]=old[f]
        if kind=='project' and candidate.get('repository')!=old.get('repository'): raise TafError('IMMUTABLE_FIELD','Repository identity is immutable.',3)
        if kind=='decision' and old['status'] in ('decided','superseded'):
            for f in FIELDS[kind]:
                if candidate.get(f)!=old.get(f): raise TafError('IMMUTABLE_RECORD','Decided choices require supersession.',3)
        if kind=='change' and old['status']=='completed':
            if any(candidate.get(f)!=old.get(f) for f in FIELDS[kind]): raise TafError('IMMUTABLE_RECORD','Completed changes require supersession.',3)
        exclusions=candidate.get('exclusions',[])
        if kind=='scope' and isinstance(exclusions,list) and any(isinstance(x,str) for x in exclusions): raise TafError('INVALID_RECORD','Convert legacy exclusions to structured objects.',3)
        records[rid]=candidate
        fail_diagnostics(validate_record(candidate,records,legacy=False))
        return write_locked(store,old,candidate)


def transition(store,rid,to,reason,expected,verification=None,replacement=None):
    if not isinstance(reason,str) or not reason.strip(): raise TafError('INVALID_TRANSITION','A transition reason is required.',3)
    with lock(store.base/'locks/store.lock'):
        records=snapshot(store); old=records.get(rid)
        if old is None: raise TafError('RECORD_NOT_FOUND',f'Record {rid} does not exist.',3)
        if old['record_version']!=expected: raise TafError('UPDATE_CONFLICT','Record version changed.',3)
        kind=old['type']; status=old['status']
        if to not in TRANSITIONS.get(kind,{}).get(status,set()): raise TafError('INVALID_TRANSITION',f'Cannot transition {status} to {to}.',3)
        candidate=dict(old,status=to)
        if verification:
            if kind!='finding' or to!='verified_fixed': raise TafError('INVALID_TRANSITION','Verification only applies to verified_fixed.',3)
            candidate['verification_refs']=list(dict.fromkeys(candidate.get('verification_refs',[])+[verification]))
        if replacement:
            if kind!='decision' or to!='superseded': raise TafError('INVALID_TRANSITION','Replacement only applies to decision supersession.',3)
            candidate['superseded_by_ref']=replacement
        records[rid]=candidate
        fail_diagnostics(validate_record(candidate,records))
        if kind=='finding' and to=='verified_fixed':
            refs=candidate.get('verification_refs',[])
            def supports_finding(v):
                if not v or v.get('type')!='verification' or v.get('result')!='pass' or rid not in v.get('target_refs',[]) or not v.get('evidence_refs') or errors(validate_record(v,records)):
                    return False
                return all((e:=records.get(eid)) and e.get('type')=='evidence' and not errors(validate_record(e,records)) for eid in v['evidence_refs'])
            if not any(supports_finding(records.get(x)) for x in refs):
                raise TafError('VERIFICATION_REQUIRED','A matching passing verification with evidence and context is required.',3)
        if kind=='decision' and to=='superseded':
            target=records.get(candidate.get('superseded_by_ref'))
            if not target or target.get('supersedes_ref')!=rid or target.get('status')!='decided': raise TafError('INVALID_SUPERSESSION','Replacement must be a decided decision pointing to this decision.',3)
        if to=='retired':
            # Do not invalidate an existing active contract by retirement.
            for other in records.values():
                if other.get('id')==rid or other.get('status') not in ('active','implemented'): continue
                bad=[d for d in validate_record(other,records) if d['code']=='TARGET_STATE' and rid in d['message']]
                if bad: raise TafError('DEPENDENTS_ACTIVE',f"Retirement would invalidate {other['id']}.",3)
        history=list(old.get('transition_history',[])); history.append({'from':status,'to':to,'reason':reason,'at':now()})
        if verification: history[-1]['verification_ref']=verification
        if replacement: history[-1]['replacement_ref']=replacement
        candidate['transition_history']=history
        return write_locked(store,old,candidate)


def validate(store,rid=None,*,freshness=False):
    with lock(store.base/'locks/store.lock'):
        records={}; scan_diags=[]
        for kind,prefix in PREFIX.items():
            for item in store.ids(kind,prefix):
                if not (store.path(item)/'HEAD').exists():
                    scan_diags.append({'code':'INCOMPLETE_RECORD','severity':'incomplete','record_id':item,'field':'HEAD','message':'Record creation was not completed; ID remains reserved.'})
                    continue
                try:
                    records[item]=store.read(item)
                except TafError as e:
                    scan_diags.append({'code':'CORRUPT_RECORD','severity':'error','record_id':item,'field':'HEAD','message':str(e)})
        if rid and rid not in records and not any(d['record_id']==rid for d in scan_diags):
            raise TafError('RECORD_NOT_FOUND',f'Record {rid} does not exist.',3)
        ds=scan_diags+model_diagnostics(records)
        from .runs import validate_pins
        from .assertions import assertion_pins
        from .assessment import pin_diagnostics
        for item in records.values():
            ds.extend(pin_diagnostics(store,item))
            if item.get('type')=='coverage_assertion': ds.extend(assertion_pins(store,item))
        for item in records.values():
            if item.get('type')=='run': ds.extend(validate_pins(store,item))
        if rid: ds=[d for d in ds if d.get('record_id')==rid]
        result='invalid' if errors(ds) else ('valid_with_incomplete_drafts' if any(d['severity']=='incomplete' for d in ds) else 'valid')
        response={'domain_result':result,'diagnostics':ds,'limitations':[LIMITATION]}
        if freshness:
            from .integrity import inspect
            response['validation_scope']='structural_including_freshness_contracts'
            response['evidence_integrity']=[]
            for item in records.values():
                if item['type']!='evidence' or (rid and rid!=item['id']): continue
                status,reason=inspect(store.root,item)
                response['evidence_integrity'].append({'record_id':item['id'],'integrity':status,'reason_code':reason})
                if reason: ds.append({'code':reason,'severity':'warning','record_id':item['id'],'field':'location','message':'Evidence needs review before reuse.'})
        return response
