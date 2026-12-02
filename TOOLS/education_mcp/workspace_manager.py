"""Idempotent workspace bootstrap, inspect-only checks and explicit additive repair."""
from collections import Counter
from pathlib import Path, PurePosixPath
from contextlib import closing
from heapq import nsmallest
from itertools import chain
import csv
import io
import json
import os
import sqlite3
import stat
import subprocess
import uuid

STATE_DIR = '.education-mcp'
STATE_NAME = 'workspace.json'
PROTECTED = {'tmp', 'tmp/bemarkdown'}


def linked_path(path):
    try:
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)
    except FileNotFoundError:
        return False


def default_desktop():
    if os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
                value = winreg.QueryValueEx(key, 'Desktop')[0]
                return Path(os.path.expandvars(value))
        except OSError:
            pass
    return Path.home() / 'Desktop'


def select_profile(total_mib):
    if total_mib is None:
        return dict(profile=None, recommended=False, reason='GPU_MEMORY_UNKNOWN')
    return dict(profile='unrestricted', recommended=True, budget_mib=None,
                reason='RESOURCE_MONITORING_ONLY')


def detect_gpu():
    try:
        result = subprocess.run(['nvidia-smi', '--query-gpu=index,uuid,name,memory.total',
            '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=10, check=True)
        rows = [dict(index=int(r[0]), uuid=r[1].strip(), name=r[2].strip(), total_mib=int(float(r[3])))
                for r in csv.reader(io.StringIO(result.stdout)) if len(r) == 4]
        visible = os.environ.get('CUDA_VISIBLE_DEVICES')
        if visible is not None:
            first = visible.split(',')[0].strip()
            rows = [r for r in rows if str(r['index']) == first or r['uuid'] == first]
        device = rows[0] if rows else None
        return dict(device=device, **select_profile(device['total_mib'] if device else None))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return dict(device=None, **select_profile(None), detection_error=type(exc).__name__)


def gpu_used_mib(device):
    if not device:
        return None
    result = subprocess.run(['nvidia-smi', '--id=' + str(device.get('uuid') or device.get('index', 0)),
        '--query-gpu=memory.used', '--format=csv,noheader,nounits'],
        capture_output=True, text=True, timeout=3, check=True)
    return int(result.stdout.strip())


def relative_parts(value):
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
    if not isinstance(value, str) or not value:
        raise ValueError('Invalid relative directory name')
    parts = value.replace('\\', '/').split('/')
    if any(not p or p in {'.', '..'} or p.rstrip(' .') != p or any(c in p for c in ':*?"<>|')
           or any(ord(c) < 32 for c in p) or p.split('.')[0].upper() in reserved for p in parts):
        raise ValueError('Directory must be a safe relative path')
    if parts[0].casefold() == STATE_DIR:
        raise ValueError('Workspace metadata is reserved')
    return parts


def directory_paths(values):
    if not isinstance(values, list) or len(values) > 1000:
        raise ValueError('Expected at most 1000 relative directory names')
    paths = set(PROTECTED)
    for value in values:
        if not isinstance(value, str) or not value or len(value) > 240:
            raise ValueError('Invalid relative directory name')
        parts = relative_parts(value)
        for i in range(1, len(parts) + 1):
            paths.add('/'.join(parts[:i]))
    folded = {}
    for p in paths:
        if p.casefold() in folded and folded[p.casefold()] != p:
            raise ValueError('Case-colliding directory names')
        folded[p.casefold()] = p
    return sorted(paths, key=lambda p: (p.count('/'), p))


def atomic_json(path, value):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def ordered_page(rows, offset, limit):
    """Rows have a unique relative path first. Bound memory even on distant pages."""
    if offset + limit <= 4096:
        return nsmallest(offset + limit, rows)[offset:]
    # An unnamed SQLite database is private to this request and removed on close.
    with closing(sqlite3.connect('')) as database:
        database.execute('CREATE TABLE page(path BLOB PRIMARY KEY, files INTEGER, dirs INTEGER, complete INTEGER) WITHOUT ROWID')
        database.executemany('INSERT INTO page VALUES (?, ?, ?, ?)',
                             ((p.encode('utf8','surrogatepass'), f, d, ok) for p, f, d, ok in rows))
        records = database.execute('SELECT * FROM page ORDER BY path LIMIT ? OFFSET ?',
                                   (limit, min(offset, 2**63 - 1)))
        return [(p.decode('utf8','surrogatepass'), f, d, bool(ok)) for p, f, d, ok in records]


class WorkspaceScan:
    """One live directory walk, shared by directory summaries and file listings."""
    def __init__(self, directory, prefix):
        self.directory = directory
        self.prefix = prefix
        self.types = Counter()
        self.files = self.direct_files = self.directories = self.child_directories = 0
        self.metadata = dict(total_files=0, total_directories=0) if not prefix else None
        self.errors = []
        self.links = []
        self.error_count = self.link_count = 0

    def problem(self, path, error=None):
        if path.split('/', 1)[0].casefold() == STATE_DIR:
            path = STATE_DIR
        if error is None:
            self.link_count += 1
            if len(self.links) < 100:
                self.links.append(path)
        else:
            self.error_count += 1
            if len(self.errors) < 100:
                self.errors.append(dict(path=path, error=error))

    def entries(self, folder):
        path = self.directory / folder
        try:
            if linked_path(path) or path.resolve(strict=True) != path:
                self.problem(self.relative(folder))
                return
            with os.scandir(path) as children:
                for child in children:
                    if not folder and not self.prefix and child.name.casefold() == 'tmp':
                        continue
                    name = folder + '/' + child.name if folder else child.name
                    try:
                        info = child.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                            self.problem(self.relative(name))
                        elif stat.S_ISDIR(info.st_mode):
                            yield name, True
                        elif stat.S_ISREG(info.st_mode):
                            yield name, False
                        else:
                            self.problem(self.relative(name), 'NotRegularFile')
                    except OSError as exc:
                        self.problem(self.relative(name), type(exc).__name__)
        except OSError as exc:
            self.problem(self.relative(folder), type(exc).__name__)

    def relative(self, name):
        return '/'.join(part for part in (self.prefix, name) if part)

    def descendants(self, folder):
        stack = [self.entries(folder)]
        try:
            while stack:
                item = next(stack[-1], None)
                if item is None:
                    stack.pop()
                    continue
                name, is_directory = item
                yield name, is_directory
                if is_directory:
                    stack.append(self.entries(name))
        finally:
            for iterator in reversed(stack):
                iterator.close()

    def rows(self, summary):
        for child, is_directory in self.entries(''):
            internal = not self.prefix and child.casefold() == STATE_DIR
            issues_before = self.error_count + self.link_count
            if not internal:
                if is_directory:
                    self.child_directories += 1
                else:
                    self.direct_files += 1
            files = directories = 0
            contents = self.descendants(child) if is_directory else ()
            for name, is_folder in chain([(child, is_directory)], contents):
                if is_folder:
                    directories += 1
                else:
                    files += 1
                    if not internal:
                        self.types[PurePosixPath(name).suffix.lower() or '[no extension]'] += 1
                        if not summary:
                            yield self.relative(name), 0, 0, True
            if internal:
                self.metadata.update(total_files=files, total_directories=directories)
                continue
            self.files += files
            self.directories += directories
            if summary and is_directory:
                complete = self.error_count + self.link_count == issues_before
                yield self.relative(child), files, directories, complete

    def report(self, summary, offset, limit):
        rows = ordered_page(self.rows(summary), offset, limit)
        count = self.child_directories if summary else self.files
        report = dict(total_files=self.files, total_directories=self.directories,
                      direct_files=self.direct_files, child_directory_count=self.child_directories,
                      counts_by_type=dict(sorted(self.types.items())), internal_metadata=self.metadata,
                      offset=offset, next_offset=offset+limit if offset+limit < count else None,
                      errors=self.errors, error_count=self.error_count, skipped_links=self.links,
                      skipped_link_count=self.link_count, complete=not (self.error_count or self.link_count),
                      scope='Live regular files; root tmp excluded; root .education-mcp counted separately.')
        if summary:
            report['directories'] = [dict(path=p, total_files=f, total_directories=d, complete=ok)
                                     for p, f, d, ok in rows]
        else:
            report['files'] = [dict(path=p, name=PurePosixPath(p).name,
                                    type=PurePosixPath(p).suffix.lower() or '[no extension]') for p, _, _, _ in rows]
        return report


class WorkspaceManager:
    def __init__(self, root=None, *, template=None, gpu_detector=detect_gpu):
        raw = Path(root) if root is not None else default_desktop() / 'Education_Knowledge_Base'
        # Refuse redirected roots rather than adopting a different workspace silently.
        if linked_path(raw):
            raise ValueError('Workspace root cannot be a link or junction')
        self.root = raw.absolute()
        self.template = Path(template) if template else Path(__file__).with_name('workspace_template.json')
        self.gpu_detector = gpu_detector
        self.state_path = self.root / STATE_DIR / STATE_NAME

    def safe_path(self, relative):
        relative = relative.replace('\\', '/')
        if linked_path(self.root):
            raise ValueError('Workspace root cannot be a link or junction')
        path = self.root
        for part in PurePosixPath(relative).parts:
            path = path / part
            if linked_path(path):
                raise ValueError('Linked workspace path cannot be followed: ' + relative)
            if path.exists() and not path.is_dir() and path != self.state_path:
                raise ValueError('Directory blocked by file: ' + relative)
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('Path escapes workspace')
        return path

    def bootstrap(self):
        existed = self.root.exists()
        self.root.mkdir(parents=True, exist_ok=True)
        metadata = self.safe_path(STATE_DIR)
        metadata.mkdir(exist_ok=True)
        lock = metadata / 'bootstrap.lock'
        if linked_path(lock):
            raise ValueError('Linked bootstrap lock')
        with lock.open('a+b') as handle:
            handle.seek(0, 2)
            if not handle.tell():
                handle.write(b'0'); handle.flush()
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                if linked_path(self.state_path):
                    raise ValueError('Linked workspace state')
                if self.state_path.exists():
                    return self.inspect()
                template = json.loads(self.template.read_text(encoding='utf-8'))
                directories = directory_paths(template['directories'])
                created = []
                if not existed:
                    for relative in directories:
                        path = self.safe_path(relative)
                        if not path.exists():
                            path.mkdir(); created.append(relative)
                state = dict(schema='education-workspace-v1', mode='CHECK', directories=directories,
                             gpu=self.gpu_detector(), adopted_existing=existed, initially_created=created)
                atomic_json(self.state_path, state)
                return {**self.inspect(), 'first_run': True, 'created': created}
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def state(self):
        self.safe_path(STATE_DIR)
        if linked_path(self.state_path):
            raise ValueError('Linked workspace state')
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        if state.get('schema') != 'education-workspace-v1':
            raise ValueError('Unsupported workspace state')
        state['directories'] = directory_paths(state['directories'])
        return state

    def inspect(self):
        state = self.state()
        missing, conflicts = [], []
        for relative in state['directories']:
            try:
                if not self.safe_path(relative).is_dir():
                    missing.append(relative)
            except ValueError as exc:
                conflicts.append(dict(path=relative, reason=str(exc)))
        return dict(mode='CHECK', workspace=str(self.root), complete=not missing and not conflicts,
                    missing_directories=missing, conflicts=conflicts, gpu=state['gpu'],
                    repair_policy='Only explicitly requested directories are created; never delete or move content',
                    default_directories=state['directories'])

    def repair(self, directories):
        requested = directory_paths(directories)
        # Protected paths are template invariants, not implicit repair requests.
        explicit = set()
        for value in directories:
            parts = value.replace('\\', '/').split('/')
            explicit.update('/'.join(parts[:i]) for i in range(1, len(parts)+1))
        requested = [p for p in requested if p in explicit]
        allowed = set(self.state()['directories'])
        if not set(requested) <= allowed:
            raise ValueError('Repair paths must belong to the configured framework')
        targets = [(p, self.safe_path(p)) for p in requested]
        created = []
        for relative, path in targets:
            if not path.exists():
                path.mkdir(); created.append(relative)
        return {**self.inspect(), 'created': created}

    def configure(self, directories):
        state = self.state()
        state['directories'] = directory_paths(directories)
        atomic_json(self.state_path, state)
        return {**self.inspect(), 'framework_updated': True, 'existing_content_unchanged': True}

    def _scan(self, prefix, offset, limit, *, summary):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('Invalid inventory pagination')
        if prefix != '':
            parts = relative_parts(prefix)
            if parts[0].casefold() == 'tmp':
                raise ValueError('Root tmp is excluded from business inventory')
            prefix = '/'.join(parts)
        directory = self.safe_path(prefix)
        if not directory.is_dir():
            raise ValueError('Inventory directory does not exist')
        # Canonicalize Windows short names before applying root exclusions.
        directory = directory.resolve(strict=True)
        relative = directory.relative_to(self.root.resolve(strict=True))
        if relative.parts and relative.parts[0].casefold() in {'tmp', STATE_DIR}:
            raise ValueError('Internal directory excluded from business inventory')
        prefix = '/'.join(relative.parts)
        scan = WorkspaceScan(directory, prefix)
        return dict(workspace=str(self.root), prefix=prefix, **scan.report(summary, offset, limit))

    def inventory(self, prefix='', offset=0, limit=200):
        return self._scan(prefix, offset, limit, summary=False)

    def summary(self, prefix='', offset=0, limit=200):
        return self._scan(prefix, offset, limit, summary=True)

    def call(self, action='inspect', directories=None, prefix='', offset=0, limit=200):
        if action == 'inspect': return self.inspect()
        if action == 'summary': return self.summary(prefix, offset, limit)
        if action == 'inventory': return self.inventory(prefix, offset, limit)
        if action == 'repair': return self.repair(directories)
        if action == 'configure': return self.configure(directories)
        raise ValueError('Unknown workspace action')

    def sample_gpu_usage(self):
        return gpu_used_mib(self.state()['gpu'].get('device'))
