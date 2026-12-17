"""Local repository baseline and revision store.

Fingerprints are best-effort observations, not snapshots or backups.
"""
from __future__ import annotations
import base64
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import warnings
from .model import PREFIX


class TafError(Exception):
    def __init__(self, code, message, exit_code=4):
        super().__init__(message)
        self.code, self.exit_code = code, exit_code


class CleanupWarning(RuntimeWarning):
    """An initialization temporary directory could not be removed."""


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def git(root, *args, check=True):
    env = os.environ.copy()
    env.update({'GIT_OPTIONAL_LOCKS': '0', 'GIT_CONFIG_NOSYSTEM': '1'})
    try:
        p = subprocess.run(['git', '-c', 'core.quotepath=false', '-C', os.fspath(root), *args],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env)
    except OSError as e:
        raise TafError('GIT_ERROR', str(e)) from e
    if check and p.returncode:
        raise TafError('GIT_ERROR', p.stderr.decode('utf-8', 'replace').strip())
    return p


def repo(path):
    path = Path(path).resolve()
    p = git(path, 'rev-parse', '--show-toplevel', check=False)
    if p.returncode:
        raise TafError('NOT_REPOSITORY', 'A non-bare Git worktree is required.', 3)
    root = Path(os.fsdecode(p.stdout.rstrip(b'\n')))
    gd = git(root, 'rev-parse', '--absolute-git-dir').stdout.rstrip(b'\n')
    return root, Path(os.fsdecode(gd))


def sha(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def encode_path(p):
    try:
        return {'encoding': 'utf8', 'value': p.decode('utf-8')}
    except UnicodeDecodeError:
        return {'encoding': 'base64', 'value': base64.b64encode(p).decode('ascii')}


def reserved(p):
    first = p.split(b'/', 1)[0]
    return first == b'.taf' or first.startswith(b'.taf-init-')


def safe_include(root, value):
    p = Path(value)
    if p.is_absolute() or not p.parts or any(x in ('..', '.', '') for x in p.parts) or reserved(os.fsencode(value)):
        raise TafError('INVALID_PATH', 'Include must be a non-reserved project-relative path.', 3)
    current = root
    for part in p.parts[:-1]:
        current = current / part
        try:
            if current.is_symlink() or not current.is_dir():
                raise TafError('INVALID_PATH', 'Symlinked or non-directory parent is not permitted.', 3)
        except OSError as e:
            raise TafError('INVALID_PATH', str(e), 3) from e
    return os.fsencode(value)


def entry(root, raw, *, details=False, distinguish_missing=False):
    parts = raw.split(b'/')
    if any(part in (b'', b'.', b'..') or b'\0' in part for part in parts):
        raise TafError('INVALID_PATH', 'Expected a relative path inside the repository.', 3)
    opened = []
    try:
        # Resolve every component relative to an open directory without following
        # symlinks. This remains safe if a parent is replaced during capture.
        directory = os.open(os.fsencode(root), os.O_RDONLY | os.O_DIRECTORY)
        opened.append(directory)
        for part in parts[:-1]:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            opened.append(directory)
        s = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        if stat.S_ISLNK(s.st_mode):
            target = os.readlink(parts[-1], dir_fd=directory)
            return {'path': encode_path(raw), 'kind': 'symlink', 'digest': sha(target)}
        if stat.S_ISREG(s.st_mode):
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    return {'path': encode_path(raw), 'kind': 'unavailable', 'error': 'FILE_CHANGED'}
                h = hashlib.sha256()
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
                end = os.fstat(f.fileno())
                def stamp(st):
                    return st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns
                if stamp(s) != stamp(end) or stamp(end) != stamp(os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)):
                    return {'path': encode_path(raw), 'kind': 'unavailable', 'error': 'FILE_CHANGED'}
            mode = {'mode': '100755' if end.st_mode & stat.S_IXUSR else '100644'} if details else {}
            return {'path': encode_path(raw), 'kind': 'regular_file', 'digest': 'sha256:' + h.hexdigest(), **mode}
        return {'path': encode_path(raw), 'kind': 'unsupported', 'error': 'UNSUPPORTED_FILE_TYPE'}
    except OSError as e:
        error = 'ENOENT' if distinguish_missing and isinstance(e, FileNotFoundError) else 'FILE_UNREADABLE'
        return {'path': encode_path(raw), 'kind': 'unavailable', 'error': error}
    finally:
        for fd in reversed(opened):
            os.close(fd)


def capture_once(root, includes, with_impact=False):
    head = git(root, 'rev-parse', '--verify', 'HEAD', check=False)
    unborn = head.returncode != 0
    commit = None if unborn else head.stdout.strip().decode('ascii')
    if unborn:
        # Git's canonical empty tree works for the repository's object format.
        empty = git(root, 'hash-object', '-t', 'tree', '--stdin').stdout.strip().decode('ascii')
        base = empty
    else:
        base = 'HEAD'
    opts = ['--no-ext-diff', '--no-textconv', '--no-renames', '--binary', '--full-index']
    excludes = [':(exclude).taf', ':(exclude).taf/**', ':(exclude).taf-init-*', ':(exclude).taf-init-*/**']
    staged = git(root, 'diff', '--cached', *opts, base, '--', '.', *excludes).stdout
    unstaged = git(root, 'diff', *opts, '--', '.', *excludes).stdout
    raw_paths = git(root, 'ls-files', '--others', '--exclude-standard', '-z').stdout.split(b'\0')
    paths = {p for p in raw_paths if p and not reserved(p)}
    paths.update(includes)
    entries = [entry(root, p) for p in sorted(paths)]
    limitations = [{'code': e['error'], 'path': e['path']} for e in entries if 'error' in e]
    # Porcelain submodule state covers initialized and unavailable submodules without recursing.
    subs = []
    listing = git(root, 'ls-files', '--stage', '-z').stdout.split(b'\0')
    for line in listing:
        if not line or not line.startswith(b'160000 '):
            continue
        meta, raw = line.split(b'\t', 1)
        if reserved(raw):
            continue
        subpath = root / os.fsdecode(raw)
        top = git(subpath, 'rev-parse', '--show-toplevel', check=False) if subpath.is_dir() else None
        initialized = top and top.returncode == 0 and Path(os.fsdecode(top.stdout.rstrip(b'\n'))).resolve() == subpath.resolve()
        sub = git(subpath, 'rev-parse', '--verify', 'HEAD', check=False) if initialized else None
        if sub and sub.returncode == 0:
            status = git(subpath, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', check=False)
            subs.append({'path': encode_path(raw), 'commit': sub.stdout.strip().decode('ascii'),
                         'dirty': bool(status.stdout) if status.returncode == 0 else None})
            if status.returncode:
                limitations.append({'code': 'SUBMODULE_UNAVAILABLE', 'path': encode_path(raw)})
        else:
            subs.append({'path': encode_path(raw), 'commit': None, 'dirty': None})
            limitations.append({'code': 'SUBMODULE_UNAVAILABLE', 'path': encode_path(raw)})
    version = git(root, '--version').stdout.decode('utf-8', 'replace').strip()
    extra = {}
    if with_impact:
        from .comparison import path_manifest
        extra['impact_manifest'] = path_manifest(root, listing, entries, subs)
    return {**extra, 'head_state': 'unborn' if unborn else 'commit', 'commit': commit, 'git_version': version,
            'staged_diff_digest': sha(staged), 'unstaged_diff_digest': sha(unstaged),
            'untracked_entries': entries, 'submodules': subs,
            'working_tree': 'dirty' if staged or unstaged or entries or any(s['dirty'] for s in subs) else 'clean',
            'limitations': limitations}


def capture(root, include=(), with_impact=False):
    paths = [safe_include(root, p) for p in include]
    a = capture_once(root, paths, with_impact)
    b = capture_once(root, paths, with_impact)
    if a != b:
        c = capture_once(root, paths, with_impact)
        if b != c:
            c['limitations'].append({'code': 'BASELINE_UNSTABLE'})
        b = c
    limitations = b.pop('limitations')
    extra = {}
    if with_impact:
        manifest = b.pop('impact_manifest')
        if limitations:
            manifest['complete'] = False
        extra['impact_manifest'] = manifest
    return {**extra, 'repository_state': b,
            'capture_policy': {'excluded': ['.taf/', '.taf-init-*', 'Git-ignored paths'],
                               'declared_relevant_paths': [encode_path(p) for p in paths],
                               'consistency': 'best_effort_two_matching_manifests',
                               'diff_options': ['no-ext-diff', 'no-textconv', 'no-renames', 'binary', 'full-index']},
            'capture_complete': not limitations, 'limitations': limitations}


@contextlib.contextmanager
def lock(path):
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as e:
        raise TafError('LOCK_ERROR', str(e)) from e
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise TafError('LOCK_HELD', 'Another TAF process holds the lock.', 2) from e
        yield
    finally:
        os.close(fd)


def syncdir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            os.fsync(fd)
        except OSError as e:
            # Some filesystems do not support directory fsync; surface instead of silently claiming durability.
            import errno
            if e.errno in (errno.EINVAL, errno.ENOTSUP, getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP)):
                warnings.warn('Directory fsync is unsupported; durability is limited.', RuntimeWarning)
                return False
            raise
    finally:
        os.close(fd)
    return True


def write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def jsonbytes(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=True, sort_keys=True) + '\n').encode()


def no_duplicates(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError('Duplicate JSON key: ' + k)
        result[k] = v
    return result


def load(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=no_duplicates)
    except (OSError, ValueError) as e:
        raise TafError('STORE_INVALID', f'Cannot read {path.name}: {e}', 3) from e


TYPES = {prefix: kind for kind, prefix in PREFIX.items()}
ALLOWED = {
    'project': {'id','type','record_version','title','status','created_at','updated_at','owner','purpose','repository'},
    'scope': {'id','type','record_version','title','status','created_at','updated_at','owner','objective','included_use_cases','target_environments','exclusions'},
}


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.base = self.root / '.taf'

    def check_manifest(self):
        m = load(self.base / 'manifest.json')
        if not isinstance(m, dict):
            raise TafError('STORE_INVALID', 'TAF manifest must be a JSON object.', 3)
        if m.get('schema_version') != '1.0':
            raise TafError('UNSUPPORTED_SCHEMA', 'Unsupported TAF schema.', 3)
        if m.get('storage_format') != 'json' or m.get('project_id') != 'PRJ-001':
            raise TafError('STORE_INVALID', 'Invalid TAF manifest.', 3)
        return m

    def check(self):
        m = self.check_manifest()
        self.read('PRJ-001'); self.read('SCP-001')
        valid, _ = self.baselines()
        if not valid:
            raise TafError('STORE_INVALID', 'No baseline record.', 3)
        return m

    def baselines(self):
        """Ignore unfinished creations when selecting a baseline, but report them."""
        valid, incomplete = [], []
        for rid in self.ids('baseline', 'BASE'):
            if not (self.path(rid) / 'HEAD').exists():
                incomplete.append(rid)
            else:
                valid.append(self.read(rid))
        return valid, incomplete

    def ids(self, kind, prefix):
        d = self.base / 'records' / kind
        if not d.is_dir(): return []
        found = [(int(m.group(1)), p.name) for p in d.iterdir() if (m := re.fullmatch(re.escape(prefix) + r'-(\d{3,})', p.name))]
        return [name for _, name in sorted(found)]

    def path(self, rid):
        m = re.fullmatch(r'([A-Z]+)-(\d{3,})', rid)
        if not m or m.group(1) not in TYPES: raise TafError('INVALID_ID', 'Invalid record ID.', 3)
        return self.base / 'records' / TYPES[m.group(1)] / rid

    def read(self, rid):
        d = self.path(rid)
        try:
            text = (d / 'HEAD').read_text(encoding='ascii')
            if not re.fullmatch(r'[1-9]\d*\n', text): raise ValueError('malformed HEAD')
            n = int(text)
        except (OSError, ValueError) as e:
            raise TafError('STORE_INVALID', f'Cannot read HEAD for {rid}: {e}', 3) from e
        rec = load(d / 'revisions' / f'{n:06d}.json')
        if not isinstance(rec, dict) or rec.get('id') != rid or rec.get('record_version') != n or rec.get('type') != TYPES[rid.rsplit('-', 1)[0]]:
            raise TafError('STORE_INVALID', 'Record envelope does not match its location.', 3)
        return rec

    def create(self, kind, prefix, fields):
        ids = self.ids(kind, prefix)
        n = int(ids[-1].split('-')[-1]) + 1 if ids else 1
        rid = f'{prefix}-{n:03d}'
        timestamp = now()
        rec = {'id': rid, 'type': kind, 'record_version': 1, 'created_at': timestamp,
               'updated_at': timestamp, 'owner': None, **fields}
        d = self.path(rid)
        d.joinpath('revisions').mkdir(parents=True, exist_ok=False)
        write_new(d / 'revisions' / '000001.json', jsonbytes(rec)); syncdir(d / 'revisions')
        write_new(d / 'HEAD', b'1\n'); syncdir(d)
        return rec

    def update(self, rid, value, expected):
        if rid.startswith('BASE-'): raise TafError('IMMUTABLE_RECORD', 'Baselines are immutable.', 3)
        with lock(self.base / 'locks' / 'store.lock'):
            old = self.read(rid)
            if old['record_version'] != expected: raise TafError('UPDATE_CONFLICT', 'Record version changed.', 3)
            if not isinstance(value, dict) or set(value) != ALLOWED[old['type']]:
                raise TafError('INVALID_RECORD', 'Missing or unknown record fields.', 3)
            if value.get('id') != rid or value.get('type') != old['type'] or value.get('created_at') != old['created_at']:
                raise TafError('INVALID_RECORD', 'Record identity and creation time are immutable.', 3)
            if not isinstance(value.get('title'), str) or not value['title'] or not isinstance(value.get('status'), str):
                raise TafError('INVALID_RECORD', 'Title and status must be nonempty strings.', 3)
            if old['type'] == 'scope' and any(not isinstance(value[k], list) for k in ('included_use_cases', 'target_environments', 'exclusions')):
                raise TafError('INVALID_RECORD', 'Scope lists must be arrays.', 3)
            if old['type'] == 'project' and (not isinstance(value['repository'], dict) or value['repository'] != old['repository']):
                raise TafError('INVALID_RECORD', 'Repository identity is immutable.', 3)
            d = self.path(rid); revs = d / 'revisions'
            nums = [int(p.stem) for p in revs.iterdir() if re.fullmatch(r'\d{6,}\.json', p.name)]
            n = max([old['record_version'], *nums]) + 1
            rec = dict(value, record_version=n, updated_at=now())
            write_new(revs / f'{n:06d}.json', jsonbytes(rec)); syncdir(revs)
            write_new(d / 'HEAD', f'{n}\n'.encode()); syncdir(d)
            return rec


def baseline_fields(root, includes=(), with_impact=False):
    return {'title': 'Repository baseline', 'status': 'captured', **capture(root, includes, with_impact)}


def initialize(root, gitdir):
    with lock(gitdir / 'taf-init.lock'):
        dest = root / '.taf'
        if dest.exists() or dest.is_symlink():
            Store(root).check()
            return {'domain_result': 'already_initialized', 'record_refs': []}
        observed = baseline_fields(root)
        tmp = Path(tempfile.mkdtemp(prefix='.taf-init-', dir=root))
        try:
            # Construct via a temporary project root containing the standard .taf path.
            base = tmp / '.taf'; (base / 'locks').mkdir(parents=True)
            (base / 'evidence').mkdir(); (base / 'views').mkdir()
            s = Store(tmp)
            project = s.create('project', 'PRJ', {'title': root.name, 'status': 'active', 'purpose': None,
                'repository': {'kind': 'git', 'root_at_initialization': str(root)}})
            scope = s.create('scope', 'SCP', {'title': 'Initial scope', 'status': 'draft', 'objective': None,
                'included_use_cases': [], 'target_environments': [], 'exclusions': []})
            baseline = s.create('baseline', 'BASE', observed)
            from . import __version__
            manifest = {'taf_version': __version__, 'schema_version': '1.0', 'project_id': project['id'],
                        'storage_format': 'json', 'platform_profile': 'local-posix-filesystem', 'created_at': now()}
            write_new(base / 'manifest.json', jsonbytes(manifest)); syncdir(base)
            if dest.exists() or dest.is_symlink(): raise TafError('STORE_CONFLICT', 'A .taf path already exists.', 3)
            os.rename(base, dest); syncdir(root)
            return {'domain_result': 'initialized', 'record_refs': [project['id'], scope['id'], baseline['id']],
                    'baseline_complete': baseline['capture_complete'], 'limitations': baseline['limitations']}
        finally:
            import shutil
            try:
                shutil.rmtree(tmp)
            except OSError:
                warnings.warn(f'Could not remove temporary initialization directory: {tmp}', CleanupWarning)
