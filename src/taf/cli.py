import argparse
import json
import os
from pathlib import Path
import sys
import warnings
from .core import CleanupWarning, Store, TafError, baseline_fields, initialize, load, lock, repo


class ArgumentError(Exception):
    pass

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)

def parser():
    p = JsonArgumentParser(prog='taf', description='TAF Core increment 1')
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
    return p


def execute(a):
    root, gd = repo(a.project)
    if a.command == 'init': return initialize(root, gd)
    store = Store(root); manifest = store.check()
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
    value = load(Path(a.file))
    rec = store.update(a.id, value, a.expected_version)
    return {'domain_result': 'updated', 'record_refs': [rec['id']], 'record_version': rec['record_version']}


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
            code = 0
        except TafError as e:
            result = {'command': name, 'execution_status': 'failed', 'domain_result': 'error',
                      'diagnostics': [{'code': e.code, 'severity': 'error', 'message': str(e)}]}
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
