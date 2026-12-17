"""Read-only, bounded context from TAF v0.1. No claim here proves completion.

Use the existing graph's typed edges, but read individual HEADs with protected
directory descriptors. Never follow a stored path, URI, command or older pin.
"""
from contextlib import contextmanager
from itertools import islice
import json
import os
from pathlib import Path
import re

from . import graph
from .core import no_duplicates
from .intake import looks_sensitive, read_regular
from .model import PREFIX, STATUS


_LIMIT = 20
_DETAIL = {
    'requirement': ('statement', 'acceptance_criteria'),
    'use_case': ('goal', 'acceptance_criteria'),
    'scope': ('objective',), 'project': ('purpose',),
    'finding': ('severity', 'observation', 'expected_behavior'),
    'capability': ('purpose', 'gap_reason'), 'asset': ('purpose',),
    'decision': ('selected_option', 'rationale'), 'change': ('summary',),
    'verification': ('result', 'claim'), 'evidence': ('description',),
    'run': ('objective',),
}


@contextmanager
def _directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _project(rec, kind, rid, version):
    if (not isinstance(rec, dict) or rec.get('id') != rid or rec.get('type') != kind
            or type(rec.get('record_version')) is not int or rec['record_version'] != version
            or not isinstance(rec.get('status'), str) or rec['status'] not in STATUS[kind]
            or not isinstance(rec.get('title'), str) or not rec['title'].strip()):
        raise ValueError('invalid record')
    parts = []
    for field in _DETAIL.get(kind, ()):
        value = rec.get(field)
        if field == 'acceptance_criteria' and isinstance(value, list):
            value = ' / '.join(x for x in value if isinstance(x, str))
        if isinstance(value, str) and value.strip():
            parts.append(field.replace('_', ' ') + ': ' + value)
    # Screen before normalizing whitespace so tab-delimited credentials survive
    # long enough to be detected. Only approved prose fields can leave the store.
    raw = ' | '.join(parts)
    title, detail = ' '.join(rec['title'].split()), ' '.join(raw.split())
    if not title.isprintable() or not detail.isprintable() or looks_sensitive(rec['title'] + '\n' + raw):
        raise ValueError('unsafe text')
    return {'id': rid, 'type': kind, 'version': version, 'status': rec['status'],
            'title': title, 'detail': detail, 'refs': []}


def _heads(records):
    nodes, rows = {}, {}
    truncated = False
    remaining, budget = 2048, 8 * 1024 * 1024
    for kind in dict.fromkeys((*_DETAIL, *PREFIX)):
        try:
            with _directory(kind, records) as fd, os.scandir(fd) as entries:
                names = [e.name for e in islice(entries, remaining + 1)]
                if len(names) > remaining:
                    names, truncated = names[:remaining], True
                remaining -= len(names)
                for rid in sorted(names, key=graph.sort_id):
                    if not re.fullmatch(PREFIX[kind] + r'-[0-9]{3,18}', rid):
                        continue
                    try:
                        head = read_regular(fd, f'{rid}/HEAD')
                        budget -= len(head)
                        if budget < 0:
                            return nodes, rows, True
                        if not re.fullmatch(rb'[1-9][0-9]{0,17}\n', head):
                            raise ValueError('invalid HEAD')
                        version = int(head)
                        data = read_regular(fd, f'{rid}/revisions/{version:06d}.json')
                        budget -= len(data)
                        if budget < 0:
                            return nodes, rows, True
                        rec = json.loads(data.decode('utf8'), object_pairs_hook=no_duplicates)
                        rows[rid] = _project(rec, kind, rid, version)
                        nodes[graph.key(rec)] = rec
                    except (OSError, ValueError, RecursionError):
                        truncated = True
        except FileNotFoundError:
            continue  # Unused record types have no directory.
        except OSError:
            truncated = True
    return nodes, rows, truncated


def _terms(text):
    return set(re.findall(r'[^\W_]+(?:-\d+)?', text.casefold())) - {
        'the', 'and', 'for', 'a', 'finish', 'complete', 'deliver', 'prepare', 'create', 'to'}


def _rank(nodes, rows, truncated, goal):
    terms = _terms(goal)
    scores = {rid: (1000 * (rid.casefold() in terms)
                    + 3 * len(_terms(row['title']) & terms) + len(_terms(row['detail']) & terms))
              for rid, row in rows.items()}
    snap = {'nodes': nodes, 'diagnostics': [], 'mode': 'current_record_heads',
            'versions': {r['id']: [k] for k, r in nodes.items()}}
    related = set()
    for edge in graph.build_graph(snap):
        if not edge['target']:
            truncated = True  # Never redirect a historical pin to a different HEAD.
            continue
        src, dst = nodes[edge['source']]['id'], nodes[edge['target']]['id']
        if scores[src] or scores[dst]:
            related.update((src, dst))
        refs = rows[src]['refs']
        if dst not in refs:
            if len(refs) < 16:
                refs.append(dst)
            else:
                truncated = True

    def priority(rid):
        inactive = rows[rid]['status'] in {'retired', 'superseded', 'withdrawn', 'abandoned'}
        return -scores[rid], rid not in related, inactive

    selected = [rows[rid] for rid in sorted(rows, key=priority)[:_LIMIT]]
    for row in selected:
        for field, limit in (('title', 120), ('detail', 320)):
            if len(row[field]) > limit:
                row[field] = row[field][:limit - 1] + '…'
                truncated = True
    return {'records': selected, 'truncated': truncated or len(rows) > _LIMIT}


def read_records(root: Path, goal: str) -> dict:
    """Return best-effort current record context. Missing stores are normal."""
    try:
        with _directory(root) as project:
            try:
                os.stat('.taf', dir_fd=project, follow_symlinks=False)
            except FileNotFoundError:
                return {'records': [], 'truncated': False}
            with _directory('.taf', project) as store:
                manifest = json.loads(read_regular(store, 'manifest.json'), object_pairs_hook=no_duplicates)
                if (not isinstance(manifest, dict) or manifest.get('schema_version') != '1.0'
                        or manifest.get('storage_format') != 'json' or manifest.get('project_id') != 'PRJ-001'):
                    raise ValueError('invalid manifest')
                with _directory('records', store) as records:
                    return _rank(*_heads(records), goal)
    except (OSError, ValueError, RecursionError):
        return {'records': [], 'truncated': True}
