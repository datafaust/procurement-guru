"""Deployment state machine uses disposable SQLite and a deterministic host fake."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from procurement_guru.db import Database
from procurement_guru.maintenance import active

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/deploy-production.py'
spec = importlib.util.spec_from_file_location('deployment', SCRIPT)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
NEW = d.REPOSITORY + '@sha256:' + 'a' * 64
REV = '1' * 40


def labels(revision=REV):
    return {'org.opencontainers.image.source': 'https://github.com/datafaust/procurement-guru',
            'org.opencontainers.image.revision': revision, d.CONTRACT_LABEL: d.CONTRACT,
            d.MAINTENANCE_LABEL: '1'}


class Fake:
    trial = 'trial'
    rehearsal = 'rehearsal'

    def __init__(self, root):
        self.state = root
        self.gate = root / 'gate' / 'maintenance'
        self.gate.parent.mkdir()
        self.image = d.BASELINE_IMAGE
        self.live_image = self.image
        self.running = True
        self.exists = True
        self.active = True
        self.enabled = 'enabled'
        self.fail = None
        self.calls = []
        self.database = root / 'production.sqlite3'
        with Database(str(self.database)) as db:
            db.connection.execute('CREATE TABLE preservation(value TEXT)')
            db.connection.execute("INSERT INTO preservation VALUES ('owner data')")
            db.connection.commit()
        self.locked = False
        self.busy = False
        self.ingestion = False
        self.candidate_writes = False

    def call(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise d.Failure(name + '_failed')

    def preflight(self): self.call('preflight')
    def current(self): return self.live_image, d.BASELINE_REVISION
    def metadata(self, image, pull=False):
        return labels(d.BASELINE_REVISION if image == d.BASELINE_IMAGE else REV)
    def snapshot(self, directory): return {}
    def configuration_matches(self, journal): self.call('configuration_matches')

    def scheduler(self):
        if self.ingestion:
            raise d.Failure('scheduler_or_ingestion_busy', 75)
        return {'ActiveState': 'active' if self.active else 'inactive', 'UnitFileState': self.enabled}

    def inhibit(self):
        self.call('inhibit')
        self.active = False

    def restore_scheduler(self, state):
        self.call('restore_scheduler')
        assert self.gate.exists()
        assert self.enabled == state['UnitFileState']
        self.active = state['ActiveState'] == 'active'

    def maintenance(self, enabled):
        if enabled: self.gate.touch()
        else: self.gate.unlink(missing_ok=True)

    def acquire_operations(self, image, wait):
        self.call('acquire_operations')
        if self.busy:
            raise d.Failure('background_operation_busy', 75)
        self.locked = True

    def release_operations(self): self.locked = False

    def stop_web(self, *, allow_absent=False):
        self.call('stop_web')
        assert self.locked, 'Never forcibly interrupt a background job'
        if not self.exists and not allow_absent:
            raise d.Failure('expected_one_web_container')
        self.running = False

    def backup(self, destination):
        self.call('backup')
        assert not self.running and self.locked
        with sqlite3.connect(self.database) as source, sqlite3.connect(destination) as target:
            source.backup(target)
        return d.verify_backup(destination)

    def rehearse(self, image, backup): self.call('rehearse')
    def select(self, image): self.image = image
    def trial_start(self):
        self.call('candidate_start' if self.image == NEW else 'rollback_start')
        assert not self.running
        if self.candidate_writes and self.image == NEW:
            with sqlite3.connect(self.database) as db:
                db.execute("INSERT INTO preservation VALUES ('committed by candidate')")

    def readiness(self, container, image, revision):
        self.call(('candidate_' if image == NEW else 'rollback_') + 'readiness')
        assert self.gate.exists()

    def remove(self, name): self.call('remove_' + name)
    def activate(self):
        self.call('activate')
        self.live_image = self.image
        self.running = True
        self.exists = True
    def web(self): return 'web'


@pytest.fixture
def host(tmp_path):
    return Fake(tmp_path)


def deploy(host):
    return d.Engine(host).deploy(NEW, REV, wait=1)


def test_success_and_private_durable_journal(host):
    result, code = deploy(host)
    assert code == 0 and result['phase'] == 'succeeded'
    assert host.running and host.live_image == NEW and host.active
    assert not host.gate.exists() and not host.locked
    journal = d.Engine(host).load()
    assert (Path(journal['directory']) / 'journal.json').exists()
    assert len(journal['backup_sha256']) == 64
    assert d.Engine(host).path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize('failure', ['candidate_start', 'candidate_readiness'])
def test_automatic_legacy_rollback_keeps_current_database(host, failure):
    host.fail = failure
    host.candidate_writes = True
    result, code = deploy(host)
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.live_image == d.BASELINE_IMAGE and host.running and host.active
    with sqlite3.connect(host.database) as db:
        values = [r[0] for r in db.execute('SELECT value FROM preservation')]
    assert 'owner data' in values
    if failure == 'candidate_readiness':
        assert 'committed by candidate' in values
    assert host.calls.index('acquire_operations') < host.calls.index('stop_web')
    assert host.calls.index('rollback_readiness') < host.calls.index('activate')


def test_schema_change_rejected_before_candidate_touches_production(host):
    before = host.database.read_bytes()
    host.fail = 'rehearse'
    result, code = deploy(host)
    assert result['phase'] == 'aborted' and code == 3
    assert 'candidate_start' not in host.calls
    assert host.database.read_bytes() == before


def test_failed_backup_never_starts_candidate(host):
    host.fail = 'backup'
    result, code = deploy(host)
    assert code == 3 and result['phase'] == 'aborted'
    assert 'rehearse' not in host.calls and 'candidate_start' not in host.calls


def test_busy_background_operation_is_not_interrupted(host):
    host.busy = True
    result, code = deploy(host)
    assert result['phase'] == 'aborted' and code == 75
    assert 'stop_web' not in host.calls and host.running and host.active


def test_active_ingestion_defers_without_maintenance(host):
    host.ingestion = True
    with pytest.raises(d.Failure) as failure:
        deploy(host)
    assert failure.value.code == 75
    assert not host.gate.exists() and 'stop_web' not in host.calls


@pytest.mark.parametrize('enabled,active', [('enabled', True), ('enabled', False),
    ('disabled', True), ('disabled', False), ('masked', False), ('enabled-runtime', True)])
def test_scheduler_state_preserved(host, enabled, active):
    host.enabled, host.active = enabled, active
    assert deploy(host)[1] == 0
    assert (host.enabled, host.active) == (enabled, active)


def test_recovery_failure_keeps_gate_and_requires_explicit_recovery(host):
    host.fail = 'candidate_readiness'
    original = host.readiness
    def fail_both(*args):
        raise d.Failure('readiness_failed')
    host.readiness = fail_both
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required'
    assert host.gate.exists() and not host.active
    with pytest.raises(d.Failure, match='interrupted_transaction'):
        deploy(host)
    host.fail = None
    host.readiness = original
    result, code = d.Engine(host).recover(wait=1)
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.live_image == d.BASELINE_IMAGE


def test_killed_transaction_is_explicitly_recovered(host, monkeypatch):
    def kill(*args): raise SystemExit(99)
    monkeypatch.setattr(host, 'rehearse', kill)
    with pytest.raises(SystemExit): deploy(host)
    assert host.gate.exists() and not host.running
    journal = d.Engine(host).load()
    assert journal['phase'] == 'rehearsing'
    result, code = d.Engine(host).recover(wait=1)
    assert result['phase'] == 'aborted' and code == 3
    assert host.running and host.active and not host.gate.exists()


def test_recover_interrupted_replacement_without_web_container(host, monkeypatch):
    original = host.activate
    def interrupted_replacement():
        host.exists = False
        host.running = False
        raise SystemExit(99)
    monkeypatch.setattr(host, 'activate', interrupted_replacement)
    before = host.database.read_bytes()
    with pytest.raises(SystemExit):
        deploy(host)
    assert not host.exists and host.gate.exists() and not host.active
    assert d.Engine(host).load()['phase'] == 'activating'
    monkeypatch.setattr(host, 'activate', original)
    result, code = d.Engine(host).recover(wait=1)
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.exists and host.running and host.live_image == d.BASELINE_IMAGE
    assert host.database.read_bytes() == before
    assert 'rollback_readiness' in host.calls
    assert host.active and not host.gate.exists() and not host.locked


def test_stop_web_allows_only_confirmed_absence(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(backend, 'compose', lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 0, '', ''))
    backend.stop_web(allow_absent=True)
    with pytest.raises(d.Failure, match='expected_one_web_container'):
        backend.stop_web()
    def failed_listing(*args, **kwargs):
        raise d.Failure('command_failed')
    monkeypatch.setattr(backend, 'compose', failed_listing)
    with pytest.raises(d.Failure, match='command_failed'):
        backend.stop_web(allow_absent=True)


@pytest.mark.parametrize('problem', ['multiple', 'inspection', 'volume', 'replacement', 'running'])
def test_stop_web_rejects_unsafe_container_states(tmp_path, monkeypatch, problem):
    backend = d.Docker(tmp_path)
    listings = iter(['web-id', 'changed-id' if problem == 'replacement' else 'web-id'])
    stopped = []
    def compose(*args, **kwargs):
        if args[0] == 'stop':
            stopped.append(True)
            output = ''
        else:
            output = 'one\ntwo' if problem == 'multiple' else next(listings)
        return subprocess.CompletedProcess(args, 0, output, '')
    monkeypatch.setattr(backend, 'compose', compose)
    def inspect(*args, **kwargs):
        if problem == 'inspection': raise d.Failure('command_failed')
        return {'State': {'Running': problem == 'running'}, 'Mounts': [
            {'Destination': '/app/data', 'Name': 'wrong' if problem == 'volume' else backend.volume, 'RW': True},
            {'Destination': '/run/config', 'Source': str(tmp_path / 'config'), 'RW': False}]}
    monkeypatch.setattr(backend, 'inspect', inspect)
    reasons = {'multiple': 'expected_one_web_container', 'inspection': 'command_failed',
               'volume': 'production_volume_mismatch', 'replacement': 'web_container_changed',
               'running': 'web_not_quiescent'}
    with pytest.raises(d.Failure, match=reasons[problem]):
        backend.stop_web(allow_absent=True)
    if problem in {'multiple', 'inspection', 'volume'}:
        assert not stopped


def test_concurrent_deployment_and_nightly_lock_rejected(tmp_path):
    path = tmp_path / 'lock'
    with d.host_lock(path):
        with pytest.raises(d.Failure) as failure:
            with d.host_lock(path): pass
        assert failure.value.code == 75
        with pytest.raises(d.Failure):
            with d.host_lock(path, shared=True): pass
    with d.host_lock(path, shared=True):
        with d.host_lock(path, shared=True): pass
        with pytest.raises(d.Failure):
            with d.host_lock(path): pass


@pytest.mark.parametrize('image', ['procurement-guru:local', d.REPOSITORY + ':main',
    'ghcr.io/evil/procurement-guru@sha256:' + 'a'*64, NEW + '\n', NEW + ';id'])
def test_unsafe_image_references_rejected(image):
    with pytest.raises(d.Failure): d.identity(image, REV)


def test_compatibility_requires_contract_not_only_schema():
    metadata = labels()
    metadata.pop(d.CONTRACT_LABEL)
    with pytest.raises(d.Failure): d.compatible(NEW, REV, metadata, candidate=True)
    with pytest.raises(d.Failure): d.compatible(NEW, '2'*40, labels())
    d.compatible(d.BASELINE_IMAGE, d.BASELINE_REVISION, {
        'org.opencontainers.image.source': 'https://github.com/datafaust/procurement-guru',
        'org.opencontainers.image.revision': d.BASELINE_REVISION})
    with pytest.raises(d.Failure):
        d.compatible(d.BASELINE_IMAGE, d.BASELINE_REVISION, {
            'org.opencontainers.image.source': 'https://github.com/datafaust/procurement-guru',
            'org.opencontainers.image.revision': d.BASELINE_REVISION}, candidate=True)


def test_unsafe_permissions_and_symlinks(tmp_path):
    file = tmp_path / 'untrusted'
    file.touch()
    with pytest.raises(d.Failure): d.protected(file)
    link = tmp_path / 'link'
    link.symlink_to('/usr/bin/python3')
    with pytest.raises(d.Failure): d.protected(link)


def test_backup_verification_rejects_unsupported_or_corrupt_database(tmp_path):
    path = tmp_path / 'backup.sqlite3'
    path.write_bytes(b'not a database')
    with pytest.raises(sqlite3.DatabaseError): d.verify_backup(path)
    path.unlink()
    with sqlite3.connect(path) as db: db.execute('PRAGMA user_version=4')
    with pytest.raises(d.Failure, match='backup_schema'): d.verify_backup(path)


def test_command_failure_never_exposes_secrets(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    def failed(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, 'API_KEY=private', 'secret-password')
    monkeypatch.setattr(subprocess, 'run', failed)
    with pytest.raises(d.Failure) as failure:
        backend.docker('inspect', 'example')
    assert str(failure.value) == 'command_failed'


def test_gate_missing_directory_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('PROCUREMENT_GURU_MAINTENANCE_FILE', str(tmp_path / 'absent' / 'maintenance'))
    assert active()
    gate = tmp_path / 'gate'
    gate.mkdir()
    monkeypatch.setenv('PROCUREMENT_GURU_MAINTENANCE_FILE', str(gate / 'maintenance'))
    assert not active()
    (gate / 'maintenance').touch()
    assert active()


@pytest.mark.parametrize('contents', [
    'PROCUREMENT_GURU_IMAGE='+NEW+'\nPROCUREMENT_GURU_CONFIG_DIR=/tmp/evil\nPROCUREMENT_GURU_PORT=5000\n',
    'PROCUREMENT_GURU_IMAGE='+NEW+'\nPROCUREMENT_GURU_CONFIG_DIR=CONFIG\nPROCUREMENT_GURU_PORT=0.0.0.0:5000\n',
    'PROCUREMENT_GURU_IMAGE='+NEW+'\nCOMPOSE_FILE=evil.yaml\n',
])
def test_release_file_rejects_configuration_overrides(tmp_path, contents):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    (backend.state / 'release.env').write_text(contents)
    with pytest.raises(d.Failure): backend.selected()


def test_subprocess_timeout_is_structured_and_secret_free(tmp_path, monkeypatch):
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(['command', 'secret-value'], 1, stderr='private')
    monkeypatch.setattr(subprocess, 'run', timed_out)
    with pytest.raises(d.Failure, match='command_timeout') as failure:
        d.Docker(tmp_path).docker('inspect', 'example')
    assert 'private' not in str(failure.value) and 'secret' not in str(failure.value)


def test_scheduler_restoration_failure_is_not_reported_as_success(host):
    host.fail = 'restore_scheduler'
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required'
    assert host.gate.exists()
    host.fail = None
    assert d.Engine(host).recover()[0]['phase'] == 'rolled_back'


def test_configuration_change_blocks_recovery(host):
    def changed(journal): raise d.Failure('deployment_configuration_changed')
    host.fail = 'candidate_start'
    host.configuration_matches = changed
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required'
    assert host.gate.exists()
    assert 'rollback_start' not in host.calls


def test_first_image_without_contract_is_only_allowed_as_previous(host):
    original = host.metadata
    def legacy_metadata(image, pull=False):
        value = original(image, pull)
        if image == d.BASELINE_IMAGE:
            value.pop(d.CONTRACT_LABEL)
            value.pop(d.MAINTENANCE_LABEL)
        return value
    host.metadata = legacy_metadata
    host.fail = 'candidate_start'
    assert deploy(host)[0]['phase'] == 'rolled_back'


def test_status_remains_available_during_deployment(host):
    with d.host_lock(host.state / 'deployment.lock'):
        assert d.Engine(host).status()['phase'] == 'idle'


def test_invalid_cli_arguments_are_structured_and_not_echoed(capsys):
    assert d.main(['deploy', '--image', 'secret-value']) == 2
    output = capsys.readouterr()
    assert 'invalid_arguments' in output.out and 'secret-value' not in output.out
    assert not output.err


@pytest.fixture
def compose_preflight(tmp_path, monkeypatch):
    """Real Compose rendering of repository files; no daemon or host units used."""
    try:
        version = subprocess.run(['/usr/bin/docker', 'compose', 'version'],
                                 capture_output=True, timeout=10)
    except FileNotFoundError:
        pytest.skip('Docker Compose CLI unavailable')
    if version.returncode:
        pytest.skip('Docker Compose CLI unavailable')
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    backend.gate.parent.mkdir()
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'app.env').write_text('SAM_API_KEY=fixture-secret\n')
    backend.select(d.BASELINE_IMAGE)
    repository = SCRIPT.parents[1]
    backend.files[0].write_text((repository / 'compose.yaml').read_text())
    backend.files[1].write_text(json.dumps({'services': {'nightly': {'command': [
        '--config', '/run/config/nightly-settings.toml', 'nightly',
        '--output-dir', '/app/data/reports']}}}))
    overlay = (repository / 'deploy/production/compose.deployment.yaml').read_text()
    backend.files[2].write_text(overlay.replace('/srv/procurement-guru/deployment/gate',
                                              str(backend.gate.parent)))
    # Host ownership, existing volume inspection and systemd are separate checks.
    # Leave the production preflight and Compose command/rendering intact.
    monkeypatch.setattr(d, 'protected', lambda path: None)
    def inspect(name, kind='container'):
        assert name == backend.volume and kind == 'volume'
        return {'Driver': 'local', 'Options': None}
    monkeypatch.setattr(backend, 'inspect', inspect)
    commands = []
    def run_with_fake_systemd(args, **kwargs):
        commands.append(list(map(str, args)))
        if args[0] == 'systemctl':
            return subprocess.CompletedProcess(args, 0,
                'argv[]=/usr/local/libexec/procurement-guru-deploy nightly', '')
        # The production launcher runs as root with HOME=/root. This fixture is
        # unprivileged and uses an empty HOME so Docker can discover its system
        # Compose plugin without opening root's configuration or user credentials.
        result = subprocess.run(args, cwd=tmp_path,
            env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path), 'LANG': 'C.UTF-8'},
            capture_output=True, text=True, timeout=kwargs.get('timeout', 90))
        if result.returncode:
            raise d.Failure('command_failed')
        return result
    monkeypatch.setattr(backend, 'run', run_with_fake_systemd)
    backend.test_commands = commands
    return backend


def test_preflight_renders_actual_jobs_profile(compose_preflight):
    backend = compose_preflight
    default = json.loads(backend.compose('config', '--format', 'json').stdout)
    assert sorted(default['services']) == ['web']
    jobs = json.loads(backend.compose('--profile', 'jobs', 'config', '--format', 'json').stdout)
    assert sorted(jobs['services']) == ['nightly', 'web']
    assert jobs['services']['nightly']['command'][1] == '/run/config/nightly-settings.toml'
    backend.preflight()
    assert not backend.gate.exists() and not (backend.state / 'transaction.json').exists()
    # Profile activation belongs only to the config inspection. No global flag is
    # added to the command builder used by ps, stop, up and run.
    backend.compose('config', '--format', 'json')
    assert '--profile' not in backend.test_commands[-1]
    assert all('config' in command for command in backend.test_commands if '--profile' in command)


def test_omitted_jobs_profile_reports_safe_preflight_stage(compose_preflight):
    backend = compose_preflight
    compose = backend.compose
    def omit_profile(*args, **kwargs):
        if args[:2] == ('--profile', 'jobs'):
            args = args[2:]
        return compose(*args, **kwargs)
    backend.compose = omit_profile
    with pytest.raises(d.Failure) as failure:
        backend.preflight()
    assert failure.value.reason == 'preflight_failed'
    assert failure.value.code == 4
    assert failure.value.diagnostics() == {
        'stage': 'preflight.compose.services.nightly', 'error_category': 'missing_field'}
    assert 'fixture-secret' not in str(failure.value)


@pytest.mark.parametrize('error,category', [
    (KeyError('private-key'), 'missing_field'),
    (OSError(13, 'secret-path'), 'filesystem_or_process_error'),
    (json.JSONDecodeError('private-text', 'secret-document', 0), 'invalid_json'),
    (UnicodeDecodeError('utf-8', b'private', 0, 1, 'secret'), 'invalid_encoding'),
    (ValueError('secret-value'), 'invalid_value'),
    (TypeError('secret-type'), 'invalid_structure'),
    (IndexError('secret-index'), 'invalid_structure'),
    (KeyboardInterrupt(), 'interrupted'),
])
def test_preflight_errors_identify_stage_without_exception_contents(tmp_path, monkeypatch, error, category):
    monkeypatch.setattr(d, 'protected', lambda path: None)
    backend = d.Docker(tmp_path)
    def failed_inspection(*args, **kwargs): raise error
    monkeypatch.setattr(backend, 'inspect', failed_inspection)
    with pytest.raises(d.Failure) as failure:
        backend.preflight()
    assert failure.value.diagnostics() == {'stage': 'preflight.volume', 'error_category': category}
    assert str(failure.value) == 'preflight_failed'
    assert 'secret' not in json.dumps(failure.value.diagnostics())


@pytest.mark.parametrize('reason,category,code', [
    ('command_failed', 'command_failure', 1), ('command_timeout', 'timeout', 1),
    ('nonlocal_state_volume', 'validation_failed', 2),
])
def test_preflight_domain_failures_retain_reason_and_code(tmp_path, monkeypatch, reason, category, code):
    monkeypatch.setattr(d, 'protected', lambda path: None)
    backend = d.Docker(tmp_path)
    def failed_inspection(*args, **kwargs): raise d.Failure(reason, code)
    monkeypatch.setattr(backend, 'inspect', failed_inspection)
    with pytest.raises(d.Failure) as failure:
        backend.preflight()
    assert failure.value.reason == reason and failure.value.code == code
    assert failure.value.diagnostics() == {'stage': 'preflight.volume', 'error_category': category}


def test_cli_reports_sanitized_preflight_failure_before_transaction(tmp_path, monkeypatch, capsys):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    monkeypatch.setattr(d.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(d.os, 'umask', lambda value: 0o077)
    monkeypatch.setattr(d, 'protected', lambda path: None)
    monkeypatch.setattr(d, 'Docker', lambda: backend)
    def failed_inspection(*args, **kwargs): raise KeyError('secret-key')
    monkeypatch.setattr(backend, 'inspect', failed_inspection)
    assert d.main(['deploy', '--image', NEW, '--revision', REV]) == 4
    output = capsys.readouterr()
    assert json.loads(output.out) == {'phase': 'rejected', 'reason': 'preflight_failed',
        'stage': 'preflight.volume', 'error_category': 'missing_field'}
    assert not output.err and 'secret-key' not in output.out
    assert not backend.gate.exists() and not (backend.state / 'transaction.json').exists()


def test_recovery_preserves_preflight_diagnostics(host):
    host.fail = 'candidate_start'
    attempts = 0
    def preflight():
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            raise d.Failure('preflight_failed', 4, stage='preflight.compose.render',
                            error_category='invalid_json')
    host.preflight = preflight
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required'
    assert result['stage'] == 'preflight.compose.render'
    assert result['error_category'] == 'invalid_json'
    assert d.Engine(host).load()['stage'] == result['stage']
    assert host.gate.exists()


@pytest.mark.parametrize('problem,stage,category', [
    ('none', None, None),
    ('timeout', 'readiness.route', 'http_timeout'),
    ('http', 'readiness.route', 'http_error'),
    ('transport', 'readiness.route', 'transport_error'),
    ('revision', 'readiness.healthz', 'health_mismatch'),
    ('schema', 'readiness.schema', 'schema_mismatch'),
    ('integrity', 'readiness.integrity', 'integrity_failed'),
    ('foreign_keys', 'readiness.foreign_keys', 'foreign_keys_failed'),
    ('sqlite', 'readiness.schema', 'sqlite_error'),
    ('deadline', 'readiness.healthz', 'deadline_exceeded'),
])
def test_readiness_probe_categories_without_secret_output(monkeypatch, capsys, problem, stage, category):
    import sys
    import urllib.error
    import urllib.request
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, *args):
            return json.dumps({'status': 'ok', 'revision': 'wrong' if problem == 'revision' else REV}).encode()
    requests = []
    def urlopen(url, timeout):
        requests.append((url, timeout))
        if url.endswith(':5000/'):
            if problem == 'timeout': raise TimeoutError('private-secret')
            if problem == 'http': raise urllib.error.HTTPError(url, 503, 'private-secret', {}, None)
            if problem == 'transport': raise urllib.error.URLError('private-secret')
        return Response()
    class DB:
        def set_progress_handler(self, *args): pass
        def execute(self, sql):
            if problem == 'sqlite' and sql == 'PRAGMA user_version':
                e = sqlite3.OperationalError('private SQL secret')
                e.sqlite_errorcode, e.sqlite_errorname = sqlite3.SQLITE_BUSY, 'SQLITE_BUSY'
                raise e
            self.sql = sql
            return self
        def fetchone(self):
            if self.sql == 'PRAGMA user_version': return (999 if problem == 'schema' else 3,)
            return (1,)
        def fetchall(self):
            if self.sql == 'PRAGMA integrity_check': return [('private-secret' if problem == 'integrity' else 'ok',)]
            return [(1,)] if problem == 'foreign_keys' else []
        def close(self): pass
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(sqlite3, 'connect', lambda *args, **kwargs: DB())
    monkeypatch.setattr(sys, 'argv', ['probe', REV, 'True', '0' if problem == 'deadline' else '90', '15'])
    if problem == 'none':
        exec(d.READINESS_PROBE, {})
    else:
        with pytest.raises(SystemExit) as stopped:
            exec(d.READINESS_PROBE, {})
        assert stopped.value.code == 1
    output = capsys.readouterr()
    assert 'private' not in output.out and not output.err
    checks = d.probe_diagnostics(output.out)
    assert checks
    if stage:
        assert checks[-1]['stage'] == stage
        assert checks[-1]['error_category'] == category
    else:
        assert all(c['error_category'] == 'ok' for c in checks)
        assert [c.get('route') for c in checks if c['stage'] == 'readiness.route'] == ['/', '/opportunities', '/shortlist', '/operations', '/opportunities/<id>']
    if problem == 'http': assert checks[-1]['http_status'] == 503
    if problem == 'sqlite': assert checks[-1]['sqlite_name'] == 'SQLITE_BUSY'
    assert all(0 < timeout <= 15 for _, timeout in requests)


@pytest.mark.parametrize('payload', [
    'private-secret', '{}', '[]',
    '[{"stage":"private-secret","error_category":"ok","elapsed_seconds":0}]',
    '[{"stage":"readiness.route","route":"/?secret=private","error_category":"ok","elapsed_seconds":0}]',
    '[{"stage":"readiness.route","error_category":"ok","elapsed_seconds":NaN}]',
])
def test_probe_protocol_rejects_untrusted_output(payload):
    assert d.probe_diagnostics(payload) == []


def test_readiness_host_reports_route_and_preserves_deadline(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(backend, 'validate_mounts', lambda *args, **kwargs: None)
    monkeypatch.setattr(backend, 'inspect', lambda *args: {
        'Id': 'same', 'Image': 'same', 'Config': {'Image': NEW},
        'State': {'Running': True, 'Health': {'Status': 'healthy'}}})
    checks = [{'stage': 'readiness.route', 'route': '/', 'error_category': 'http_error',
               'elapsed_seconds': 2.5, 'http_status': 503}]
    def docker(*args, **kwargs):
        assert args[0] == 'exec' and args[-1] == '15'
        assert kwargs['timeout'] <= 180 and kwargs['check'] is False
        return subprocess.CompletedProcess(args, 1, json.dumps(checks), 'private-secret')
    monkeypatch.setattr(backend, 'docker', docker)
    with pytest.raises(d.Failure) as failed:
        backend.readiness('trial', NEW, REV)
    assert failed.value.reason == 'readiness_failed'
    assert failed.value.diagnostics()['route'] == '/'
    assert failed.value.diagnostics()['http_status'] == 503
    assert backend._readiness_deadline is None
    assert 'private-secret' not in json.dumps(failed.value.diagnostics())


def test_command_stage_is_safe_and_overall_deadline_bounds_commands(tmp_path, monkeypatch):
    import time
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 7, 'password=private', 'secret'))
    with pytest.raises(d.Failure) as failed:
        backend.compose('run', '--name', 'private-name', 'web')
    diagnostic = failed.value.diagnostics()
    assert diagnostic['stage'] == 'docker.compose.run' and diagnostic['exit_code'] == 7
    assert 'private' not in json.dumps(diagnostic)
    backend._readiness_deadline = time.monotonic() - 1
    with pytest.raises(d.Failure) as failed:
        backend.docker('exec', 'trial', 'anything')
    assert failed.value.error_category == 'deadline_exceeded'


def test_deployment_and_recovery_failures_remain_separate(host):
    attempts = [0]
    def fail(*args):
        attempts[0] += 1
        if attempts[0] == 1:
            raise d.Failure('readiness_failed', stage='readiness.route', error_category='http_timeout', details={'route': '/', 'elapsed_seconds': 15})
        raise d.Failure('command_failed', stage='docker.compose.run', error_category='command_failure', details={'exit_code': 1})
    host.readiness = fail
    result, code = deploy(host)
    assert code == 4
    assert result['deployment_reason'] == 'readiness_failed'
    assert result['recovery_reason'] == 'command_failed'
    assert result['deployment_diagnostics']['error_category'] == 'http_timeout'
    assert result['recovery_diagnostics']['stage'] == 'docker.compose.run'
    journal = d.Engine(host).load()
    assert journal['reason'] == 'readiness_failed'
    assert journal['recovery_reason'] == 'command_failed'
    result, code = d.Engine(host).recover()
    assert result['deployment_diagnostics'] == journal['deployment_diagnostics']


def test_optional_resource_proposal_only_changes_web_limits(compose_preflight):
    backend = compose_preflight
    backend.files.append(SCRIPT.parents[1] / 'deploy/production/compose.web-resources.example.yaml')
    rendered = json.loads(backend.compose('--profile', 'jobs', 'config', '--format', 'json').stdout)
    web, nightly = (rendered['services'][name] for name in ('web', 'nightly'))
    assert web['cpus'] == 2 and int(web['mem_limit']) == 1024**3
    assert web['tmpfs'] == ['/tmp:size=256m,mode=1777']
    assert nightly['cpus'] == 1 and int(nightly['mem_limit']) == 512*1024**2
    assert nightly['tmpfs'] == ['/tmp:size=64m,mode=1777']


def test_startup_failure_is_distinct_from_route_failure(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(backend, 'validate_mounts', lambda *args, **kwargs: None)
    monkeypatch.setattr(backend, 'inspect', lambda *args: {
        'Id': 'same', 'Image': 'same', 'Config': {'Image': NEW}, 'State': {'Running': False}})
    with pytest.raises(d.Failure) as failed:
        backend.readiness('trial', NEW, REV)
    assert failed.value.reason == 'web_startup_failed'
    assert failed.value.diagnostics() == {'stage': 'readiness.startup', 'error_category': 'container_exited'}


def test_successful_probe_prefix_cannot_skip_routes(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(backend, 'validate_mounts', lambda *args, **kwargs: None)
    monkeypatch.setattr(backend, 'inspect', lambda *args: {
        'Id': 'same', 'Image': 'same', 'Config': {'Image': NEW},
        'State': {'Running': True, 'Health': {'Status': 'healthy'}}})
    checks = [{'stage': 'readiness.healthz', 'route': '/healthz', 'error_category': 'ok', 'elapsed_seconds': 0}]
    monkeypatch.setattr(backend, 'docker', lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 0, json.dumps(checks), 'private'))
    with pytest.raises(d.Failure) as failed:
        backend.readiness('trial', NEW, REV)
    assert failed.value.error_category == 'invalid_probe_output'


def test_previous_utility_journal_recovers_manual_restart_without_losing_new_writes(host):
    # Field set emitted by 3655e5d/f24244b: no readiness or diagnostic fields.
    directory = host.state / 'transactions' / '7a46e3492f0d477daf6659963ef2cfff'
    directory.mkdir(parents=True)
    backup = directory / 'database.sqlite3'
    with sqlite3.connect(host.database) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    journal = dict(id=directory.name, image=NEW, revision=REV,
                   old_image=d.BASELINE_IMAGE, old_revision=d.BASELINE_REVISION,
                   scheduler={'ActiveState': 'active', 'UnitFileState': 'enabled'},
                   touched=True, quiesced=True, directory=str(directory), configuration={},
                   backup_sha256=d.verify_backup(backup), reason='command_failed',
                   recovery_reason='command_failed')
    engine = d.Engine(host)
    engine.save(journal, 'recovery_required')
    host.maintenance(True)
    # Original image is already serving; later owner/nightly writes must survive.
    with sqlite3.connect(host.database) as db:
        db.execute("INSERT INTO preservation VALUES ('committed after manual restart')")
    backup_bytes = backup.read_bytes()
    result, code = engine.recover()
    assert code == 3 and result['phase'] == 'rolled_back'
    assert result['transaction'] == directory.name
    assert result['deployment_reason'] == 'command_failed'
    assert result['deployment_diagnostics'] is None
    assert set(engine.load()['readiness']) == {'recovery_trial', 'recovery_web'}
    assert host.running and host.live_image == d.BASELINE_IMAGE and host.active
    assert not host.gate.exists()
    assert backup.read_bytes() == backup_bytes
    with sqlite3.connect(host.database) as db:
        assert db.execute("SELECT count(*) FROM preservation WHERE value='committed after manual restart'").fetchone()[0] == 1
