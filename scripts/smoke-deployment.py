#!/usr/bin/env python3
"""Opt-in disposable Docker exercise. No systemd, credentials or production state.

Uses local builds instead of GHCR digest pulls; image admission has separate unit
tests. Only containers/volume in a random pg-deploy-smoke-* project are removed.
"""
import importlib.util
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

spec = importlib.util.spec_from_file_location('deployment', Path(__file__).with_name('deploy-production.py'))
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
NEW = d.REPOSITORY + '@sha256:' + 'a' * 64
REV = '1' * 40


class Disposable(d.Docker):
    images = {d.BASELINE_IMAGE: 'procurement-guru:m6-baseline', NEW: 'procurement-guru:m6-candidate'}

    def __init__(self, root):
        super().__init__(root)
        self.project = 'pg-deploy-smoke-' + uuid.uuid4().hex[:10]
        self.volume = self.project + '_state'
        self.guard = self.project + '-lock'
        self.trial = self.project + '-trial'
        self.rehearsal = self.project + '-rehearsal'
        self.job = self.project + '-nightly'
        self.active = True
        self.fail_candidate = False
        self.schema_change = False
        self.fail_start = False
        self.files = [root / 'compose.json']

    def run(self, args, **kwargs):
        # Use the current local Docker context; no root or host services required.
        try:
            result = subprocess.run(list(map(str, args)), cwd=self.root, capture_output=True,
                                    text=True, timeout=kwargs.get('timeout', 90))
        except subprocess.TimeoutExpired:
            raise d.Failure('command_timeout') from None
        if kwargs.get('check', True) and result.returncode:
            # Disposable fixtures contain no credentials. Show failure category,
            # not raw Docker output, just as the production utility does.
            raise d.Failure('disposable_command_failed')
        return result

    def docker(self, *args, **kwargs):
        if (self.fail_candidate and self.chosen == NEW and len(args) > 4
                and args[0] == 'exec' and args[4] == d.READINESS_PROBE):
            # Exercise a real HTTP error through the production probe/parser.
            args = (*args[:4], args[4].replace('for path, label in routes:',
                "routes = [('/__synthetic_readiness_failure__', '/opportunities')]\nfor path, label in routes:"), *args[5:])
        return super().docker(*[self.images.get(str(arg), arg) for arg in args], **kwargs)

    def select(self, image):
        self.chosen = image
        d.atomic(self.state / 'release.env', 'PROCUREMENT_GURU_IMAGE=' + self.images[image] + '\n')

    def selected(self): return self.chosen
    def metadata(self, image, pull=False): return self.inspect(image, 'image')['Config']['Labels']

    def current(self):
        item = self.inspect(self.web())
        assert item['Config']['Image'] == self.images[self.chosen]
        self.validate_mounts(item['Id'])
        return self.chosen, self.metadata(self.chosen)['org.opencontainers.image.revision']

    def preflight(self):
        assert self.project.startswith('pg-deploy-smoke-')
        assert self.volume == self.project + '_state'

    def configuration_matches(self, journal):
        # Production rejects user-owned paths. This explicitly disposable harness
        # instead verifies fixture hashes, without weakening the production check.
        for filename, digest in journal['configuration'].items():
            assert hashlib.sha256(Path(filename).read_bytes()).hexdigest() == digest

    def scheduler(self): return {'ActiveState': 'active' if self.active else 'inactive', 'UnitFileState': 'enabled'}
    def inhibit(self): self.active = False
    def restore_scheduler(self, state): self.active = state['ActiveState'] == 'active'

    def readiness(self, container, image, revision):
        if self.fail_candidate and image == NEW:
            # A committed write made before failure must survive image rollback.
            self.docker('exec', container, 'python', '-c',
                "import sqlite3; d=sqlite3.connect('/app/data/procurement.sqlite3'); "
                "d.execute(\"INSERT INTO preservation VALUES ('candidate write')\"); d.commit()")
        return super().readiness(container, self.images[image], revision)

    def rehearse(self, image, backup):
        if self.schema_change:
            # A synthetic candidate declares a future supported schema. Its actual
            # initialization is rejected with an unchanged, healthy input backup.
            super().rehearse('procurement-guru:m6-schema-change', backup)
        else:
            super().rehearse(image, backup)

    def trial_start(self):
        if self.fail_start and self.chosen == NEW:
            self.compose('run', '-d', '--no-deps', '--name', self.trial,
                         '--entrypoint', 'python', 'web', '-c', 'raise SystemExit(1)')
        else:
            super().trial_start()


def check_data(backend, expected):
    code = """import json,sqlite3
with sqlite3.connect('file:/app/data/procurement.sqlite3?mode=ro',uri=True) as d:
    assert d.execute('PRAGMA user_version').fetchone()[0]==3
    print(json.dumps([r[0] for r in d.execute('SELECT value FROM preservation')]))
"""
    code += '\nassert d.execute("SELECT count(*) FROM opportunities").fetchone()[0] == ' + str(backend.opportunity_count) + '\n'
    code += 'assert tuple(d.execute("SELECT state,notes,next_action FROM reviews WHERE opportunity_id=1").fetchone()) == ("shortlisted","Synthetic reviewer decision","Read synthetic package")\n'
    values = json.loads(backend.docker('exec', backend.web(), 'python', '-c', code).stdout)
    assert values == expected


def missing_web_recovery(backend, expected):
    original = backend.activate
    def interrupted_replacement():
        backend.docker('rm', '-f', backend.web())
        assert not backend.compose('ps', '--all', '--quiet', 'web').stdout.strip()
        raise SystemExit(99)
    backend.activate = interrupted_replacement
    try:
        try:
            d.Engine(backend).deploy(NEW, REV, wait=2)
        except SystemExit as exc:
            assert exc.code == 99
        else:
            raise AssertionError('Expected interrupted container replacement')
    finally:
        backend.activate = original
    assert d.Engine(backend).load()['phase'] == 'activating'
    assert backend.gate.exists() and not backend.active
    result, code = d.Engine(backend).recover(wait=2)
    assert code == 3 and result['phase'] == 'rolled_back', result
    backend.readiness(backend.web(), d.BASELINE_IMAGE, d.BASELINE_REVISION)
    check_data(backend, expected)
    assert backend.active and not backend.gate.exists()
    print('PASS: interrupted replacement with no web recovers previous image, volume, data and scheduler')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--performance-only', action='store_true', help='Deployment/readiness and benchmarks only; skip injected rollback cases')
    parser.add_argument('--opportunities', type=int, default=10000, help='Synthetic opportunities; default 10000')
    parser.add_argument('--resources', choices=('current', 'proposed'), default='current')
    parser.add_argument('--missing-web-only', action='store_true', help='Run only the missing-container recovery regression')
    args = parser.parse_args()
    dockerfile = '''FROM procurement-guru:m6-candidate
USER root
RUN python -c "from pathlib import Path; import procurement_guru.db as d; p=Path(d.__file__); p.write_text(p.read_text().replace('SCHEMA_VERSION = 3','SCHEMA_VERSION = 4'))"
USER 10001:10001
'''
    if not args.missing_web_only and not args.performance_only:
        subprocess.run(['/usr/bin/docker', 'build', '-q', '-t', 'procurement-guru:m6-schema-change', '-'],
                       input=dockerfile, text=True, stdout=subprocess.DEVNULL, check=True, timeout=120)
    with tempfile.TemporaryDirectory(prefix='pg-deploy-smoke-') as temporary:
        root = Path(temporary)
        os.chmod(root, 0o755)
        backend = Disposable(root)
        backend.opportunity_count = args.opportunities
        backend.state.mkdir()
        backend.gate.parent.mkdir(mode=0o755)
        config = root / 'config'
        config.mkdir(mode=0o755)
        (config / 'app.env').write_text('')
        (config / 'settings.toml').write_text('[assessment]\nreport_dir="/app/data/reports"\n')
        app = {'image': '${PROCUREMENT_GURU_IMAGE}', 'user': '10001:10001',
            'read_only': True, 'tmpfs': ['/tmp:size=' + ('64m' if args.resources == 'current' else '256m') + ',mode=1777'], 'cap_drop': ['ALL'],
            'mem_limit': '512m' if args.resources == 'current' else '1g',
            'cpus': 1.0 if args.resources == 'current' else 2.0,
            'pids_limit': 128, 'init': True,
            'security_opt': ['no-new-privileges:true'], 'stop_grace_period': '40s',
            'healthcheck': {'interval': '1s', 'timeout': '5s', 'start_period': '1s', 'retries': 3},
            'environment': {'PROCUREMENT_GURU_DB': d.DATABASE,
                'PROCUREMENT_GURU_CONFIG': '/run/config/settings.toml',
                'PROCUREMENT_GURU_ENV_FILE': '/run/config/app.env',
                'PROCUREMENT_GURU_MAINTENANCE_FILE': '/run/pg-deployment/maintenance'},
            'volumes': ['state:/app/data', str(config)+':/run/config:ro',
                        str(backend.gate.parent)+':/run/pg-deployment:ro']}
        backend.files[0].write_text(json.dumps({'services': {'web': app}, 'volumes': {'state': {}}}))
        backend.select(d.BASELINE_IMAGE)
        try:
            backend.compose('run', '--rm', '--no-deps', '--entrypoint', 'procurement-guru', 'web', 'init-db')
            source = Path(__file__).with_name('representative-workload.py').read_text().split("\nif __name__ == '__main__':")[0]
            seed_code = source + '\nprint(json.dumps(seed("/app/data/procurement.sqlite3", ' + str(args.opportunities) + ')))'
            result = backend.compose('run', '--rm', '--no-deps', '--entrypoint', 'python', 'web', '-c', seed_code, timeout=300)
            print('Synthetic workload:', result.stdout.strip(), flush=True)
            backend.activate()
            baseline_checks = backend.readiness(backend.web(), d.BASELINE_IMAGE, d.BASELINE_REVISION)
            print('Baseline routes:', json.dumps(baseline_checks), flush=True)
            backend.docker('exec', backend.web(), 'python', '-c',
                "import sqlite3; d=sqlite3.connect('/app/data/procurement.sqlite3'); "
                "d.execute('CREATE TABLE preservation(value TEXT)'); "
                "d.execute(\"INSERT INTO preservation VALUES ('owner data')\"); d.commit()")
            if args.missing_web_only:
                missing_web_recovery(backend, ['owner data'])
                return
            # Bootstrap from an image which does not know the maintenance gate.
            result, code = d.Engine(backend).deploy(NEW, REV, wait=2)
            assert code == 0, result
            check_data(backend, ['owner data'])
            print('Candidate readiness:', json.dumps(d.Engine(backend).load().get('readiness')), flush=True)
            reference = (Path(__file__).resolve().parents[1] / 'tests/fixtures/explorer_baseline.py').read_text()
            benchmark_code = source + '\nbenchmark("/app/data/procurement.sqlite3", ' + repr(reference) + ')'
            measured = backend.docker('exec', backend.web(), 'python', '-c', benchmark_code, timeout=180)
            print('Resources:', args.resources, '\n' + measured.stdout, flush=True)
            assert backend.active and not backend.gate.exists()
            print('PASS: legacy bootstrap, real backup/rehearsal, deployment and route readiness', flush=True)
            if args.performance_only:
                return
            # Return to the real legacy build for a second bootstrap with failure.
            backend.select(d.BASELINE_IMAGE)
            backend.activate()
            backend.fail_candidate = True
            result, code = d.Engine(backend).deploy(NEW, REV, wait=2)
            assert code == 3 and result['phase'] == 'rolled_back', result
            check_data(backend, ['owner data', 'candidate write'])
            diagnostic = result['deployment_diagnostics']
            assert diagnostic['error_category'] == 'http_error' and diagnostic['http_status'] == 404
            assert diagnostic['route'] == '/opportunities'
            print('Injected readiness diagnostic:', json.dumps(diagnostic), flush=True)
            assert backend.active and not backend.gate.exists()
            print('PASS: automatic legacy image rollback preserves committed candidate writes')
            backend.fail_candidate = False
            backend.schema_change = True
            result, code = d.Engine(backend).deploy(NEW, REV, wait=2)
            assert code == 3 and result['phase'] == 'aborted', result
            check_data(backend, ['owner data', 'candidate write'])
            print('PASS: schema-changing candidate rejected before touching production fixture')
            backend.schema_change = False
            backend.fail_start = True
            result, code = d.Engine(backend).deploy(NEW, REV, wait=2)
            assert code == 3 and result['phase'] == 'rolled_back', result
            check_data(backend, ['owner data', 'candidate write'])
            print('PASS: failed candidate startup automatically rolls back to legacy image')
            backend.fail_start = False
            missing_web_recovery(backend, ['owner data', 'candidate write'])
        finally:
            for name in (backend.guard, backend.trial, backend.rehearsal):
                backend.remove(name)
            # This project and volume are constructed above, never supplied by a user.
            assert backend.project.startswith('pg-deploy-smoke-')
            backend.compose('down', '--volumes', '--remove-orphans')


if __name__ == '__main__':
    main()
