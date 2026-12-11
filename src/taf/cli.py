import argparse
import json
import os
from pathlib import Path
import sys
import warnings
from .core import CleanupWarning, Store, TafError, baseline_fields, initialize, load, lock, repo
from . import records as record_service
from .model import PREFIX
from . import runs


class ArgumentError(Exception):
    pass

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)

def parser():
    p = JsonArgumentParser(prog='taf', description='TAF Core')
    subs = p.add_subparsers(dest='command', required=True)
    def options(q):
        q.add_argument('--project', default='.')
        q.add_argument('--json', action='store_true')
    i = subs.add_parser('init'); options(i)
    s = subs.add_parser('status'); options(s)
    b = subs.add_parser('baseline'); bs = b.add_subparsers(dest='action', required=True)
    c = bs.add_parser('capture'); options(c); c.add_argument('--include', action='append', default=[])
    r = subs.add_parser('record'); rs = r.add_subparsers(dest='action', required=True)
    show = rs.add_parser('show'); options(show); show.add_argument('id')
    update = rs.add_parser('update'); options(update); update.add_argument('id'); update.add_argument('--file', required=True); update.add_argument('--expected-version', required=True, type=int)
    add = rs.add_parser('add'); options(add); add.add_argument('--file', required=True)
    listing = rs.add_parser('list'); options(listing); listing.add_argument('--type', choices=sorted(PREFIX))
    trans = rs.add_parser('transition'); options(trans); trans.add_argument('id'); trans.add_argument('--to', required=True); trans.add_argument('--reason', required=True); trans.add_argument('--expected-version', required=True, type=int); trans.add_argument('--verification'); trans.add_argument('--replacement')
    validate = subs.add_parser('validate'); options(validate); validate.add_argument('--record')
    run = subs.add_parser('run'); sub = run.add_subparsers(dest='action', required=True)
    start = sub.add_parser('start'); options(start); start.add_argument('--profile',required=True,choices=sorted(runs.PROFILES)); start.add_argument('--scope',required=True); start.add_argument('--baseline',required=True); start.add_argument('--objective',required=True); start.add_argument('--environment',required=True); start.add_argument('--title'); start.add_argument('--details'); start.add_argument('--continues')
    st = sub.add_parser('status'); options(st); st.add_argument('id')
    ls = sub.add_parser('list'); options(ls); ls.add_argument('--scope')
    gate = sub.add_parser('gate'); gates = gate.add_subparsers(dest='gate_action',required=True)
    gs = gates.add_parser('set'); options(gs); gs.add_argument('id'); gs.add_argument('--gate',required=True); gs.add_argument('--state',required=True); gs.add_argument('--reason',required=True); gs.add_argument('--expected-version',type=int,required=True); gs.add_argument('--file')
    ga = gates.add_parser('add'); options(ga); ga.add_argument('id'); ga.add_argument('--gate',required=True); ga.add_argument('--depends-on',action='append',required=True); ga.add_argument('--expected-version',type=int,required=True)
    for action in ('audit-inventory','audit-area','checkpoint','complete'):
        cmd=sub.add_parser(action); options(cmd); cmd.add_argument('id'); cmd.add_argument('--file',required=True); cmd.add_argument('--expected-version',type=int,required=True)
        if action=='audit-area': cmd.add_argument('--area',required=True)
    link=sub.add_parser('link'); options(link); link.add_argument('id'); link.add_argument('--record',action='append',required=True); link.add_argument('--expected-version',type=int,required=True)
    pause=sub.add_parser('pause'); options(pause); pause.add_argument('id'); pause.add_argument('--reason',required=True); pause.add_argument('--expected-version',type=int,required=True)
    resume=sub.add_parser('resume'); options(resume); resume.add_argument('id'); resume.add_argument('--expected-version',type=int,required=True); resume.add_argument('--disposition')
    ctx=sub.add_parser('context-disposition'); options(ctx); ctx.add_argument('id'); ctx.add_argument('--reason',required=True); ctx.add_argument('--expected-version',type=int,required=True)
    state=sub.add_parser('state'); options(state); state.add_argument('id'); state.add_argument('--to',choices=('blocked','failed','cancelled'),required=True); state.add_argument('--reason',required=True); state.add_argument('--expected-version',type=int,required=True)
    return p


def execute(a):
    root, gd = repo(a.project)
    if a.command == 'init': return initialize(root, gd)
    store = Store(root); manifest = store.check()
    if a.command == 'validate': return record_service.validate(store, a.record)
    if a.command == 'run':
        if a.action=='start': rec=runs.start(store,a.profile,a.scope,a.baseline,a.objective,a.environment,a.title,load(Path(a.details)) if a.details else None,a.continues)
        elif a.action=='status': return {'domain_result':'ok',**runs.status(store,a.id)}
        elif a.action=='list':
            with lock(store.base/'locks'/'store.lock'):
                items=[r for r in record_service.snapshot(store).values() if r.get('type')=='run' and (not a.scope or r.get('scope_snapshot',{}).get('record_id')==a.scope)]
            return {'domain_result':'ok','runs':sorted(items,key=lambda r:int(r['id'].split('-')[1]))}
        elif a.action=='gate':
            if a.gate_action=='add': rec=runs.add_custom_gate(store,a.id,a.gate,a.depends_on,a.expected_version)
            else:
                details=load(Path(a.file)) if a.file else {}
                fn=runs.set_custom_gate if a.gate.startswith('custom_') else runs.set_gate
                rec=fn(store,a.id,a.gate,a.state,a.reason,a.expected_version,details)
        elif a.action=='audit-inventory': rec=runs.set_inventory(store,a.id,load(Path(a.file)),a.expected_version)
        elif a.action=='audit-area': rec=runs.set_area(store,a.id,a.area,load(Path(a.file)),a.expected_version)
        elif a.action=='checkpoint': rec=runs.checkpoint(store,a.id,load(Path(a.file)),a.expected_version)
        elif a.action=='link': rec=runs.link(store,a.id,a.record,a.expected_version)
        elif a.action=='pause': rec=runs.pause(store,a.id,a.reason,a.expected_version)
        elif a.action=='resume': rec=runs.resume(store,a.id,a.expected_version,a.disposition)
        elif a.action=='context-disposition': rec=runs.context_disposition(store,a.id,a.reason,a.expected_version)
        elif a.action=='state': rec=runs.set_run_state(store,a.id,a.to,a.reason,a.expected_version)
        elif a.action=='complete': rec=runs.complete(store,a.id,load(Path(a.file)),a.expected_version)
        result={'domain_result':'run_completed' if rec['status']=='completed' else 'updated','record_refs':[rec['id']],'record_version':rec['record_version'],'status':rec['status'],'limitations':[runs.NO_FRESHNESS]}
        if rec.get('context_review'): result['context_review']=rec['context_review']
        if rec.get('report'): result['recorded_recommendation']=rec['report']['recorded_recommendation']['value']
        return result
    if a.command == 'status':
        baselines, incomplete = store.baselines(); baseline = baselines[-1]
        from .core import git
        observed = git(root, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', check=False)
        return {'domain_result': 'ok', 'project_id': manifest['project_id'], 'git_root': str(root),
                'schema_version': manifest['schema_version'], 'latest_baseline': baseline['id'],
                'baseline_complete': baseline['capture_complete'], 'limitations': baseline['limitations'],
                'git_status_observed': 'available' if observed.returncode == 0 else 'unavailable',
                'diagnostics': [{'code': 'INCOMPLETE_BASELINE_RECORD', 'severity': 'warning', 'message': f'Unfinished baseline record: {rid}'} for rid in incomplete],
                'temporary_directories': sorted(p.name for p in root.glob('.taf-init-*') if p.is_dir())}
    if a.command == 'baseline':
        fields = baseline_fields(root, a.include)
        with lock(store.base / 'locks' / 'store.lock'):
            rec = store.create('baseline', 'BASE', fields)
        return {'domain_result': 'captured', 'record_refs': [rec['id']], 'baseline_complete': rec['capture_complete'], 'limitations': rec['limitations'],
                'diagnostics': ([{'code': 'EXPLICIT_INCLUDE', 'severity': 'warning', 'message': 'Included path names and digests are stored in the baseline.'}] if a.include else [])}
    if a.action == 'show': return {'domain_result': 'ok', 'record': store.read(a.id)}
    if a.action == 'list':
        with lock(store.base / 'locks' / 'store.lock'):
            items = record_service.snapshot(store).values()
            items = sorted(({'id':x['id'],'type':x['type'],'title':x['title'],'status':x['status'],'record_version':x['record_version']} for x in items if not a.type or x['type']==a.type), key=lambda x:(x['id'].rsplit('-',1)[0],int(x['id'].rsplit('-',1)[1])))
        return {'domain_result': 'ok', 'records': items}
    if a.action == 'add': rec = record_service.add(store, load(Path(a.file)))
    elif a.action == 'transition': rec = record_service.transition(store,a.id,a.to,a.reason,a.expected_version,a.verification,a.replacement)
    else: rec = record_service.update(store,a.id,load(Path(a.file)),a.expected_version)
    response = {'domain_result': 'created' if a.action == 'add' else 'updated', 'record_refs': [rec['id']], 'record_version': rec['record_version']}
    if a.action == 'transition' and a.to == 'verified_fixed':
        response['limitations'] = ['Verified in the recorded context only; evidence freshness is not evaluated.']
    return response


def main():
    p = parser()
    # argparse reports parsing failures on stderr; operational commands emit JSON when requested.
    try:
        a = p.parse_args()
    except ArgumentError as e:
        result = {'command': 'taf', 'execution_status': 'failed', 'domain_result': 'error', 'diagnostics': [{'code': 'INVALID_INPUT', 'severity': 'error', 'message': str(e)}]}
        print(json.dumps(result, indent=None if '--json' in sys.argv else 2))
        return 3
    name = 'taf ' + a.command + ((' ' + a.action) if getattr(a, 'action', None) else '')
    with warnings.catch_warnings(record=True) as observed_warnings:
        warnings.simplefilter('always', RuntimeWarning)
        try:
            result = {'command': name, 'execution_status': 'completed', 'diagnostics': [], **execute(a)}
            code = 1 if a.command == 'validate' and result['domain_result'] == 'invalid' else 0
        except TafError as e:
            result = {'command': name, 'execution_status': 'failed', 'domain_result': 'error',
                      'diagnostics': getattr(e, 'diagnostics', [{'code': e.code, 'severity': 'error', 'message': str(e)}])}
            code = e.exit_code
        except OSError as e:
            result = {'command': name, 'execution_status': 'failed', 'domain_result': 'error',
                      'diagnostics': [{'code': 'IO_ERROR', 'severity': 'error', 'message': str(e)}]}
            code = 4
        result['diagnostics'].extend({'code': 'CLEANUP_INCOMPLETE' if issubclass(w.category, CleanupWarning) else 'DURABILITY_LIMITED', 'severity': 'warning', 'message': str(w.message)} for w in observed_warnings)
    if a.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=True))
    return code

if __name__ == '__main__':
    sys.exit(main())
