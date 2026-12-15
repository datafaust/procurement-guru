#!/usr/bin/python3
"""Owner-invoked standard-release deployment. Stdlib only; never restores a database."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid

REPOSITORY = 'ghcr.io/datafaust/procurement-guru'
CONTRACT = 'schema3-standard-v1'
CONTRACT_LABEL = 'com.queenstechbros.procurement-guru.state-contract'
MAINTENANCE_LABEL = 'com.queenstechbros.procurement-guru.maintenance'
BASELINE_IMAGE = REPOSITORY + '@sha256:5d23648cdc0d2e353a2d71229057867e994f9f845c7f6103f6ef657e591be49a'
BASELINE_REVISION = '6ff1f40ed0456b454baadfc678c9ce79c2a7cac1'
DATABASE = '/app/data/procurement.sqlite3'
TERMINAL = {'succeeded', 'rolled_back', 'aborted'}


# Executed inside either approved image; stdlib only, including the legacy image.
# Output is a fixed JSON protocol. No exception text or HTTP body is emitted.
READINESS_PROBE = r'''
import json, socket, sqlite3, sys, time, urllib.error, urllib.request
revision, integrity, budget, http_timeout = sys.argv[1:]
end = time.monotonic() + float(budget)
checks = []
def remaining():
    value = end - time.monotonic()
    if value <= 0: raise TimeoutError()
    return value

def check(stage, function, route=None):
    started = time.monotonic()
    item = {'stage': stage}
    if route: item['route'] = route
    try:
        remaining()
        result = function()
        if result is not None: item['http_status'] = result
        item['error_category'] = 'ok'
    except Exception as exc:
        category = 'check_failed'
        if isinstance(exc, urllib.error.HTTPError):
            category = 'http_error'
            item['http_status'] = exc.code
        elif isinstance(exc, (TimeoutError, socket.timeout)):
            category = 'deadline_exceeded' if time.monotonic() >= end else 'http_timeout'
        elif isinstance(exc, urllib.error.URLError):
            category = 'http_timeout' if isinstance(exc.reason, (TimeoutError, socket.timeout)) else 'transport_error'
        elif isinstance(exc, sqlite3.Error):
            category = 'deadline_exceeded' if time.monotonic() >= end else 'sqlite_error'
            code = getattr(exc, 'sqlite_errorcode', None)
            if type(code) is int: item['sqlite_code'] = code
            name = getattr(exc, 'sqlite_errorname', None)
            if name in {k for k in vars(sqlite3) if k.startswith('SQLITE_')}: item['sqlite_name'] = name
        elif isinstance(exc, AssertionError):
            category = {'readiness.healthz': 'health_mismatch', 'readiness.schema': 'schema_mismatch',
                        'readiness.integrity': 'integrity_failed', 'readiness.foreign_keys': 'foreign_keys_failed'}.get(stage, 'check_failed')
        elif isinstance(exc, (ValueError, KeyError, TypeError)):
            category = 'invalid_response'
        item['error_category'] = category
    item['elapsed_seconds'] = round(time.monotonic() - started, 3)
    checks.append(item)
    if item['error_category'] != 'ok':
        print(json.dumps(checks), flush=True)
        raise SystemExit(1)

def health():
    with urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=min(float(http_timeout), remaining())) as r:
        h = json.loads(r.read(65536))
        assert h['status'] == 'ok' and h['revision'] == revision
        return r.status
check('readiness.healthz', health, '/healthz')
db = None
row = None
def connect():
    global db
    db = sqlite3.connect('file:/app/data/procurement.sqlite3?mode=ro', uri=True, timeout=min(5, remaining()))
    db.set_progress_handler(lambda: int(time.monotonic() >= end), 10000)
check('readiness.database', connect)
def schema(): assert db.execute('PRAGMA user_version').fetchone()[0] == 3
check('readiness.schema', schema)
if integrity == 'True':
    def validate(): assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    check('readiness.integrity', validate)
    def foreign_keys(): assert not db.execute('PRAGMA foreign_key_check').fetchall()
    check('readiness.foreign_keys', foreign_keys)
def sample():
    global row
    row = db.execute('SELECT id FROM opportunities ORDER BY id LIMIT 1').fetchone()
check('readiness.sample', sample)
checks[-1]['has_opportunity'] = bool(row)
db.close()
routes = [(p, p) for p in ('/', '/opportunities', '/shortlist', '/operations')]
if row: routes.append(('/opportunities/' + str(row[0]), '/opportunities/<id>'))
for path, label in routes:
    def request():
        with urllib.request.urlopen('http://127.0.0.1:5000' + path, timeout=min(float(http_timeout), remaining())) as r:
            assert r.status == 200
            return r.status
    check('readiness.route', request, label)
print(json.dumps(checks), flush=True)
'''


def probe_diagnostics(output):
    """Validate the helper protocol; unrecognized output is never forwarded."""
    stages = {'readiness.healthz', 'readiness.database', 'readiness.schema', 'readiness.integrity',
              'readiness.foreign_keys', 'readiness.sample', 'readiness.route'}
    routes = {'/healthz', '/', '/opportunities', '/shortlist', '/operations', '/opportunities/<id>'}
    categories = {'ok', 'http_error', 'http_timeout', 'deadline_exceeded', 'transport_error',
                  'sqlite_error', 'health_mismatch', 'schema_mismatch', 'integrity_failed',
                  'foreign_keys_failed', 'check_failed', 'invalid_response'}
    try:
        if len(output) > 16384: return []
        values = json.loads(output)
        if not isinstance(values, list) or not 1 <= len(values) <= 12: return []
        clean = []
        for value in values:
            if value['stage'] not in stages or value['error_category'] not in categories: return []
            elapsed = value['elapsed_seconds']
            if type(elapsed) not in (int, float) or not 0 <= elapsed <= 180: return []
            item = {k: value[k] for k in ('stage', 'error_category', 'elapsed_seconds')}
            if 'route' in value:
                if value['route'] not in routes: return []
                item['route'] = value['route']
            if 'http_status' in value:
                if type(value['http_status']) is not int or not 100 <= value['http_status'] <= 599: return []
                item['http_status'] = value['http_status']
            if 'has_opportunity' in value:
                if type(value['has_opportunity']) is not bool: return []
                item['has_opportunity'] = value['has_opportunity']
            if type(value.get('sqlite_code')) is int and 0 <= value['sqlite_code'] <= 65535:
                item['sqlite_code'] = value['sqlite_code']
            if value.get('sqlite_name') in {k for k in vars(sqlite3) if k.startswith('SQLITE_')}:
                item['sqlite_name'] = value['sqlite_name']
            clean.append(item)
        return clean
    except (ValueError, KeyError, TypeError):
        return []

class Failure(Exception):
    def __init__(self, reason, code=1, *, stage=None, error_category=None, details=None):
        super().__init__(reason)
        self.reason, self.code = reason, code
        self.stage, self.error_category = stage, error_category
        self.details = details or {}

    def diagnostics(self):
        return {**({'stage': self.stage, 'error_category': self.error_category} if self.stage else {}),
                **self.details}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes rejected arguments, which may contain secrets.
        raise Failure('invalid_arguments', 2)


def identity(image, revision):
    if not re.fullmatch(re.escape(REPOSITORY) + r'@sha256:[0-9a-f]{64}', image or ''):
        raise Failure('invalid_image_reference', 2)
    if not re.fullmatch(r'[0-9a-f]{40}', revision or ''):
        raise Failure('invalid_revision', 2)


def compatible(image, revision, labels, *, candidate=False):
    identity(image, revision)
    if labels.get('org.opencontainers.image.source') != 'https://github.com/datafaust/procurement-guru':
        raise Failure('image_source_mismatch', 2)
    if labels.get('org.opencontainers.image.revision') != revision:
        raise Failure('image_revision_mismatch', 2)
    if not candidate and (image, revision) == (BASELINE_IMAGE, BASELINE_REVISION):
        return
    if labels.get(CONTRACT_LABEL) != CONTRACT or labels.get(MAINTENANCE_LABEL) != '1':
        raise Failure('unestablished_state_compatibility', 2)


def atomic(path, value, mode=0o600):
    """Replace + fsync file and parent: journal/marker must survive a power failure."""
    temporary = path.with_name(path.name + '.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_backup(path):
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise Failure('backup_integrity_failed')
        if db.execute('PRAGMA foreign_key_check').fetchall():
            raise Failure('backup_foreign_keys_failed')
        if db.execute('PRAGMA user_version').fetchone()[0] != 3:
            raise Failure('backup_schema_unsupported')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def host_lock(path, shared=False):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure('deployment_or_nightly_busy', 75) from None
        yield
    finally:
        os.close(fd)


def protected(path):
    """All executable/configuration inputs and ancestors must be root-controlled."""
    for item in (path, *path.parents):
        stat = item.lstat()
        if item.is_symlink() or stat.st_uid != 0 or stat.st_mode & 0o022:
            raise Failure('unsafe_installation_permissions', 2)


class Docker:
    def __init__(self, root=Path('/srv/procurement-guru')):
        self.root = root
        self.state = root / 'deployment'
        self.gate = self.state / 'gate' / 'maintenance'
        self.project = 'pg-production'
        self.volume = 'pg-production_state'
        self.timer = 'procurement-guru-nightly.timer'
        self.service = 'procurement-guru-nightly.service'
        self.job = 'pg-production-nightly-job'
        self.guard = 'pg-production-deployment-lock'
        self.trial = 'pg-production-deployment-trial'
        self.rehearsal = 'pg-production-deployment-rehearsal'
        self.files = [root / 'compose.yaml', root / 'compose.override.yaml',
                      self.state / 'compose.deployment.yaml']

    def run(self, args, *, timeout=90, check=True):
        # Labels describe the operation, never argv values or configuration.
        if str(args[0]) == '/usr/bin/docker':
            verb = str(args[1]) if len(args) > 1 else 'unknown'
            stage = 'docker.' + (verb if verb in {'compose', 'exec', 'run', 'pull', 'container', 'image', 'volume', 'rm', 'ps'} else 'command')
            if verb in {'container', 'image', 'volume'} and len(args) > 2 and args[2] == 'inspect':
                stage += '.inspect'
            if verb == 'compose':
                stage += '.' + next((str(a) for a in args[2:] if str(a) in {'config', 'ps', 'stop', 'run', 'up'}), 'command')
        else:
            stage = 'systemctl.' + (str(args[1]) if len(args) > 1 and args[1] in {'show', 'stop', 'start'} else 'command')
        started = time.monotonic()
        try:
            result = subprocess.run(args, cwd=self.root, env={
                'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'},
                capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failure('command_timeout', stage=stage, error_category='timeout',
                          details={'elapsed_seconds': round(time.monotonic()-started, 3)}) from None
        except OSError as exc:
            raise Failure('command_start_failed', stage=stage, error_category='process_error',
                          details={'errno': exc.errno}) from None
        if check and result.returncode:
            # Never return stderr/stdout, argv, config contents or exception text.
            raise Failure('command_failed', stage=stage, error_category='command_failure',
                          details={'exit_code': result.returncode,
                                   'elapsed_seconds': round(time.monotonic()-started, 3)})
        return result

    def docker(self, *args, **kwargs):
        deadline = getattr(self, '_readiness_deadline', None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure('readiness_failed', stage='readiness.overall', error_category='deadline_exceeded')
            kwargs['timeout'] = min(kwargs.get('timeout', 90), remaining)
        return self.run(['/usr/bin/docker', *map(str, args)], **kwargs)

    def compose(self, *args, **kwargs):
        command = ['compose', '--project-name', self.project, '--project-directory', self.root,
                   '--env-file', self.state / 'release.env']
        for file in self.files:
            command.extend(['-f', file])
        return self.docker(*command, *args, **kwargs)

    def inspect(self, name, kind='container'):
        return json.loads(self.docker(kind, 'inspect', name).stdout)[0]

    def web(self, *, allow_absent=False):
        ids = self.compose('ps', '--all', '--quiet', 'web').stdout.split()
        if not ids and allow_absent:
            return None
        if len(ids) != 1:
            raise Failure('expected_one_web_container')
        return ids[0]

    def validate_mounts(self, container, gate_required=False):
        mounts = self.inspect(container)['Mounts']
        data = [m for m in mounts if m['Destination'] == '/app/data']
        config = [m for m in mounts if m['Destination'] == '/run/config']
        if len(data) != 1 or data[0].get('Name') != self.volume or not data[0]['RW']:
            raise Failure('production_volume_mismatch')
        if len(config) != 1 or config[0]['Source'] != str(self.root / 'config') or config[0]['RW']:
            raise Failure('configuration_mount_mismatch')
        if gate_required:
            gate = [m for m in mounts if m['Destination'] == '/run/pg-deployment']
            if len(gate) != 1 or gate[0]['Source'] != str(self.gate.parent) or gate[0]['RW']:
                raise Failure('maintenance_mount_mismatch')

    def preflight(self):
        stage = 'paths'
        try:
            for path in [Path(__file__), self.state, self.state / 'gate',
                         self.state / 'release.env', self.root / 'config', *self.files,
                         Path('/etc/systemd/system/procurement-guru-nightly.service.d/deployment.conf')]:
                protected(path)
            for path in (self.root / 'config').rglob('*'):
                protected(path)
            stage = 'volume'
            volume = self.inspect(self.volume, 'volume')
            if volume['Driver'] != 'local' or volume.get('Options'):
                raise Failure('nonlocal_state_volume')
            stage = 'compose.render'
            config = json.loads(self.compose('--profile', 'jobs', 'config', '--format', 'json').stdout)
            stage = 'compose.identity'
            if config.get('name') != self.project or config['volumes']['state']['name'] != self.volume:
                raise Failure('compose_project_or_volume_mismatch')
            for service in ('web', 'nightly'):
                stage = 'compose.services.' + service
                definition = config['services'][service]
                if definition['image'] != self.selected() or definition['user'] != '10001:10001':
                    raise Failure('compose_runtime_mismatch')
                if definition['environment'].get('PROCUREMENT_GURU_DB') != DATABASE:
                    raise Failure('compose_database_mismatch')
                gate = [m for m in definition['volumes'] if m['target'] == '/run/pg-deployment']
                if (len(gate) != 1 or gate[0]['source'] != str(self.gate.parent)
                        or not gate[0].get('read_only') or definition['environment'].get(
                            'PROCUREMENT_GURU_MAINTENANCE_FILE') != '/run/pg-deployment/maintenance'):
                    raise Failure('maintenance_gate_not_installed')
            stage = 'compose.listener'
            ports = config['services']['web'].get('ports', [])
            if (len(ports) != 1 or ports[0].get('host_ip') != '127.0.0.1'
                    or str(ports[0].get('published')) != '5000' or ports[0]['target'] != 5000):
                raise Failure('unsafe_web_listener')
            # Require the installed wrapper, rather than trusting that a named drop-in exists.
            stage = 'nightly_launcher'
            command = self.run(['systemctl', 'show', self.service, '-p', 'ExecStart', '--value']).stdout
            if '/usr/local/libexec/procurement-guru-deploy nightly' not in command:
                raise Failure('nightly_wrapper_not_installed')
        except Failure as exc:
            exc.stage = 'preflight.' + stage
            exc.error_category = {'command_failed': 'command_failure',
                                  'command_timeout': 'timeout'}.get(exc.reason, 'validation_failed')
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError, KeyboardInterrupt) as exc:
            if isinstance(exc, KeyError):
                category = 'missing_field'
            elif isinstance(exc, UnicodeError):
                category = 'invalid_encoding'
            elif isinstance(exc, json.JSONDecodeError):
                category = 'invalid_json'
            elif isinstance(exc, OSError):
                category = 'filesystem_or_process_error'
            elif isinstance(exc, (TypeError, IndexError)):
                category = 'invalid_structure'
            elif isinstance(exc, KeyboardInterrupt):
                category = 'interrupted'
            else:
                category = 'invalid_value'
            # Do not include exception messages, keys, paths, config or subprocess output.
            raise Failure('preflight_failed', 4, stage='preflight.' + stage,
                          error_category=category) from None

    def selected(self):
        lines = (self.state / 'release.env').read_text().splitlines()
        expected = [f'PROCUREMENT_GURU_CONFIG_DIR={self.root}/config', 'PROCUREMENT_GURU_PORT=5000']
        if len(lines) != 3 or lines[1:] != expected or not lines[0].startswith('PROCUREMENT_GURU_IMAGE='):
            raise Failure('unsafe_release_configuration', 2)
        image = lines[0].split('=', 1)[1]
        identity(image, '0' * 40)
        return image

    def select(self, image):
        identity(image, '0' * 40)
        atomic(self.state / 'release.env', f'PROCUREMENT_GURU_IMAGE={image}\n'
               f'PROCUREMENT_GURU_CONFIG_DIR={self.root}/config\nPROCUREMENT_GURU_PORT=5000\n')

    def metadata(self, image, pull=False):
        if pull:
            self.docker('pull', image, timeout=600)
        item = self.inspect(image, 'image')
        if image not in item.get('RepoDigests', []):
            raise Failure('image_digest_not_present')
        return item['Config'].get('Labels') or {}

    def current(self):
        image = self.selected()
        container = self.inspect(self.web())
        expected = self.inspect(image, 'image')
        if container['Image'] != expected['Id'] or container['Config']['Image'] != image:
            raise Failure('current_image_configuration_mismatch')
        self.validate_mounts(container['Id'])
        return image, expected['Config']['Labels']['org.opencontainers.image.revision']

    def scheduler(self):
        def show(name, field):
            return self.run(['systemctl', 'show', name, '-p', field, '--value']).stdout.strip()
        state = {field: show(self.timer, field) for field in ('ActiveState', 'UnitFileState')}
        service = show(self.service, 'ActiveState')
        if state['ActiveState'] not in {'active', 'inactive'} or service not in {'inactive', 'failed'}:
            raise Failure('scheduler_or_ingestion_busy', 75)
        if state['UnitFileState'] not in {'enabled', 'disabled', 'masked', 'enabled-runtime', 'masked-runtime'}:
            raise Failure('unsupported_scheduler_state', 2)
        if self.docker('ps', '-q', '--filter', f'name=^/{self.job}$').stdout.strip():
            raise Failure('nightly_container_busy', 75)
        return state

    def inhibit(self):
        self.run(['systemctl', 'stop', self.timer])

    def restore_scheduler(self, state):
        # Never enable/disable/mask: preserving UnitFileState is deliberate.
        current = self.run(['systemctl', 'show', self.timer, '-p', 'UnitFileState', '--value']).stdout.strip()
        if current != state['UnitFileState']:
            raise Failure('scheduler_enablement_changed')
        self.run(['systemctl', 'start' if state['ActiveState'] == 'active' else 'stop', self.timer])
        current = self.run(['systemctl', 'show', self.timer, '-p', 'ActiveState', '--value']).stdout.strip()
        if current != state['ActiveState']:
            raise Failure('scheduler_restoration_failed')

    def maintenance(self, enabled):
        if enabled:
            atomic(self.gate, 'deployment\n', 0o644)
        else:
            self.gate.unlink(missing_ok=True)
            sync_directory(self.gate.parent)

    def acquire_operations(self, image, wait):
        # Old production image needs no new module. The same persistent inode is
        # locked before stopping web, so legacy web cannot submit another job.
        code = '''import fcntl, pathlib, time
database=pathlib.Path('/app/data/procurement.sqlite3')
if database.is_symlink() or not database.is_file(): raise SystemExit(2)
p=pathlib.Path(str(database.resolve())+'.operations.lock')
if p.is_symlink(): raise SystemExit(2)
lock=p.open('a'); end=time.monotonic()+WAIT
while True:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB); break
    except BlockingIOError:
        if time.monotonic() >= end: raise SystemExit(75)
        time.sleep(.2)
pathlib.Path('/tmp/acquired').touch()
while True: time.sleep(1)
'''.replace('WAIT', str(wait))
        self.docker('run', '-d', '--name', self.guard, '--network', 'none', '--read-only',
                    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '10001:10001',
                    '--mount', f'type=volume,src={self.volume},dst=/app/data', '--tmpfs', '/tmp:mode=1777',
                    '--entrypoint', 'python', image, '-c', code)
        deadline = time.monotonic() + wait + 5
        while time.monotonic() < deadline:
            item = self.inspect(self.guard)
            if not item['State']['Running']:
                if item['State']['ExitCode'] == 75:
                    raise Failure('background_operation_busy', 75)
                raise Failure('operation_lock_helper_failed')
            if self.docker('exec', self.guard, 'test', '-f', '/tmp/acquired', check=False).returncode == 0:
                return
            time.sleep(.2)
        raise Failure('operation_lock_timeout', 75)

    def stop_web(self, *, allow_absent=False):
        container = self.web(allow_absent=allow_absent)
        if container is None:
            return
        self.validate_mounts(container)
        self.compose('stop', '--timeout', '40', 'web', timeout=60)
        remaining = self.web(allow_absent=allow_absent)
        if remaining is None:
            return
        if remaining != container:
            raise Failure('web_container_changed')
        if self.inspect(container)['State']['Running']:
            raise Failure('web_not_quiescent')

    def backup(self, destination):
        code = '''import sqlite3
with sqlite3.connect('file:/app/data/procurement.sqlite3?mode=ro',uri=True) as s:
    with sqlite3.connect('/tmp/backup.sqlite3') as d: s.backup(d)
'''
        self.docker('exec', self.guard, 'python', '-c', code, timeout=180)
        # Docker's archive/cp API does not reliably expose tmpfs contents. Stream
        # through exec directly into a private file; never capture DB bytes in logs.
        try:
            with destination.open('xb') as stream:
                result = subprocess.run(['/usr/bin/docker', 'exec', self.guard, 'cat', '/tmp/backup.sqlite3'],
                    stdout=stream, stderr=subprocess.DEVNULL, timeout=180,
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'})
                if result.returncode:
                    raise Failure('backup_copy_failed')
        except subprocess.TimeoutExpired:
            raise Failure('backup_copy_timeout') from None
        os.chmod(destination, 0o600)
        with destination.open('rb') as stream:
            os.fsync(stream.fileno())
        sync_directory(destination.parent)
        try:
            return verify_backup(destination)
        except sqlite3.Error:
            raise Failure('backup_verification_failed') from None

    def remove(self, name):
        self.docker('rm', '-f', name, check=False)
        if self.docker('container', 'inspect', name, check=False).returncode == 0:
            raise Failure('temporary_container_cleanup_failed')

    def release_operations(self):
        self.remove(self.guard)

    def rehearse(self, image, backup):
        # No production volume. Only the backup and protected read-only config;
        # candidate initialization/recovery operate entirely on /tmp.
        self.docker('run', '-d', '--name', self.rehearsal, '--network', 'none', '--read-only',
                    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '10001:10001',
                    '--mount', f'type=bind,src={self.root}/config,dst=/run/config,readonly',
                    '--tmpfs', '/tmp:mode=1777', '--entrypoint', 'python',
                    '-e', 'PROCUREMENT_GURU_ENV_FILE=/run/config/app.env',
                    '-e', 'PROCUREMENT_GURU_CONFIG=/run/config/settings.toml',
                    '-e', 'PROCUREMENT_GURU_DB=/tmp/rehearsal.sqlite3',
                    image, '-c', 'import time; time.sleep(600)')
        try:
            with backup.open('rb') as stream:
                result = subprocess.run(['/usr/bin/docker', 'exec', '-i', self.rehearsal, 'python', '-c',
                    "import sys,shutil; f=open('/tmp/input.sqlite3','wb'); shutil.copyfileobj(sys.stdin.buffer,f); f.close()"],
                    stdin=stream, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180,
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'})
                if result.returncode:
                    raise Failure('rehearsal_copy_failed')
            code = '''import sqlite3
with sqlite3.connect('file:/tmp/input.sqlite3?mode=ro',uri=True) as s:
    before=s.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall()
    with sqlite3.connect('/tmp/rehearsal.sqlite3') as d: s.backup(d)
from procurement_guru.web import create_app
from procurement_guru.db import SCHEMA_VERSION
assert SCHEMA_VERSION == 3
create_app()
with sqlite3.connect('/tmp/rehearsal.sqlite3') as d:
    assert d.execute('PRAGMA user_version').fetchone()[0] == 3
    assert d.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall() == before
    assert d.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    assert not d.execute('PRAGMA foreign_key_check').fetchall()
'''
            self.docker('exec', self.rehearsal, 'python', '-c', code, timeout=180)
        except (Failure, subprocess.TimeoutExpired):
            raise Failure('candidate_initialization_or_schema_rejected', 2) from None
        finally:
            self.remove(self.rehearsal)

    def trial_start(self):
        # Compose run does not publish service ports. Essential routes are checked
        # before either a legacy rollback image or the new image becomes reachable.
        self.compose('run', '-d', '--no-deps', '--pull', 'never', '--name', self.trial,
                     'web', timeout=90)
        self.validate_mounts(self.trial)

    def readiness(self, container, image, revision, *, integrity=True):
        # Includes mount/image checks, startup health polling, SQL and all routes.
        previous = getattr(self, '_readiness_deadline', None)
        self._readiness_deadline = time.monotonic() + 180
        try:
            return self._readiness(container, image, revision, integrity=integrity)
        finally:
            self._readiness_deadline = previous

    def _readiness(self, container, image, revision, *, integrity=True):
        self.validate_mounts(container, gate_required=True)
        item = self.inspect(container)
        if item['Image'] != self.inspect(image, 'image')['Id'] or item['Config']['Image'] != image:
            raise Failure('running_image_mismatch')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            state = self.inspect(container)['State']
            if not state['Running']:
                raise Failure('web_startup_failed', stage='readiness.startup', error_category='container_exited')
            if state.get('Health', {}).get('Status') == 'healthy':
                break
            time.sleep(.5)
        else:
            raise Failure('container_health_timeout', stage='readiness.startup', error_category='health_timeout')
        remaining = max(0.001, self._readiness_deadline - time.monotonic() - 0.25)
        result = self.docker('exec', container, 'python', '-c', READINESS_PROBE,
                             revision, str(integrity), str(remaining), '15', check=False,
                             timeout=remaining + 0.25)
        checks = probe_diagnostics(result.stdout)
        if not checks:
            raise Failure('readiness_failed', stage='readiness.probe', error_category='invalid_probe_output',
                          details={'exit_code': result.returncode})
        failure = next((c for c in checks if c['error_category'] != 'ok'), None)
        if result.returncode or failure:
            failure = failure or {'stage': 'readiness.probe', 'error_category': 'probe_exit'}
            raise Failure('readiness_failed', stage=failure['stage'], error_category=failure['error_category'],
                          details={**{k: v for k, v in failure.items() if k not in {'stage', 'error_category'}},
                                   'exit_code': result.returncode, 'checks': checks})
        # A truncated but valid prefix must not silently skip required checks.
        expected = ['readiness.healthz', 'readiness.database', 'readiness.schema']
        if integrity: expected += ['readiness.integrity', 'readiness.foreign_keys']
        expected += ['readiness.sample']
        routes = ['/', '/opportunities', '/shortlist', '/operations']
        sample = next((c for c in checks if c['stage'] == 'readiness.sample'), {})
        if sample.get('has_opportunity'): routes += ['/opportunities/<id>']
        if ([c['stage'] for c in checks[:len(expected)]] != expected
                or 'has_opportunity' not in sample
                or [c['stage'] for c in checks[len(expected):]] != ['readiness.route'] * len(routes)
                or [c.get('route') for c in checks[len(expected):]] != routes):
            raise Failure('readiness_failed', stage='readiness.probe', error_category='invalid_probe_output')
        return checks

    def activate(self):
        self.compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps',
                     '--force-recreate', 'web', timeout=90)

    def snapshot(self, directory):
        inputs = [*self.files, *sorted(path for path in (self.root / 'config').rglob('*') if path.is_file())]
        for index, file in enumerate([*inputs, self.state / 'release.env']):
            shutil.copyfile(file, directory / f'config-{index}')
            os.chmod(directory / f'config-{index}', 0o600)
            with (directory / f'config-{index}').open('rb') as stream:
                os.fsync(stream.fileno())
        sync_directory(directory)
        # Private snapshots may contain secrets; no content is logged or rendered.
        return {str(file): hashlib.sha256(file.read_bytes()).hexdigest() for file in inputs}

    def configuration_matches(self, journal):
        for file, digest in journal['configuration'].items():
            protected(Path(file))
            if hashlib.sha256(Path(file).read_bytes()).hexdigest() != digest:
                raise Failure('deployment_configuration_changed', 4)


class Engine:
    def __init__(self, backend):
        self.b = backend
        self.path = backend.state / 'transaction.json'

    def load(self):
        return json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self, journal, phase):
        journal.update(phase=phase, updated_at=datetime.now(timezone.utc).isoformat())
        value = json.dumps(journal, sort_keys=True) + '\n'
        atomic(Path(journal['directory']) / 'journal.json', value)
        atomic(self.path, value)

    def status(self):
        journal = self.load()
        return {'phase': journal['phase'] if journal else 'idle',
                'transaction': journal.get('id') if journal else None,
                'maintenance': self.b.gate.exists(),
                'reason': journal.get('recovery_reason', journal.get('reason')) if journal else None,
                'deployment_reason': journal.get('reason') if journal else None,
                'recovery_reason': journal.get('recovery_reason') if journal else None,
                'deployment_diagnostics': journal.get('deployment_diagnostics') if journal else None,
                'recovery_diagnostics': journal.get('recovery_diagnostics') if journal else None,
                'image': journal.get('image') if journal else None,
                'revision': journal.get('revision') if journal else None,
                'updated_at': journal.get('updated_at') if journal else None}

    def finish(self, journal, phase):
        # Restore timer while the persistent gate and exclusive host lock still
        # exclude ingestion. A persistent timer catch-up may be skipped deliberately.
        self.b.restore_scheduler(journal['scheduler'])
        self.b.maintenance(False)
        self.save(journal, phase)
        return {'phase': phase, 'transaction': journal['id'], 'reason': journal.get('reason'),
                'deployment_reason': journal.get('reason'), 'recovery_reason': journal.get('recovery_reason'),
                'deployment_diagnostics': journal.get('deployment_diagnostics'),
                'readiness': journal.get('readiness', {})}

    def deploy(self, image, revision, wait=60):
        identity(image, revision)
        self.b.preflight()
        previous = self.load()
        if (previous and previous['phase'] not in TERMINAL) or self.b.gate.exists():
            raise Failure('interrupted_transaction_requires_recovery', 4)
        old_image, old_revision = self.b.current()
        compatible(old_image, old_revision, self.b.metadata(old_image))
        compatible(image, revision, self.b.metadata(image, pull=True), candidate=True)
        scheduler = self.b.scheduler()
        transaction = uuid.uuid4().hex
        directory = self.b.state / 'transactions' / transaction
        directory.mkdir(mode=0o700, parents=True)
        sync_directory(directory.parent)
        sync_directory(self.b.state)
        journal = dict(id=transaction, image=image, revision=revision, old_image=old_image,
                       old_revision=old_revision, scheduler=scheduler, touched=False,
                       quiesced=False,
                       directory=str(directory), configuration=self.b.snapshot(directory))
        self.save(journal, 'prepared')
        try:
            self.b.maintenance(True)
            self.b.inhibit()
            self.b.acquire_operations(old_image, wait)
            # Journal intent first. SIGKILL after stopping web must not be mistaken
            # for a harmless preflight failure on explicit recovery.
            journal['quiesced'] = True
            self.save(journal, 'quiescing')
            self.b.stop_web()
            self.save(journal, 'backing_up')
            backup = directory / 'database.sqlite3'
            journal['backup_sha256'] = self.b.backup(backup)
            self.save(journal, 'rehearsing')
            self.b.rehearse(image, backup)
            journal['touched'] = True
            self.save(journal, 'candidate_starting')
            self.b.select(image)
            self.b.release_operations()
            self.b.trial_start()
            journal.setdefault('readiness', {})['candidate_trial'] = self.b.readiness(self.b.trial, image, revision)
            self.b.remove(self.b.trial)
            self.save(journal, 'activating')
            self.b.activate()
            journal['readiness']['candidate_web'] = self.b.readiness(self.b.web(), image, revision)
            self.save(journal, 'validated')
            return self.finish(journal, 'succeeded'), 0
        except (Failure, OSError, ValueError, KeyboardInterrupt) as exc:
            journal['reason'] = exc.reason if isinstance(exc, Failure) else 'deployment_interrupted'
            journal['deployment_diagnostics'] = exc.diagnostics() if isinstance(exc, Failure) else {}
            self.save(journal, 'recovery_required')
            result, code = self.recover(journal, wait)
            if isinstance(exc, Failure) and exc.code == 75 and result['phase'] == 'aborted':
                code = 75
            return result, code

    def recover(self, journal=None, wait=60):
        journal = journal or self.load()
        if not journal or journal['phase'] in TERMINAL:
            raise Failure('no_interrupted_transaction', 2)
        locked = False
        try:
            self.b.preflight()
            self.b.configuration_matches(journal)
            compatible(journal['old_image'], journal['old_revision'], self.b.metadata(journal['old_image']))
            if journal['touched']:
                compatible(journal['image'], journal['revision'], self.b.metadata(journal['image']), candidate=True)
            self.b.maintenance(True)
            self.b.inhibit()
            # A surviving guard belongs to this fixed transaction. Removing it
            # only releases flock; no database/volume is removed or replaced.
            self.b.remove(self.b.rehearsal)
            self.b.remove(self.b.trial)
            self.b.release_operations()
            if not journal['quiesced']:
                # Lock contention/timeouts before web shutdown must never stop
                # an active browser job or the nightly service.
                return self.finish(journal, 'aborted'), 3
            self.b.acquire_operations(journal['old_image'], wait)
            locked = True
            self.b.stop_web(allow_absent=True)
            self.save(journal, 'rolling_back')
            self.b.select(journal['old_image'])
            self.b.release_operations()
            locked = False
            # Startup and integrity against CURRENT data establish that returning
            # to the previous image is possible, without restoring any backup.
            self.b.trial_start()
            journal.setdefault('readiness', {})['recovery_trial'] = self.b.readiness(self.b.trial, journal['old_image'], journal['old_revision'])
            self.b.remove(self.b.trial)
            self.b.activate()
            journal['readiness']['recovery_web'] = self.b.readiness(self.b.web(), journal['old_image'], journal['old_revision'])
            phase = 'rolled_back' if journal['touched'] else 'aborted'
            result = self.finish(journal, phase)
            return result, 3
        except (Failure, OSError, ValueError, KeyboardInterrupt) as exc:
            # A legacy image ignores the gate. Drain it before stopping; never
            # forcibly terminate a background job even during failed recovery.
            self.b.maintenance(True)
            try:
                self.b.remove(self.b.trial)
                if not locked:
                    self.b.release_operations()
                    self.b.acquire_operations(journal['old_image'], wait)
                    locked = True
                if locked:
                    self.b.stop_web(allow_absent=True)
                self.b.release_operations()
            except (Failure, OSError):
                pass
            journal['recovery_reason'] = exc.reason if isinstance(exc, Failure) else 'recovery_interrupted'
            journal['recovery_diagnostics'] = exc.diagnostics() if isinstance(exc, Failure) else {}
            if isinstance(exc, Failure):
                journal.update(exc.diagnostics())
            self.save(journal, 'recovery_required')
            return {'phase': 'recovery_required', 'transaction': journal['id'],
                    'reason': journal['recovery_reason'],
                    'deployment_reason': journal.get('reason'),
                    'recovery_reason': journal['recovery_reason'],
                    'deployment_diagnostics': journal.get('deployment_diagnostics'),
                    'recovery_diagnostics': journal['recovery_diagnostics'],
                    **(exc.diagnostics() if isinstance(exc, Failure) else {})}, 4


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    deploy = commands.add_parser('deploy')
    deploy.add_argument('--image', required=True)
    deploy.add_argument('--revision', required=True)
    deploy.add_argument('--wait', type=int, default=60, choices=range(1, 601), metavar='1..600')
    commands.add_parser('status')
    commands.add_parser('recover')
    commands.add_parser('nightly')
    try:
        args = parser.parse_args(argv)
    except Failure as exc:
        print(json.dumps({'phase': 'rejected', 'reason': exc.reason}))
        return exc.code
    try:
        if os.geteuid() != 0:
            raise Failure('owner_root_invocation_required', 2)
        os.umask(0o077)
        backend = Docker()
        protected(Path(__file__))
        protected(backend.state)
        # Convert TERM into recoverable control flow. KILL/power loss is handled
        # by the durable journal + persistent gate, never by optimistic cleanup.
        def interrupted(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
        if args.command == 'status':
            print(json.dumps(Engine(backend).status(), sort_keys=True))
            return 0
        with host_lock(backend.state / 'deployment.lock', shared=args.command == 'nightly'):
            engine = Engine(backend)
            if args.command == 'nightly':
                if backend.gate.exists() or (engine.load() and engine.load()['phase'] not in TERMINAL):
                    raise Failure('maintenance_in_progress', 75)
                backend.preflight()
                # Six-hour systemd timeout owns the batch lifetime. Do not place
                # the utility's shorter deployment timeout around ingestion.
                process = subprocess.Popen(['/usr/bin/docker', 'compose', '--project-name', backend.project,
                    '--project-directory', str(backend.root), '--env-file', str(backend.state / 'release.env'),
                    *[part for file in backend.files for part in ('-f', str(file))],
                    'run', '--rm', '--no-deps', '--pull', 'never', '--name', backend.job, 'nightly'],
                    cwd=backend.root, env={'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                code = process.wait()
                result = {'phase': 'nightly_finished', 'exit_code': code}
            elif args.command == 'recover':
                result, code = engine.recover()
            else:
                result, code = engine.deploy(args.image, args.revision, args.wait)
        print(json.dumps(result, sort_keys=True))
        return code
    except Failure as exc:
        print(json.dumps({'phase': 'rejected', 'reason': exc.reason, **exc.diagnostics()}))
        return exc.code
    except (OSError, ValueError, KeyError, KeyboardInterrupt):
        print(json.dumps({'phase': 'failed', 'reason': 'operator_inspection_required'}))
        return 4


if __name__ == '__main__':
    sys.exit(main())
