"""Offline installer regressions; tests never install/start host systemd units."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('systemd_installer', ROOT/'scripts/install-nightly-systemd.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@pytest.fixture
def inputs(tmp_path):
    config = tmp_path/'settings.toml'
    config.write_text('[nightly]\nsources=["passport"]\n[passport]\nbulk_file='+
                      json.dumps(str(ROOT/'tests/fixtures/passport_sample.js'))+'\n')
    env_file = tmp_path/'private.env'
    env_file.write_text('SAM_API_KEY=not-a-real-secret-123\n')
    return dict(project=ROOT, python=sys.executable, config=config, env_file=env_file,
                database=tmp_path/'test.sqlite3', reports=tmp_path/'reports', destination=tmp_path/'units')


def prepare(inputs):
    if not shutil.which('systemd-analyze'):
        pytest.skip('systemd-analyze unavailable')
    return installer.prepare(**inputs)


def test_verified_units_read_only_and_no_secrets(inputs):
    paths = prepare(inputs)
    service, timer = [p.read_text() for p in paths]
    assert not inputs['database'].exists() and not inputs['reports'].exists()
    assert 'not-a-real-secret-123' not in service
    assert str(inputs['env_file']) in service
    assert str(installer.absolute(inputs['python'])) in service  # Preserve the venv launcher, not its resolved target.
    assert 'Type=oneshot' in service and 'Restart=no' in service
    assert 'TimeoutStartSec=6h' in service and 'TimeoutStopSec=30s' in service
    assert 'SuccessExitStatus' not in service  # Exit 3 must remain visible as a partial/failing run.
    assert 'StandardOutput=journal' in service and 'UMask=0077' in service
    assert 'OnCalendar=*-*-* 23:00:00 America/New_York' in timer
    assert 'Persistent=true' in timer and 'RandomizedDelaySec=0' in timer
    assert 'WakeSystem=false' in timer


def test_spaces_percent_dollar_and_quotes_in_paths_verify(inputs, tmp_path):
    alias = tmp_path/'project % $ "alias"'
    alias.symlink_to(ROOT,target_is_directory=True)
    special = tmp_path/'config % $ "file".toml'
    special.write_text(inputs['config'].read_text())
    inputs.update(project=alias,config=special,destination=tmp_path/'unit files % $')
    paths=prepare(inputs)
    text=paths[0].read_text()
    assert '%%' in text and '$$' in text and '\\"' in text
    assert not inputs['database'].exists()


@pytest.mark.parametrize('key', ['python','config','env_file','project'])
def test_missing_runtime_rejected_without_files(inputs,key,tmp_path):
    inputs[key]=tmp_path/'missing'
    with pytest.raises(ValueError,match='missing'):
        installer.prepare(**inputs)
    assert not inputs['destination'].exists() and not inputs['database'].exists()


def test_invalid_configuration_preflight_never_exposes_content(inputs):
    inputs['config'].write_text('[nightly]\nsources=["not-a-real-secret-123"]\n')
    with pytest.raises(ValueError,match='Runtime preflight') as exc:
        installer.prepare(**inputs)
    assert 'not-a-real-secret-123' not in str(exc.value)
    assert not inputs['destination'].exists()


def test_env_is_read_as_data_not_executed(inputs,tmp_path):
    marker=tmp_path/'executed'
    inputs['env_file'].write_text('SAM_API_KEY=$(touch '+str(marker)+')\n')
    prepare(inputs)
    assert not marker.exists()


def test_control_characters_and_direct_install_directory_rejected(inputs,tmp_path,monkeypatch):
    with pytest.raises(ValueError,match='control'):
        installer.quote('path\nExecStart=bad')
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    inputs['destination']=installer.unit_directory()
    with pytest.raises(ValueError,match='staging'):
        installer.prepare(**inputs)
    assert not inputs['destination'].exists()


def mock_manager(monkeypatch,tmp_path, *, state='inactive', enabled=False, linger='yes'):
    calls=[]
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'user-config'))
    def run(args, **kwargs):
        calls.append(args)
        output=''
        code=0
        if '--property=Version' in args:
            output='255\n'
        elif '--property=ActiveState' in args:
            output=state+'\n'
        elif 'is-enabled' in args:
            output='enabled\n' if enabled else 'disabled\n'
            code=0 if enabled else 1
        elif args[0]=='loginctl':
            output=linger+'\n'
        return subprocess.CompletedProcess(args,code,output,'')
    monkeypatch.setattr(installer.subprocess,'run',run)
    return calls


def staged(tmp_path):
    directory=tmp_path/'staged'
    directory.mkdir()
    paths=[]
    for name in installer.UNIT_NAMES:
        path=directory/name
        path.write_text('[Unit]\nDescription=Offline install test\n')
        paths.append(path)
    return paths


def test_install_disabled_and_idempotent_without_start(tmp_path,monkeypatch):
    paths=staged(tmp_path)
    calls=mock_manager(monkeypatch,tmp_path)
    directory=installer.install(paths)
    installer.install(paths)
    assert {p.name for p in directory.iterdir()}==set(installer.UNIT_NAMES)
    assert not any('start' in args or 'enable' in args for args in calls)
    assert sum('daemon-reload' in args for args in calls)==2
    assert all(p.stat().st_mode & 0o077 == 0 for p in directory.iterdir())


@pytest.mark.parametrize('state',['active','activating','deactivating','reloading'])
def test_running_unit_cannot_be_overwritten(tmp_path,monkeypatch,state):
    paths=staged(tmp_path)
    mock_manager(monkeypatch,tmp_path,state=state)
    with pytest.raises(ValueError,match='running'):
        installer.install(paths)
    assert not installer.unit_directory().exists()


def test_enabled_timer_and_missing_linger_block_install(tmp_path,monkeypatch):
    paths=staged(tmp_path)
    mock_manager(monkeypatch,tmp_path,enabled=True)
    with pytest.raises(ValueError,match='enabled'):
        installer.install(paths)
    assert not installer.unit_directory().exists()
    mock_manager(monkeypatch,tmp_path,linger='no')
    with pytest.raises(ValueError,match='lingering'):
        installer.install(paths,enable=True)
    assert not installer.unit_directory().exists()


def test_explicit_enable_runs_only_timer_after_reload(tmp_path,monkeypatch):
    paths=staged(tmp_path)
    calls=mock_manager(monkeypatch,tmp_path)
    installer.install(paths,enable=True)
    assert calls[-1]==['systemctl','--user','enable','--now',installer.UNIT_NAMES[1]]
    assert calls[-2]==['systemctl','--user','daemon-reload']
    assert not any(args[-1]==installer.UNIT_NAMES[0] and 'start' in args for args in calls)


def test_cli_enable_requires_install():
    with pytest.raises(SystemExit) as exc:
        installer.main(['--python','unused','--config','unused','--env-file','unused','--db','unused',
                        '--reports','unused','--enable'])
    assert exc.value.code==2


@pytest.mark.parametrize('base,expected',[
    ('2027-03-14 04:30:00 UTC','Mon 2027-03-15 03:00:00 UTC'),
    ('2027-11-07 03:30:00 UTC','Mon 2027-11-08 04:00:00 UTC')])
def test_new_york_calendar_across_dst(base,expected):
    if not shutil.which('systemd-analyze'):
        pytest.skip('systemd-analyze unavailable')
    result=subprocess.run(['systemd-analyze','calendar','--base-time='+base,
        '*-*-* 23:00:00 America/New_York'],capture_output=True,text=True,check=True,
        env={**os.environ,'LC_ALL':'C','TZ':'UTC'})
    assert expected in result.stdout
