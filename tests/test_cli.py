import json
from pathlib import Path
import sqlite3

import pytest
from procurement_guru.cli import main
from procurement_guru.config import load_settings
from procurement_guru.db import Database

FIXTURE = str(Path(__file__).parent / 'fixtures/sample.json')


def test_cli_full_fixture_workflow(tmp_path, capsys):
    prefix = ['--db', str(tmp_path / 'local.sqlite3')]
    assert main(prefix + ['init-db']) == 0
    assert json.loads(capsys.readouterr().out)['schema_version'] == 3
    assert main(prefix + ['sources']) == 0
    assert json.loads(capsys.readouterr().out)[0]['name'] == 'nyc'
    assert main(prefix + ['ingest', '--fixture', FIXTURE]) == 0
    assert json.loads(capsys.readouterr().out)['inserted'] == 4
    assert main(prefix + ['ingest', '--fixture', FIXTURE]) == 0
    assert json.loads(capsys.readouterr().out)['unchanged'] == 4
    assert main(prefix + ['list', '--search', 'pipeline', '--limit', '1']) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(prefix + ['show', '1']) == 0
    row = json.loads(capsys.readouterr().out)
    assert row['source_payload']['source_record_id'] == 'example-1'
    assert row['review_state'] == 'new'
    assert main(prefix + ['stats']) == 0
    assert json.loads(capsys.readouterr().out)['opportunities'] == 4
    assert main(prefix + ['show', '9999']) == 4
    assert 'not found' in capsys.readouterr().err


def test_dry_run_does_not_create_database(tmp_path, capsys):
    path = tmp_path / 'absent.sqlite3'
    assert main(['--db', str(path), 'ingest', '--fixture', FIXTURE, '--dry-run']) == 0
    assert not path.exists()
    assert json.loads(capsys.readouterr().out)['fetched'] == 4


def test_cli_failure_and_validation(tmp_path, capsys):
    assert main(['--db', str(tmp_path / 'db'), 'ingest', '--fixture', str(tmp_path / 'missing')]) == 1
    assert json.loads(capsys.readouterr().out)['status'] == 'failed'
    with pytest.raises(SystemExit) as exc:
        main(['ingest', '--source', 'nyc', '--limit', '0'])
    assert exc.value.code == 2
    assert main(['--db', str(tmp_path / 'db'), 'ingest', '--source', 'nyc', '--page-size', '1001']) == 1


def test_partial_cli_exit(tmp_path, capsys):
    fixture = tmp_path / 'bad.json'
    fixture.write_text('[{}, {"title": "valid"}]')
    assert main(['--db', str(tmp_path / 'db'), 'ingest', '--fixture', str(fixture)]) == 3
    assert json.loads(capsys.readouterr().out)['rejected'] == 1


def test_config_and_environment(tmp_path, monkeypatch):
    config = tmp_path / 'settings.toml'
    config.write_text('[database]\npath="custom.sqlite3"\n[nyc]\nlimit=5\npage_size=2\n')
    assert load_settings(str(config)).limit == 5
    monkeypatch.setenv('PROCUREMENT_GURU_DB', str(tmp_path / 'env.sqlite3'))
    monkeypatch.setenv('PROCUREMENT_GURU_CONFIG', str(config))
    assert load_settings().db == str(tmp_path / 'env.sqlite3')
    config.write_text('[nyc]\nretries=100\n')
    with pytest.raises(ValueError):
        load_settings(str(config))


def test_schema_reopen_and_refuse_newer(tmp_path):
    path = str(tmp_path / 'db')
    with Database(path) as db:
        assert db.stats()['opportunities'] == 0
    with Database(path) as db:
        db.connection.execute('PRAGMA user_version = 999')
    with pytest.raises(ValueError, match='Unsupported'):
        Database(path)
