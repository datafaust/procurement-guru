#!/usr/bin/env python3
"""Prepare/verify user units; install disabled by default, enable only on explicit request.

No shell evaluation, credential copying, ingestion or implicit quota renewal.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

UNIT_NAMES = ('procurement-guru-nightly.service', 'procurement-guru-nightly.timer')
ROOT = Path(__file__).resolve().parents[1]


def quote(value, *, command=False):
    value = str(value)
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('Paths must not contain control characters')
    value = value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    if command:
        value = value.replace('$', '$$')
    return '"' + value + '"'


def absolute(value):
    # Do not resolve the final Python symlink: its venv path determines sys.prefix.
    return Path(os.path.abspath(Path(value).expanduser()))


def prepare(project, python, config, env_file, database, reports, destination):
    project = absolute(project)
    python, config, env_file = map(absolute, (python, config, env_file))
    database, reports, destination = map(absolute, (database, reports, destination))
    for path in (python, config, env_file, project/'src/procurement_guru/nightly.py'):
        if not path.is_file():
            raise ValueError(f'Required runtime file is missing: {path}')
    if not os.access(python, os.X_OK):
        raise ValueError('Selected Python is not executable')
    # Validate all strings before writing anything, including otherwise-unused parent paths.
    for path in (project, python, config, env_file, database, reports, destination):
        quote(path)
    if destination.resolve() == unit_directory().resolve():
        raise ValueError('Prepare units in a separate staging directory before installation')
    # WorkingDirectory is a scalar path, not an ExecStart/Environment token list.
    replacements = dict(PROJECT=str(project).replace('%', '%%'), PYTHONPATH=quote('PYTHONPATH='+str(project/'src')),
        ENV_FILE=quote('PROCUREMENT_GURU_ENV_FILE='+str(env_file)),
        COMMAND=' '.join(quote(part, command=True) for part in (
            python, '-m', 'procurement_guru.cli', '--config', config, '--db', database,
            'nightly', '--output-dir', reports)))
    # Preflight is read-only: validate imports/config/profile, without creating a DB or connector.
    environment = os.environ.copy()
    for key in ('PROCUREMENT_GURU_CONFIG','PROCUREMENT_GURU_DB','PROCUREMENT_GURU_PROFILE',
                'SAM_API_KEY','SOCRATA_APP_TOKEN','DELAWARE_SOCRATA_APP_TOKEN',
                'MONTGOMERY_SOCRATA_APP_TOKEN','PYTHON_DOTENV_DISABLED'):
        environment.pop(key, None)
    environment.update(PYTHONPATH=str(project/'src'), PROCUREMENT_GURU_ENV_FILE=str(env_file),
                       PYTHONDONTWRITEBYTECODE='1')
    validation = '''
import sys
from pathlib import Path
from procurement_guru import cli
from procurement_guru.config import load_settings, load_nightly_settings
from procurement_guru.connectors.registry import LIVE_SOURCES
from procurement_guru.profile import load_profile
if sys.version_info < (3, 11):
    raise ValueError('Python 3.11+ required')
if Path(cli.__file__).resolve() != (Path(sys.argv[2])/'src/procurement_guru/cli.py').resolve():
    raise ValueError('Runtime imported a different checkout')
settings = load_settings(sys.argv[1], source=None)
load_profile(settings.profile)
nightly = load_nightly_settings(sys.argv[1])
for source in nightly.sources or LIVE_SOURCES:
    load_settings(sys.argv[1], source=source)
'''
    checked = subprocess.run([str(python), '-c', validation, str(config), str(project)], cwd=project,
        env=environment, capture_output=True, text=True)
    if checked.returncode:
        # Imports/config may contain sensitive text; do not echo raw traceback or environment.
        raise ValueError('Runtime preflight failed; verify Python dependencies, configuration and profile with the CLI')
    destination.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in UNIT_NAMES:
        template = (ROOT/'deploy/systemd'/f'{name}.in').read_text()
        for key, value in replacements.items():
            template = template.replace('@'+key+'@', value)
        path = destination/name
        atomic_write(path, template)
        paths.append(path)
    subprocess.run(['systemd-analyze', '--user', 'verify', *map(str, paths)], check=True)
    return paths


def atomic_write(path, content):
    if path.is_symlink():
        raise ValueError('Refusing to overwrite a symbolic link')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def unit_directory():
    return absolute(os.environ.get('XDG_CONFIG_HOME', str(Path.home()/'.config')))/'systemd/user'


def install(paths, enable=False):
    directory = unit_directory()
    subprocess.run(['systemctl','--user','show','--property=Version','--value'],
                   capture_output=True,text=True,check=True)
    # Include activating/deactivating states: is-active alone can miss those.
    for name in UNIT_NAMES:
        state = subprocess.run(['systemctl','--user','show',name,'--property=ActiveState','--value'],
                               capture_output=True,text=True)
        if state.stdout.strip() not in {'inactive','failed'}:
            raise ValueError('Existing nightly unit is running or its state is unknown; disable the timer and wait for the service before updating')
    enabled = subprocess.run(['systemctl','--user','is-enabled',UNIT_NAMES[1]],
                             capture_output=True,text=True)
    if enabled.returncode == 0:
        raise ValueError('Existing nightly timer is enabled; disable it before updating')
    if enable:
        linger = subprocess.run(['loginctl','show-user',str(os.getuid()),'--property=Linger','--value'],
                                capture_output=True,text=True,check=True)
        if linger.stdout.strip() != 'yes':
            raise ValueError('Unattended scheduling requires lingering; run loginctl enable-linger for this user first')
    directory.mkdir(parents=True, exist_ok=True)
    for source in paths:
        target = directory/source.name
        atomic_write(target, source.read_text())
    subprocess.run(['systemctl','--user','daemon-reload'],check=True)
    if enable:
        subprocess.run(['systemctl','--user','enable','--now',UNIT_NAMES[1]],check=True)
    return directory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', default=str(ROOT))
    parser.add_argument('--python', required=True, help='Absolute path to the runtime venv Python')
    parser.add_argument('--config', required=True)
    parser.add_argument('--env-file', required=True, help='Private dotenv file, or an explicit empty file for keyless sources')
    parser.add_argument('--db', required=True, help='Existing operational path or separate validation database')
    parser.add_argument('--reports', required=True)
    parser.add_argument('--output-dir', default=str(ROOT/'data/systemd'))
    parser.add_argument('--install', action='store_true', help='Install user units without starting them')
    parser.add_argument('--enable', action='store_true', help='With --install, enable/start timer; may trigger a catch-up run')
    args = parser.parse_args(argv)
    if args.enable and not args.install:
        parser.error('--enable requires --install')
    try:
        paths = prepare(args.project_root, args.python, args.config, args.env_file,
                        args.db, args.reports, args.output_dir)
        for path in paths:
            print('Verified:', path)
        if args.install:
            print('Installed:', install(paths,args.enable))
            print('Timer enabled' if args.enable else 'Timer remains disabled; no ingestion was started')
        else:
            print('Prepared only; no user units installed and no ingestion started')
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'Systemd preparation failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
