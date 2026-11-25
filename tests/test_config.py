"""Dotenv discovery, shared entry points and secret handling; no live requests."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from procurement_guru import config
from procurement_guru.cli import main
from procurement_guru.connectors.sam_gov import SAMConnector
from procurement_guru.db import Database
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report


def dotenv(monkeypatch, text):
    path = Path(os.environ['PROCUREMENT_GURU_ENV_FILE'])
    path.write_text(text)
    config.load_environment()
    return path


def test_loading_and_precedence(monkeypatch, tmp_path):
    toml = tmp_path / 'settings.toml'
    toml.write_text('[database]\npath="toml.sqlite3"\n[sam]\nlimit=7\n')
    monkeypatch.setenv('SAM_API_KEY', 'exported-key')
    monkeypatch.setenv('SOCRATA_APP_TOKEN', '')
    dotenv(monkeypatch, f'SAM_API_KEY="file-key" # comment\nSOCRATA_APP_TOKEN=file-token\n'
           f'PROCUREMENT_GURU_CONFIG={toml}\nPROCUREMENT_GURU_DB=file.sqlite3\n')
    settings = config.load_settings(source='sam')
    assert settings.db == 'file.sqlite3' and settings.limit == 7
    assert os.environ['SAM_API_KEY'] == 'exported-key'
    assert os.environ['SOCRATA_APP_TOKEN'] == ''
    assert 'exported-key' not in repr(settings)
    monkeypatch.setenv('PROCUREMENT_GURU_DB', 'exported.sqlite3')
    assert config.load_settings().db == 'exported.sqlite3'


def test_discovery_from_subdirectory_and_checkout_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv('PROCUREMENT_GURU_ENV_FILE')
    checkout = tmp_path / 'checkout'
    module = checkout / 'src/procurement_guru/config.py'
    module.parent.mkdir(parents=True)
    module.touch()
    monkeypatch.setattr(config, '__file__', str(module))
    (checkout / '.env').write_text('SAM_API_KEY=checkout-key\n')
    nested = checkout / 'work/nested'
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    config.load_environment()
    assert os.environ['SAM_API_KEY'] == 'checkout-key'
    monkeypatch.delenv('SAM_API_KEY')
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    config.load_environment()
    assert os.environ['SAM_API_KEY'] == 'checkout-key'
    monkeypatch.delenv('SAM_API_KEY')
    (outside / '.env').write_text('SAM_API_KEY=nearest-key\n')
    config.load_environment()
    assert os.environ['SAM_API_KEY'] == 'nearest-key'


def test_missing_files(monkeypatch, tmp_path):
    monkeypatch.delenv('PROCUREMENT_GURU_ENV_FILE')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, '__file__', str(tmp_path / 'site-packages/procurement_guru/config.py'))
    monkeypatch.setattr(config, 'find_dotenv', lambda **_: '')
    assert config.load_settings().db == config.Settings.db
    assert 'SAM_API_KEY' not in os.environ
    monkeypatch.setenv('PROCUREMENT_GURU_ENV_FILE', str(tmp_path / 'absent'))
    with pytest.raises(ValueError, match='environment file is missing'):
        config.load_settings()


def test_no_shell_evaluation_or_interpolation(monkeypatch, tmp_path):
    marker = tmp_path / 'should-not-exist'
    dotenv(monkeypatch, f'SAM_API_KEY="$(touch {marker})"\n'
           'SOCRATA_APP_TOKEN=${SAM_API_KEY}\n')
    assert not marker.exists()
    assert os.environ['SAM_API_KEY'] == f'$(touch {marker})'
    assert os.environ['SOCRATA_APP_TOKEN'] == '${SAM_API_KEY}'


def test_unreadable_encoding_does_not_expose_contents(monkeypatch):
    path = Path(os.environ['PROCUREMENT_GURU_ENV_FILE'])
    path.write_bytes(b'SAM_API_KEY=private-key\xff')
    with pytest.raises(ValueError) as error:
        config.load_environment()
    assert 'private-key' not in str(error.value)
    assert error.value.__suppress_context__


def test_cli_and_web_share_configuration(monkeypatch, tmp_path, capsys):
    database = tmp_path / 'shared.sqlite3'
    profile = tmp_path / 'profile.toml'
    profile.write_text(Path('src/procurement_guru/default_profile.toml').read_text())
    # Let the entry point, rather than this helper, load the file.
    Path(os.environ['PROCUREMENT_GURU_ENV_FILE']).write_text(
        f'PROCUREMENT_GURU_DB={database}\nPROCUREMENT_GURU_PROFILE={profile}\nSAM_API_KEY=local-secret\n')
    assert main(['init-db']) == 0
    assert json.loads(capsys.readouterr().out)['database'] == str(database)
    assert main(['assess']) == 0
    assert json.loads(capsys.readouterr().out)['assessed'] == 0
    # Reset so direct app construction must load dotenv itself.
    for key in ('PROCUREMENT_GURU_DB', 'PROCUREMENT_GURU_PROFILE', 'SAM_API_KEY'):
        monkeypatch.delenv(key)
    pytest.importorskip('flask')
    from procurement_guru.web import create_app
    client = create_app().test_client()
    response = client.get('/sources')
    assert response.status_code == 200
    assert b'API key configured' in response.data
    assert b'local-secret' not in response.data
    assert str(database).encode() in response.data


def test_dotenv_credentials_redacted_in_ingestion_and_reports(monkeypatch, tmp_path, caplog):
    secret, token = 'synthetic/secret+key', 'synthetic-token'
    dotenv(monkeypatch, f'SAM_API_KEY={secret}\nSOCRATA_APP_TOKEN={token}\n')
    row = json.loads(Path('tests/fixtures/sam_sample.json').read_text())[0]
    row.update(title=f'Python SQL {secret} {token}', api_key=secret,
               resourceLinks=['https://example.org/?api_key=' + quote(secret, safe='')])

    def fetch(url, settings):
        assert parse_qs(urlsplit(url).query)['api_key'] == [secret]
        return {'totalRecords': 1, 'opportunitiesData': [row]}

    with Database(str(tmp_path / 'db')) as db:
        result = ingest(db, SAMConnector(config.load_settings(source='sam'), fetch=fetch))
        assert result['inserted'] == 1
        output = json.dumps(db.get(1)) + json.dumps(db.stats()) + render_report(db, load_profile()) + caplog.text
        for value in (secret, quote(secret, safe=''), token):
            assert value not in output
        assert 'REDACTED' in output


def test_cli_sam_ingestion_loads_key_without_export(monkeypatch, capsys):
    from procurement_guru import cli
    Path(os.environ['PROCUREMENT_GURU_ENV_FILE']).write_text('SAM_API_KEY=file-only-key\n')

    def fetch(url, settings):
        assert parse_qs(urlsplit(url).query)['api_key'] == ['file-only-key']
        return {'totalRecords': 0, 'opportunitiesData': []}

    monkeypatch.setattr(cli, 'SAMConnector', lambda settings: SAMConnector(settings, fetch=fetch))
    assert main(['ingest', '--source', 'sam', '--dry-run']) == 0
    output = capsys.readouterr().out
    assert json.loads(output)['status'] == 'success'
    assert 'file-only-key' not in output


def test_cli_error_and_connector_failure_redaction(monkeypatch, tmp_path, caplog):
    secret = 'local-secret'
    dotenv(monkeypatch, f'SAM_API_KEY={secret}\n')
    assert main(['--config', str(tmp_path / secret), 'sources']) == 1
    assert secret not in caplog.text

    def fail(*_):
        raise OSError('failure echoed ' + secret)

    with Database(':memory:') as db:
        result = ingest(db, SAMConnector(config.SAMSettings(), fetch=fail))
        assert result['status'] == 'failed'
        assert secret not in json.dumps(result) + json.dumps(db.stats()) + caplog.text
