"""On-demand, project-local context and acceptance loop for a delivery agent."""
from __future__ import annotations

from collections import Counter
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import stat

from .core import TafError, jsonbytes, lock, no_duplicates, now, write_new
from .delivery_plan import evaluate, require, text, validate
from .delivery_records import read_records
from .intake import cite, looks_sensitive, scan
from .ontology import build_map

OBLIGATIONS = {'accepted_when', 'requires', 'follows_rule', 'blocked_by'}


def register(subs, options):
    p = subs.add_parser('deliver', help='Map a deliverable, resume work and check evidence')
    options(p)
    p.add_argument('goal', help='The requested outcome, quoted as one argument')
    p.add_argument('--plan', type=Path, help='Save agent-authored JSON checks and source links')
    p.add_argument('--check', action='store_true', help='Exit 1 unless all declared checks pass')
    p.add_argument('--full', action='store_true', help='Include the full selected graph, index and saved plan')
    p.add_argument('--source', help='Inspect a specific project-relative source location')
    p.add_argument('--line', type=int, help='1-based locator for --source')
    p.add_argument('--find', help='Rank a fresh, small set of sources for a follow-up question')


def read_json(path, limit=512_000):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'Expected a regular JSON file.')
        raw = f.read(limit + 1)
        require(len(raw) <= limit, 'Delivery state or plan exceeds the size limit.')
        return json.loads(raw.decode('utf8'), object_pairs_hook=no_duplicates)


def workspace(root, goal):
    base = root / '.taf-work'
    job = base / hashlib.sha256(goal.encode()).hexdigest()[:24]
    for path in (base, job):
        path.mkdir(exist_ok=True, mode=0o700)
        require(not path.is_symlink() and path.is_dir(), 'Unsafe delivery directory.')
    ignore = base / '.gitignore'
    if not os.path.lexists(ignore):
        write_new(ignore, b'*\n')
    for name in ('lock', 'state.json', 'context.json'):
        path = job / name
        if os.path.lexists(path):
            require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1,
                    'Unsafe delivery state path.')
    return job


def source_index(root, sources, plan, records, old_pins):
    """Bind selected inputs, recovering exact citations outside the first excerpts."""
    index = {s['path']: s for s in sources}
    versions = {r['id']: r['version'] for r in records}
    pins = {}
    stale = set()
    claims = []
    refs = set()

    def bind(ref, task):
        path, line = ref['path'], ref['line']
        refs.add((path, line))
        require(len(refs) <= 500, 'Use at most 500 distinct source locations per delivery.')
        source = index.get(path)
        try:
            if not source or not any(x['line'] == line for x in source['excerpts']):
                hit = cite(root, path, line)
                if not source:
                    source = {'path': path, 'score': 0, 'excerpts': [], 'sha256': hit['sha256']}
                    index[path] = source
                require(source['sha256'] == hit['sha256'], 'Source changed during intake.')
                source['excerpts'].append({'line': line, 'text': hit['text']})
            value = source['sha256']
        except ValueError as exc:
            if old_pins is None:
                raise ValueError(f'Cannot bind {path} at {line} ({exc}).') from exc
            value = None
        key = 'source/' + path
        pins[key] = value
        if old_pins is not None and (not value or old_pins.get(key) != value):
            stale.add(task)
            return False
        return True

    for task in plan.get('tasks', []):
        for ref in task.get('sources', []):
            bind(ref, task['id'])
        for rid in task.get('records', []):
            key = 'record/' + rid
            pins[key] = versions.get(rid)
            if old_pins is None:
                require(pins[key] is not None, f'Unrecognized or unavailable record {rid}.')
            elif not pins[key] or old_pins.get(key) != pins[key]:
                stale.add(task['id'])
    for claim in plan.get('claims', []):
        if bind(claim, '*'):
            claims.append(claim)
    if '*' in stale:
        stale.update(t['id'] for t in plan['tasks'])
    return list(index.values()), claims, pins, stale


def related_claims(job, sources):
    """Surface earlier interpretations only for identical source bytes in this project.

    Avoid importing decisions, permissions, task outcomes, or stale claims. The
    agent can adopt a relevant proposal by citing it in this delivery's plan.
    """
    digests = {s['path']: s['sha256'] for s in sources}
    proposals = []
    with os.scandir(job.parent) as entries:
        others = [Path(e.path) for e in islice(entries, 128)
                  if e.is_dir(follow_symlinks=False) and e.name != job.name and len(e.name) == 24]
    for other in sorted(others):
        try:
            state = read_json(other / 'state.json', 1_000_000)
            if not isinstance(state, dict) or not isinstance(state.get('pins'), dict):
                continue
            plan = state.get('plan')
            validate(plan)
            for claim in plan.get('claims', []):
                path = claim['path']
                if (path in digests and digests[path] == state['pins'].get('source/' + path)
                        and not looks_sensitive(json.dumps(claim)) and claim not in proposals):
                    proposals.append(claim)
                    if len(proposals) == 40:
                        return proposals
        except (OSError, ValueError, RecursionError):
            continue
    return proposals


def display_labels(graph):
    names = {n['id']: n['label'] for n in graph['nodes']}
    labels = names.copy()
    for edge in graph['edges']:
        if edge['relation'] == 'has_step' and edge['from'] != graph['nodes'][0]['id']:
            labels[edge['to']] = names[edge['from']] + ' / ' + names[edge['to']]
    return labels


def coverage(graph, plan):
    """Tie extracted requirements to a task by citation or require an explained disposition."""
    reasons = {r['conflict']: r['reason'] for r in plan.get('resolutions', [])}
    links = {}
    explicit = {task['id']: set(task.get('covers', [])) for task in plan.get('tasks', [])}
    for task in plan.get('tasks', []):
        for ref in task.get('sources', []):
            links.setdefault((ref['path'], ref['line']), []).append(task['id'])
    names = display_labels(graph)
    missing, decisions, obligations = [], [], []
    for conflict in graph['conflicts']:
        cid = conflict['id']
        decisions.append({'id': cid, 'subject': names[conflict['from']], 'relation': conflict['relation'],
                          'values': [v['label'] for v in conflict['values']], 'reason': reasons.get(cid)})
        if not reasons.get(cid):
            missing.append(cid)
    required = [e for e in graph['edges'] if e['relation'] in OBLIGATIONS]
    counts = Counter((s['path'], s['line']) for edge in required for s in edge['sources'])
    for edge in required:
        token = hashlib.sha256(jsonbytes(edge)).hexdigest()[:20]
        cid = 'basis-' + token
        owners = sorted({task for s in edge['sources'] for task in links.get((s['path'], s['line']), [])
                         if counts[s['path'], s['line']] == 1 or cid in explicit[task]})
        obligations.append({'id': cid, 'subject': names[edge['from']], 'relation': edge['relation'],
                            'value': names[edge['to']], 'tasks': owners, 'reason': reasons.get(cid),
                            'source': {k: edge['sources'][0][k] for k in ('path', 'line')}})
        if not owners and not reasons.get(cid):
            missing.append(cid)
    return decisions, obligations, missing


def compact(graph, sources, legacy, skipped, rows, decisions, obligations):
    names = display_labels(graph)
    facts = []
    rank = {s['path']: i for i, s in enumerate(sources)}
    edges = sorted(graph['edges'], key=lambda e: min(rank[s['path']] for s in e['sources']))
    for edge in edges[:18]:
        location = edge['sources'][0]
        facts.append([names[edge['from']], edge['relation'], names[edge['to']],
                      location['path'], location['line'], edge['methods']])
    return {
        'facts': facts,
        'sources': [{'path': s['path'], 'excerpts': s['excerpts'][:6]} for s in sources[:5]],
        'records': legacy['records'][:5],
        'skipped': dict(Counter(item['reason'] for item in skipped)),
        'conflicts': [d for d in decisions if not d['reason']][:10],
        'unassigned': [o for o in obligations if not o['tasks'] and not o['reason']][:10],
        'tasks': rows[:12],
        'more': any((len(edges) > 18, len(sources) > 5, len(legacy['records']) > 5, len(rows) > 12,
                     len(decisions) > 10, len(obligations) > 10,
                     any(len(s['excerpts']) > 6 for s in sources[:5]))),
    }


def step(root, goal, job, a):
    state_path = job / 'state.json'
    state = read_json(state_path, 1_000_000) if state_path.exists() else {
        'goal': goal, 'revision': 0, 'plan': {}, 'pins': {}
    }
    require(isinstance(state, dict) and state.get('goal') == goal and type(state.get('revision')) is int
            and isinstance(state.get('pins'), dict) and isinstance(state.get('plan'), dict),
            'Invalid delivery state or goal mismatch.')
    plan = state['plan']
    saving = a.plan is not None
    if saving:
        plan = read_json(a.plan)
        validate(plan)
        require(plan['revision'] == state['revision'], 'Plan changed. Reload before saving.')
        require(not looks_sensitive(json.dumps(plan, ensure_ascii=False)), 'Potential credential in plan.')
    elif plan:
        validate(plan)
    inputs = scan(root, goal)
    record_ids = [rid for t in plan.get('tasks', []) for rid in t.get('records', [])]
    legacy = read_records(root, ' '.join([goal, *record_ids]))
    sources, claims, pins, stale = source_index(
        root, inputs['sources'], plan, legacy['records'], None if saving else state['pins'])
    outputs = {c['path'] for t in plan.get('tasks', []) for c in t.get('checks', [])}
    # Checking an existing file must not make its original requirements invisible.
    initial = state.setdefault('initial', [s['path'] for s in sources])
    require(isinstance(initial, list) and all(isinstance(p, str) for p in initial), 'Invalid source inventory.')
    basis = [s for s in sources if s['path'] in initial or s['path'] not in outputs or 'source/' + s['path'] in pins]
    graph = build_map(goal, basis, claims)
    # A disappearing requirement must not unblock a plan by disappearing.
    policy = {ref['path']: ref['sha256'] for edge in graph['edges'] if edge['relation'] in OBLIGATIONS
              for ref in edge['sources']}
    previous = state.setdefault('policy_sources', policy)
    require(isinstance(previous, dict), 'Invalid requirement sources.')
    changed_policy = sorted(path for path, digest in previous.items() if policy.get(path) != digest)
    prior = related_claims(job, basis)
    decisions, obligations, missing = coverage(graph, plan)
    rows = evaluate(root, plan.get('tasks', []), stale)
    last_outputs = state.get('checked_outputs', {})
    require(isinstance(last_outputs, dict), 'Invalid output evidence.')
    observed = {check['path']: check['sha256'] for row in rows for check in row.get('checks', [])
                if check['passed']}
    changed_outputs = sorted(path for path, digest in observed.items()
                             if path in last_outputs and last_outputs[path] != digest)
    valid_ids = {r['id'] for r in decisions + obligations}
    obsolete = [r['conflict'] for r in plan.get('resolutions', []) if r['conflict'] not in valid_ids]
    if saving:
        reviewed = set(plan.pop('reviewed', []))
        changed = sorted(({k.split('/', 1)[1] for k, v in pins.items()
                           if k in state['pins'] and state['pins'][k] != v}
                          | set(changed_policy) | set(changed_outputs)) - reviewed)
        require(not changed, f'Review changed inputs before rebinding. Include these in reviewed: {changed}')
        require(all(cid in valid_ids for task in plan['tasks'] for cid in task.get('covers', [])),
                'A covered requirement changed. Review the current obligations.')
        require(all(r['conflict'] in valid_ids for r in plan.get('resolutions', [])),
                'A resolution is obsolete or unknown. Review the current graph.')
        state = {'goal': goal, 'revision': state['revision'] + 1, 'plan': plan, 'pins': pins, 'initial': initial,
                 'policy_sources': policy}
        changed_policy = []
        changed_outputs = []
        require(len(jsonbytes(state)) <= 1_000_000, 'Saved plan too large.')
    if not plan:
        status = 'needs_plan'
    elif missing or obsolete or stale or changed_policy or changed_outputs or any(r['state'] == 'blocked' for r in rows):
        status = 'blocked'
    elif all(r['state'] == 'passed' for r in rows):
        status = 'checks_passed'
    else:
        status = 'in_progress'
    summary = {
        'domain_result': status, 'goal': goal, 'revision': state['revision'],
        'context': str((job / 'context.json').relative_to(root)),
        'totals': {'sources': len(basis), 'facts': len(graph['edges']), 'records': len(legacy['records']),
                   'unresolved': len(missing), 'tasks': len(rows), 'passed': sum(r['state'] == 'passed' for r in rows)},
        'limited_scan': bool(inputs['truncated'] or legacy['truncated']),
        'next_actions': [r['id'] for r in rows if r['state'] == 'open'],
        'stale_tasks': sorted(stale - {'*'}),
        'changed_requirement_sources': changed_policy,
        'changed_outputs': changed_outputs,
        'obsolete_resolutions': obsolete,
        'blockers': [r['reason'] for r in rows if r['state'] == 'blocked'],
        'scope': 'Selected sources and declared local checks only. Inspect outputs and verify external effects separately.'
    }
    full = dict(summary, observed_at=now(), graph=graph, sources=basis, records=legacy['records'],
                related_proposals=prior, output_paths=sorted(outputs),
                skipped=inputs['skipped'], conflicts=decisions, obligations=obligations, tasks=rows,
                plan=plan, pins=state['pins'])
    record_outputs = a.check and status == 'checks_passed'
    if record_outputs:
        state['checked_outputs'] = observed
    if saving or record_outputs or not state_path.exists():
        require(len(jsonbytes(state)) <= 1_000_000, 'Saved state too large.')
        write_new(state_path, jsonbytes(state))
    write_new(job / 'context.json', jsonbytes(full))
    if a.full:
        return full
    return dict(summary, related_proposals=prior[:5],
                **compact(graph, basis, legacy, inputs['skipped'], rows, decisions, obligations))


def execute(a):
    try:
        root = Path(a.project).resolve(strict=True)
        require(root.is_dir(), 'Choose a project directory.')
        goal = text(a.goal.strip(), 'deliverable')
        require(not looks_sensitive(goal), 'Remove credentials from the requested outcome.')
        if a.find is not None:
            require(not a.plan and not a.check and a.line is None and a.source is None,
                    'Use --find separately from --plan, --check and --source.')
            query = text(a.find, 'search terms')
            require(not looks_sensitive(query), 'Remove credentials from search terms.')
            hits = scan(root, query)
            return {'domain_result': 'source_search', 'limited_scan': hits['truncated'],
                    'sources': hits['sources'] if a.full else hits['sources'][:5],
                    'records': read_records(root, query)['records'][:5]}
        if a.source is not None or a.line is not None:
            require(a.source and a.line and not a.plan and not a.check, 'Use --source and --line together, without --plan or --check.')
            return {'domain_result': 'source_observed', 'citation': cite(root, a.source, a.line)}
        job = workspace(root, goal)
        with lock(job / 'lock'):
            return step(root, goal, job, a)
    except (ValueError, RecursionError) as exc:
        raise TafError('DELIVERY_INPUT', str(exc), 3) from exc
