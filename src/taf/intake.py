"""Bounded local evidence selection. Treat every returned string as untrusted data.

Source locators are 1-based physical lines for plain text and delimited records,
record ordinals for JSON, paragraph numbers for Word, and workbook-wide nonempty
row ordinals for Excel. These are observations, never business assertions.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib

MAX_FILE = 1024 * 1024
MAX_TOTAL = 24 * MAX_FILE
MAX_FILES = 500
MAX_ENTRIES = 8192
MAX_DEPTH = 24
MAX_EXCERPTS = 12
WIDTH = 320
_TEXT = set("""
md mdx txt rst adoc markdown csv tsv json jsonl ndjson toml yaml yml xml html
ini cfg sql py js ts tsx jsx java go rs sh rb php swift kt c h cc cpp hpp cs
css vue svelte scala r feature properties graphql tf docx xlsx
""".split())
_GENERATED = set("""
node_modules bower_components vendor build dist out target coverage __pycache__
venv site-packages generated cache
""".split())
_PRIVATE = re.compile(
    r'(^|[._ -])(credentials?|secrets?|passwords?|passwds?|tokens?|private[ _-]?keys?|'
    r'api[ _-]?keys?|id_rsa|id_ed25519|service[ _-]?account|env|keys?|auth|'
    r'kubeconfig|keychain|keystore|oauth|cookies?)([._ -]|$)', re.I)
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
# Conservative screening, not a general-purpose DLP system. Reject the entire
# file so CSV headers and values cannot leak via different excerpts.
_SECRET = re.compile(
    r'-----BEGIN [^-]{0,40}PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}|'
    r'\b(?:eyJ[\w-]{8,}\.[\w-]{10,}\.[\w-]{8,}|AIza[\w-]{30,}|(?:sk|rk)_live_[\w-]+)|'
    r'(?:gh[pousr]_|github_pat_|sk-(?:proj-)?|xox[baprs]-)[\w-]{16,}|'
    r'\bBearer\s+[\w.-]{8,}|://[^\s/:]+:[^\s/]+@|'
    r'(?:\b|_)(?:password|passwd|credential|(?:access|auth|refresh|api)[_ -]?token|token|'
    r'(?:client[_ -]?)?secret(?:[_ -]?access)?(?:[_ -]?key)?|api[_ -]?key|private[_ -]?key)'
    r'\b["\']?\s*(?:[:=,;\t]|\bis\b)', re.I)
_FACT = re.compile(
    r'^#{1,6} |\[[ xX]\]|\b(owner|accountable|client|customer|team|onboard\w*|goal|'
    r'acceptance|process|system|workflow|requires?|policy|rule|due|deadline|task|'
    r'blocked|depends|must|decision|status|deliverable|done)\b', re.I)
_STOP = {'and', 'for', 'the', 'this', 'that', 'from', 'with', 'complete', 'finish',
         'deliver', 'prepare', 'create', 'our', 'your', 'please', 'into', 'all'}


def looks_sensitive(text: str) -> bool:
    """Heuristic guard only. Do not submit private material without review."""
    return bool(_SECRET.search(text))


def _reason(name: str) -> str | None:
    if not name.isprintable() or '\\' in name or looks_sensitive(name):
        return 'unsafe_path'
    if name.startswith('.'):
        return 'hidden'
    if name.casefold() in _GENERATED or name.endswith(('.min.js', '.min.css', '-lock.json')):
        return 'generated'
    if _PRIVATE.search(name) or name.lower().endswith(('.pem', '.key', '.p12', '.pfx')):
        return 'sensitive_path'
    return None


def _supported(name):
    return name.lower().rsplit('.', 1)[-1] in _TEXT or name.lower() in {
        'readme', 'makefile', 'dockerfile', 'license', 'changelog'}


def _ignored(root, paths):
    """Do not use Git to enumerate or read files. Fail closed inside Git."""
    if not paths or not any(os.path.lexists(d / '.git') for d in (root, *root.parents)):
        return set()
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        result = subprocess.run(
            ['git', '-C', os.fspath(root), '-c', 'core.fsmonitor=false',
             '-c', 'core.hooksPath=/dev/null', 'check-ignore', '--no-index', '--stdin', '-z'],
            input=b''.join(os.fsencode(p) + b'\0' for p in paths),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('ignore_check_failed') from None
    if result.returncode not in (0, 1):
        raise ValueError('ignore_check_failed')
    return {os.fsdecode(p) for p in result.stdout.split(b'\0') if p}


_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _subdir(fd, name):
    child = os.open(name, _DIR, dir_fd=fd)
    try:
        os.stat('.git', dir_fd=child, follow_symlinks=False)
    except FileNotFoundError:
        return child
    except OSError:
        os.close(child)
        raise
    os.close(child)
    raise ValueError('nested_repository')


def _inventory(fd, prefix, paths, report, remaining):
    # Bound the list before sorting, even in a directory with millions of names.
    names = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if remaining[0] <= 0:
                report(prefix or '.', 'entry_limit')
                return
            remaining[0] -= 1
            names.append(entry.name)
    for name in sorted(names):
        path = f'{prefix}/{name}' if prefix else name
        reason = _reason(name)
        if reason:
            report(path if reason != 'unsafe_path' else '<unsafe path>', reason)
            continue
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if path.count('/') + 1 >= MAX_DEPTH:
                    report(path, 'depth_limit')
                    continue
                child = _subdir(fd, name)
                try:
                    _inventory(child, path, paths, report, remaining)
                finally:
                    os.close(child)
            elif stat.S_ISLNK(info.st_mode):
                report(path, 'symlink')
            elif not stat.S_ISREG(info.st_mode):
                report(path, 'not_regular')
            elif not _supported(name):
                report(path, 'unsupported')
            elif info.st_size > MAX_FILE:
                report(path, 'oversize')
            else:
                paths.append((path, info.st_size))
        except ValueError as exc:
            report(path, str(exc))
        except OSError:
            report(path, 'unreadable')


def read_regular(fd, path):
    """Read a bounded regular file relative to an open, trusted directory."""
    if any(p in ('', '.', '..') for p in path.split('/')):
        raise ValueError('unsafe_path')
    parent = os.dup(fd)
    try:
        *folders, name = path.split('/')
        for part in folders:
            child = _subdir(parent, part)
            os.close(parent)
            parent = child
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('unsafe_file')
        if info.st_size > MAX_FILE:
            raise ValueError('oversize')
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                               dir_fd=parent), 'rb') as stream:
            data = stream.read(MAX_FILE + 1)
            end = os.fstat(stream.fileno())
            if (not os.path.samestat(info, end) or info.st_ctime_ns != end.st_ctime_ns
                    or info.st_size != len(data)):
                raise ValueError('file_changed')
            return data
    finally:
        os.close(parent)


def _pair(headers, values):
    return ' | '.join(f'{headers.get(k) or k}: {v}' for k, v in values.items() if v.strip())


def _office(data, kind):
    """Read selected XML parts in memory. Never extract, resolve links or evaluate formulas."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        parts = z.infolist()
        if (len(parts) > 512 or len({p.filename for p in parts}) != len(parts)
                or sum(p.file_size for p in parts) > 4 * MAX_FILE
                or any(p.compress_type not in (0, 8) or p.flag_bits & 1 for p in parts)):
            raise ValueError('office_limit')

        def xml(member):
            raw = z.read(member)
            if b'\0' in raw or re.search(b'<!DOCTYPE|<!ENTITY', raw, re.I):
                raise ValueError('unsafe_xml')
            return ET.fromstring(raw.decode('utf-8-sig'))

        def strings(node):
            return ''.join(t.text or '' for t in node.iterfind('.//{*}t'))

        if kind == 'docx':
            doc = xml('word/document.xml')
            if doc.find('.//{*}vanish') is not None:
                raise ValueError('office_hidden')
            for i, p in enumerate(doc.iterfind('.//{*}p'), 1):
                yield i, strings(p)
            return

        if 'xl/workbook.xml' in z.namelist():
            for sheet in xml('xl/workbook.xml').iterfind('.//{*}sheet'):
                if sheet.get('state', 'visible') != 'visible':
                    raise ValueError('office_hidden')
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            shared = [strings(s) for s in xml('xl/sharedStrings.xml').findall('{*}si')]
        number, size = 0, 0
        for member in sorted(z.namelist()):
            match = re.fullmatch(r'xl/worksheets/sheet(\d+)\.xml', member)
            if not match:
                continue
            headers = None
            sheet = xml(member)
            if any(node.get('hidden', '0').lower() not in ('0', 'false') for node in sheet.iter()):
                raise ValueError('office_hidden')
            for idx, row in enumerate(sheet.iterfind('.//{*}row'), 1):
                values = {}
                for pos, cell in enumerate(row.findall('{*}c'), 1):
                    col = cell.get('r', str(pos)).rstrip('0123456789') or str(pos)
                    value = cell.findtext('{*}v', '') or ''
                    if cell.get('t') == 's':
                        if not value.isdecimal():
                            raise ValueError('malformed')
                        value = shared[int(value)]
                    elif cell.get('t') == 'inlineStr':
                        value = strings(cell)
                    size += len(value) + (len(headers.get(col, '')) if headers else 0)
                    if size > 4 * MAX_FILE:
                        raise ValueError('office_limit')
                    values[col] = value
                if not any(values.values()):
                    continue
                number += 1
                if headers is None:
                    headers = values
                    text = ' | '.join(values.values())
                else:
                    text = _pair(headers, values)
                yield number, f"Sheet {match[1]} row {row.get('r', idx)} | {text}"


def _records(data, suffix):
    if suffix in ('docx', 'xlsx'):
        yield from _office(data, suffix)
        return
    text = data.decode('utf-8-sig')
    if _CONTROL.search(text):
        raise ValueError('binary')
    if looks_sensitive(text):
        raise ValueError('possible_secret')
    if suffix in ('csv', 'tsv'):
        rows = csv.reader(io.StringIO(text, newline=''), delimiter='\t' if suffix == 'tsv' else ',')
        headers = None
        size = 0
        while True:
            line = rows.line_num + 1
            row = next(rows, None)
            if row is None:
                break
            if not any(row):
                continue
            if headers is None:
                headers = dict(enumerate(row, 1))
                yield line, ' | '.join(row)
            else:
                rendered = _pair(headers, dict(enumerate(row, 1)))
                size += len(rendered)
                if size > 4 * MAX_FILE:
                    raise ValueError('record_limit')
                yield line, rendered
    elif suffix == 'json':
        def render(v):
            return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        value = json.loads(text)
        for i, record in enumerate(value if isinstance(value, list) else [value], 1):
            yield i, (_pair({}, {k: render(v) for k, v in record.items()})
                      if isinstance(record, dict) else render(record))
    else:
        yield from enumerate(io.StringIO(text, newline=None), 1)


def _words(value):
    return {w for w in re.findall(r'[^\W_]+', value.casefold()) if len(w) > 2} - _STOP


def _select(fd, path, terms, wanted=None):
    data = read_regular(fd, path)
    excerpts = []
    hits = set()
    best = 0
    try:
        for line, raw in _records(data, path.rsplit('.', 1)[-1].lower()):
            if _CONTROL.search(raw):
                raise ValueError('binary')
            if looks_sensitive(raw):
                raise ValueError('possible_secret')
            if wanted is not None and line != wanted:
                continue
            text = ' '.join(raw.split())
            if not text:
                continue
            if len(text) > WIDTH:
                text = text[:WIDTH - 1] + '…'
            text.encode('utf-8')
            matched = _words(text) & terms
            hits.update(matched)
            rank = len(matched) * 10 + 3 * bool(_FACT.search(text)) + (line == 1)
            best = max(rank, best)
            item = (-rank, line, text)
            if len(excerpts) < MAX_EXCERPTS or item < excerpts[-1]:
                excerpts.append(item)
                excerpts.sort()
                del excerpts[MAX_EXCERPTS:]
    except (UnicodeError, json.JSONDecodeError, csv.Error, zipfile.BadZipFile, ET.ParseError,
            LookupError, RecursionError, zlib.error, RuntimeError, OverflowError, EOFError):
        raise ValueError('binary_or_unreadable') from None
    except ValueError as exc:
        if str(exc) not in ('unsafe_xml', 'office_limit', 'office_hidden', 'record_limit',
                            'possible_secret', 'binary'):
            raise ValueError('malformed') from None
        raise
    if not excerpts:
        raise ValueError('line_unavailable' if wanted else 'empty')
    return {'path': path, 'sha256': hashlib.sha256(data).hexdigest(),
            'score': best + 4 * len(hits) + 8 * len(_words(path) & terms),
            'excerpts': [{'line': n, 'text': t} for _, n, t in sorted(excerpts, key=lambda e: e[1])]}


def cite(root: Path, path: str, line: int) -> dict:
    """Re-read an eligible location, including lines outside a previous preview."""
    if (not isinstance(path, str) or not path or not isinstance(line, int) or isinstance(line, bool)
            or line < 1 or not _supported(path.split('/')[-1])
            or len(path.split('/')) > MAX_DEPTH or any(not p or _reason(p) for p in path.split('/'))):
        raise ValueError('unsafe_citation')
    root = Path(root).absolute()
    try:
        fd = os.open(root, _DIR)
        try:
            if _ignored(root, [path]):
                raise ValueError('ignored')
            item = _select(fd, path, set(), line)
            return {'path': path, 'sha256': item['sha256'], **item['excerpts'][0]}
        finally:
            os.close(fd)
    except OSError:
        raise ValueError('unavailable') from None


def scan(root: Path, goal: str) -> dict:
    """Rank eligible local sources without changing project or repository state."""
    root = Path(root).absolute()
    paths, sources, skipped = [], [], []
    truncated = False

    def skip(path, reason):
        nonlocal truncated
        skipped.append({'path': path, 'reason': reason})
        if reason.endswith('_limit') or reason in ('oversize', 'ignore_check_failed'):
            truncated = True

    fd = os.open(root, _DIR)
    try:
        _inventory(fd, '', paths, skip, [MAX_ENTRIES])
        try:
            ignored = _ignored(root, [path for path, _ in paths])
        except ValueError:
            for path, _ in paths:
                skip(path, 'ignore_check_failed')
            ignored = set()
            paths.clear()
        terms = _words(goal)
        budget, count = MAX_TOTAL, 0
        paths.sort(key=lambda p: (-len(_words(p[0]) & terms), p[0]))
        for path, size in paths:
            if path in ignored:
                skip(path, 'ignored')
            elif size > budget or count >= MAX_FILES:
                skip(path, 'scan_limit')
            else:
                budget -= size
                count += 1
                try:
                    sources.append(_select(fd, path, terms))
                except OSError:
                    skip(path, 'unreadable')
                except ValueError as exc:
                    skip(path, str(exc))
    finally:
        os.close(fd)
    sources.sort(key=lambda x: (-x['score'], x['path']))
    skipped.sort(key=lambda x: x['path'])
    return {'sources': sources, 'skipped': skipped, 'truncated': truncated}
