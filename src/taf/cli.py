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
from . import assertions, graph, coverage, assessment_cli, delivery


class ArgumentError(Exception):
    pass

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)

def parser():
    p = JsonArgumentParser(prog='taf', description='TAF Core')
    from . import __version__
    p.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    subs = p.add_subparsers(dest='command', required=True)
    def options(q, inherit=False):
        q.add_argument('--project', default=argparse.SUPPRESS if inherit else '.')
        q.add_argument('--json', action='store_true', default=argparse.SUPPRESS if inherit else False)
    assessment_cli.register(subs, options)
    delivery.register(subs, options)
    i = subs.add_parser('init'); options(i)
    s = subs.add_parser('status'); options(s)
    b = subs.add_parser('baseline'); bs = b.add_subparsers(dest='action', required=True)
    c = bs.add_parser('capture'); options(c); c.add_argument('--include', action='append', default=[])
    c.add_argument('--with-impact', action='store_true')
    r = subs.add_parser('record'); rs = r.add_subparsers(dest='action', required=True)
    show = rs.add_parser('show'); options(show); show.add_argument('id')
    update = rs.add_parser('update'); options(update); update.add_argument('id'); update.add_argument('--file', required=True); update.add_argument('--expected-version', required=True, type=int)
    add = rs.add_parser('add'); options(add); add.add_argument('--file', required=True)
    listing = rs.add_parser('list'); options(listing); listing.add_argument('--type', choices=sorted(PREFIX))
    trans = rs.add_parser('transition'); options(trans); trans.add_argument('id'); trans.add_argument('--to', required=True); trans.add_argument('--reason', required=True); trans.add_argument('--expected-version', required=True, type=int); trans.add_argument('--verification'); trans.add_argument('--replacement')
    validate = subs.add_parser('validate'); options(validate); validate.add_argument('--record')
    validate.add_argument('--freshness',action='store_true')
    run = subs.add_parser('run'); sub = run.add_subparsers(dest='action', required=True)
    start = sub.add_parser('start'); options(start); start.add_argument('--profile',required=True,choices=sorted(runs.PROFILES)); start.add_argument('--scope',required=True); start.add_argument('--baseline',required=True); start.add_argument('--objective',required=True); start.add_argument('--environment',required=True); start.add_argument('--title'); start.add_argument('--details'); start.add_argument('--continues')
    start.add_argument('--impact'); start.add_argument('--plan-digest')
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
    def view_options(q, inherit=False):
        options(q, inherit)
        q.add_argument('--run', default=argparse.SUPPRESS if inherit else None)
        q.add_argument('--historical', action='store_true', default=argparse.SUPPRESS if inherit else False)

    trace = subs.add_parser('trace', help='Trace explicit relationships between record revisions')
    view_options(trace)
    trace.add_argument('id')
    trace.add_argument('--direction', choices=('outgoing','incoming','both'), default='both')
    trace.add_argument('--depth', type=int, help='Maximum hops (default 1, or 64 with --to)')
    trace.add_argument('--max-nodes', type=int, default=500)
    trace.add_argument('--max-edges', type=int, default=1000)
    trace.add_argument('--to')

    def coverage_options(q, required):
        view_options(q, inherit=required)
        q.add_argument('--scope', required=required)
        q.add_argument('--environment', required=required)
        q.add_argument('--baseline', default=argparse.SUPPRESS if required else None)
        q.add_argument('--policy', default=argparse.SUPPRESS if required else coverage.POLICY)
        q.add_argument('--freshness',action='store_true',default=argparse.SUPPRESS if required else False)
        q.add_argument('--configuration',default=argparse.SUPPRESS if required else None)

    cov = subs.add_parser('coverage', help='Report use-case coverage for a scope and environment')
    coverage_options(cov, False)
    cs = cov.add_subparsers(dest='coverage_action')
    explain = cs.add_parser('explain', help='Explain one use case and its source records')
    coverage_options(explain, True)
    explain.add_argument('--use-case', required=True)
    assertion = cs.add_parser('assertion', help='Record scoped operator declarations')
    ass = assertion.add_subparsers(dest='assertion_action', required=True)
    addassert = ass.add_parser('add')
    options(addassert, inherit=True)
    addassert.add_argument('--file', required=True)
    return p


def execute(a):
    if a.command == 'deliver':
        return delivery.execute(a)
    if a.command=='schema':
        from .schema import record_schema
        return {'domain_result':'ok','schema':record_schema()}
    root, gd = repo(a.project)
    if a.command == 'init': return initialize(root, gd)
    store = Store(root)
    if a.command in assessment_cli.COMMANDS:
        return assessment_cli.execute(a,store)
    if a.command in ('trace', 'coverage'):
        if getattr(a, 'coverage_action', None) == 'assertion':
            store.check()
            rec = assertions.add(store, load(Path(a.file)))
            return {'domain_result':'created','record_refs':[rec['id']],'record_version':rec['record_version']}
        if bool(a.run) != a.historical:
            raise TafError('INVALID_INPUT', 'Specify --run and --historical together.', 3)
        if a.command == 'coverage' and (not a.scope or not a.environment):
            raise TafError('INVALID_INPUT', 'Scope and environment are required.', 3)
        snap = graph.capture_snapshot(store, a.run)
        if a.command == 'trace':
            depth = a.depth if a.depth is not None else (64 if a.to else 1)
            return graph.traverse(snap, a.id, a.direction, depth, a.max_nodes, a.max_edges, a.to)
        view = coverage.coverage(snap, a.scope, a.environment, a.baseline, a.policy, getattr(a,'use_case',None))
        return assessment_cli.extend_coverage(store,snap,view,a) if a.freshness else view
    manifest = store.check()
    if a.command == 'validate':
        return record_service.validate(store,a.record,freshness=a.freshness)
    if a.command == 'run':
        if a.action=='start': rec=runs.start(store,a.profile,a.scope,a.baseline,a.objective,a.environment,a.title,load(Path(a.details)) if a.details else None,a.continues,a.impact,a.plan_digest)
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
        fields = baseline_fields(root, a.include, a.with_impact)
        with lock(store.base / 'locks' / 'store.lock'):
            if a.with_impact:
                from .assessment import MODEL_TYPES, vector
                fields['model_refs']=vector(record_service.snapshot(store),MODEL_TYPES)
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


def format_graph_result(result):
    def label(ref):
        return f"{ref['record_id']}@{ref['record_version']}" if ref else "unspecified"

    def relationship(e):
        target = e['target']
        if not target:
            version = f"@{e['target_version']}" if e.get('target_version') else ""
            target = f"{e['target_id']}{version} ({e['resolution']})"
        basis = f"{e['source']}.{e['source_field']}"
        if e.get('one_sided'):
            basis += ", one-sided"
        if e.get('traversal_direction') == 'reverse':
            return f"  {target} ← {e['relation']} ← {e['source']}  [{basis}, reverse]"
        return f"  {e['source']} → {e['relation']} → {target}  [{basis}, forward]"

    def check_line(check):
        evidence = ', '.join(ev['record'] or f"{ev['target_id']} ({ev['resolution']})" for ev in check['evidence'])
        older = ', '.join(str(e['target'] or e['target_id']) for e in check['supersedes'])
        return (f"    {check['record']}  {check['result']} recorded  {check['target_level']}  "
                f"context={check['context_match']}  evidence={evidence or 'none'}"
                + (f"  supersedes {older}" if older else ''))

    snap = result['snapshot']
    lines = [f"Snapshot  {snap['mode']}  {snap['run_id'] or ''}  {snap['captured_at']}"]
    if result['domain_result'] == 'trace_reported':
        lines.append('Trace  ' + result['root'])
        if result['paths'] is None:
            lines.extend(relationship(e) for e in result['edges'])
        elif not result['paths']:
            lines.append(f"No path found to {result['target']} ({result['target_resolution']}) within the selected limits.")
        else:
            for i, path in enumerate(result['paths'], 1):
                lines.append(f"Path {i}")
                lines.extend(relationship(e) for e in path)
        if result['revisited_nodes']:
            lines.append('Revisited  ' + ', '.join(result['revisited_nodes']))
    else:
        ctx = result['target_context']
        lines.append(f"Coverage  {label(result['scope'])}  {ctx['environment']}  {label(ctx['baseline'])}  {result['policy']}")
        for u in result['use_cases']:
            if 'record' not in u:
                lines.append(f"  {u['use_case_id']}  {u['resolution']}")
                continue
            lines.append(f"  {u['record']}  {u['title']}  {u['status']}")
            dimensions = [u[k] for k in ('definition','capability_coverage','verification_coverage','recovery')]
            for d in dimensions:
                lines.append(f"    {d['policy_rule']}  {d['state']}  [{', '.join(d['source_refs'])}]")
                if result.get('command') == 'taf coverage explain':
                    lines.append('      ' + d['explanation'])
            for c in u['capabilities']:
                lines.append(f"    {c['record']}  {c['state']}  implementation={c['implementation']}  "
                             f"assets={', '.join(c['assets']) or 'none'}  {c['reason'] or ''}".rstrip())
                if result.get('command') == 'taf coverage explain':
                    lines.append('      ' + c['implementation_coverage']['explanation'])
                    lines.extend(relationship(e) for e in c['asset_connections'])
            if result.get('command') == 'taf coverage explain':
                lines.extend(relationship(e) for e in u['requirement_connections'])
                lines.extend(relationship(e) for e in u['capability_coverage']['connections'])
            for ck in u['one_sided_capabilities']:
                lines.append(f"    {ck}  one-sided use_case_refs")
            for row in u['findings'] + u['changes']:
                lines.append(f"    {row['record']}  {row['status']}")
            for check in u['verifications']:
                lines.append(check_line(check))
                if isinstance(check['freshness'],list):
                    lines.extend(f"      {d['target_ref']['record_id']}  {d['state']}" for d in check['freshness'])
                if result.get('command') == 'taf coverage explain':
                    lines.extend(relationship(e) for e in check['targets'])
                    lines.append('      ' + check['evidence_coverage']['explanation'])
            for check in u['recovery']['verifications']:
                lines.append(f"    {check['assertion']}  {check['declaration_reason']}")
                lines.append(check_line(check) if check['verification'] else f"    {label(check['reference'])}  {check['resolution']}")
            for category, detail in u['categories'].items():
                lines.append(f"    {category}  {detail['state']}  {', '.join(detail['active_assets'])}".rstrip())
                for a in detail['assertions']:
                    lines.append(f"      {a['record']}  {a['value']}  {a['reason']}")
        lines.extend(relationship(e) for e in result['unresolved_edges'])
    if result.get('truncated'):
        lines.append('Truncated  ' + ', '.join(result['truncation_reasons']))
    for d in result['diagnostics']:
        lines.append(f"{d['severity'].upper()}  {d['code']}  {d.get('record_id','')}  {d.get('field','')}  {d['message']}")
    lines.extend(result['limitations'])
    return '\n'.join(lines)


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
    if a.command == 'coverage' and a.coverage_action:
        name += ' ' + a.coverage_action + (' add' if a.coverage_action == 'assertion' else '')
    with warnings.catch_warnings(record=True) as observed_warnings:
        warnings.simplefilter('always', RuntimeWarning)
        try:
            result = {'command': name, 'execution_status': 'completed', 'diagnostics': [], **execute(a)}
            invalid = a.command == 'validate' and result['domain_result'] == 'invalid'
            model_error = a.command in ({'trace','coverage'} | assessment_cli.COMMANDS) and any(
                d.get('severity') == 'error' for d in result['diagnostics'])
            code = 1 if invalid or model_error or result['domain_result']=='no_go' else 0
            if a.command == 'deliver' and a.check and result['domain_result'] != 'checks_passed':
                code = 1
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
    elif a.command in assessment_cli.COMMANDS and any(field in result for field in ('impact','plan','checks','assessment')):
        print(assessment_cli.format_result(result))
    elif a.command in ('trace','coverage') and result.get('domain_result') in ('trace_reported','coverage_reported'):
        print(format_graph_result(result))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=True))
    return code

if __name__ == '__main__':
    sys.exit(main())
