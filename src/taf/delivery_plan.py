"""Validate a host-authored delivery plan and check its local evidence.

Plans are data. They never supply executable code, arbitrary commands or permission.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat

from .core import entry


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value, name, limit=2000):
    require(isinstance(value, str) and value.strip() and len(value) <= limit
            and '\0' not in value, f'Expected nonempty {name} (max {limit} characters).')
    return value


def relative(value):
    path = text(value, 'relative path', 1024)
    require(not any(p in ('.', '..', '') or p.startswith('.') for p in path.split('/'))
            and '\\' not in path and not Path(path).is_absolute(),
            'Use project-relative paths outside hidden directories.')
    return path


def items(value, limit=100):
    require(isinstance(value, list) and len(value) <= limit, f'Expected an array of at most {limit} entries.')
    return value


def fields(obj, allowed, required=()):
    require(isinstance(obj, dict) and not set(obj).difference(allowed)
            and set(required) <= obj.keys(), f'Expected fields from {sorted(allowed)}, required {sorted(required)}.')


def validate(plan):
    fields(plan, ('revision', 'tasks', 'claims', 'resolutions', 'reviewed'), ('revision', 'tasks'))
    for ref in items(plan.get('reviewed', []), 550):
        text(ref, 'reviewed path or record ID')
    require(type(plan['revision']) is int and plan['revision'] >= 0, 'Use the revision from the latest delivery view.')
    items(plan.get('claims', []), 500)
    for claim in plan.get('claims', []):
        keys = ('subject', 'subject_type', 'relation', 'object', 'object_type', 'path', 'line')
        fields(claim, keys, keys)
        relative(claim['path'])
        require(type(claim['line']) is int and claim['line'] > 0, 'Claims need a positive source line.')
    ids = set()
    for resolution in items(plan.get('resolutions', []), 500):
        fields(resolution, ('conflict', 'reason'), ('conflict', 'reason'))
        cid = text(resolution['conflict'], 'conflict ID')
        require(cid not in ids, 'Duplicate conflict resolution.')
        ids.add(cid)
        text(resolution['reason'], 'resolution basis')
    seen = set()
    for task in items(plan['tasks']):
        fields(task, ('id', 'action', 'acceptance', 'needs', 'sources', 'records', 'blocker', 'checks', 'covers'),
               ('id', 'action', 'acceptance'))
        key = text(task['id'], 'task ID', 64)
        require(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', key) and key not in seen,
                'Task IDs must be distinct words using letters, digits, hyphens or underscores.')
        text(task['action'], 'action')
        text(task['acceptance'], 'acceptance criteria')
        for dep in items(task.get('needs', [])):
            require(text(dep, 'task ID') in seen, 'Dependencies must refer to earlier tasks.')
        for ref in items(task.get('sources', [])):
            fields(ref, ('path', 'line'), ('path', 'line'))
            relative(ref['path'])
            require(type(ref['line']) is int and ref['line'] > 0, 'Use positive source line numbers.')
        for rid in items(task.get('records', [])):
            text(rid, 'TAF record ID', 64)
        for cid in items(task.get('covers', [])):
            text(cid, 'requirement ID', 64)
        if 'blocker' in task:
            text(task['blocker'], 'blocker')
        checks = items(task.get('checks', []))
        require(checks or task.get('blocker'), 'Each task needs evidence checks or a specific blocker.')
        for check in checks:
            fields(check, ('path', 'contains', 'sha256', 'observation'), ('path',))
            relative(check['path'])
            if 'contains' in check:
                require(set(check) == {'path', 'contains'} and items(check['contains'], 50),
                        'Use a nonempty contains list or a SHA-256 review.')
                for fragment in check['contains']:
                    text(fragment, 'required text')
            else:
                require(re.fullmatch('[0-9a-f]{64}', text(check.get('sha256'), 'SHA-256')),
                        'Expected 64 lowercase hexadecimal digits.')
                text(check.get('observation'), 'review observation')
        seen.add(key)
    require(seen, 'State the actions required to produce the deliverable.')


def read_text(root, path):
    """Read a small output through a chain of non-following directory descriptors."""
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        *parents, name = Path(path).parts
        for folder in parents:
            child = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as f:
            require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'Expected a regular file.')
            data = f.read(4_000_001)
            require(len(data) <= 4_000_000 and b'\0' not in data, 'Use a reviewed digest for binary or large artifacts.')
            return data.decode('utf8'), hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def check_file(root, rule):
    path = relative(rule['path'])
    result = {'path': path, 'passed': False}
    try:
        if 'contains' in rule:
            body, digest = read_text(root, path)
            result.update(method='text', sha256=digest)
            missing = [s for s in rule['contains'] if s not in body]
            require(not missing, f'{len(missing)} required text fragment(s) missing.')
        else:
            observed = entry(root, os.fsencode(path))
            require(observed['kind'] == 'regular_file', 'Expected an accessible local artifact.')
            digest = observed['digest'].removeprefix('sha256:')
            result.update(method='reported_review', sha256=digest, observation=rule['observation'])
            require(digest != hashlib.sha256(b'').hexdigest(), 'Empty artifact.')
            require(digest == rule['sha256'], 'Review is stale. Reinspect the current artifact.')
        result['passed'] = True
    except (OSError, ValueError) as exc:
        result['reason'] = str(exc)
    return result


def evaluate(root, tasks, stale):
    """Return a dependency-ordered view. Never execute a task or trust a task status."""
    rows, done = [], set()
    for task in tasks:
        waiting = [dep for dep in task.get('needs', []) if dep not in done]
        row = {k: task[k] for k in ('id', 'action', 'acceptance')}
        if 'blocker' in task:
            row.update(state='blocked', reason=task['blocker'])
        elif waiting:
            row.update(state='waiting', needs=waiting)
        elif task['id'] in stale:
            row.update(state='stale', reason='Revisit changed sources or records and update the plan.')
        else:
            checks = [check_file(root, rule) for rule in task['checks']]
            passed = all(c['passed'] for c in checks)
            row.update(state='passed' if passed else 'open', checks=checks)
            if passed:
                done.add(task['id'])
        rows.append(row)
    return rows
