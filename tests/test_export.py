"""Offline regression coverage for comprehensive exports; never use live sources."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest

from procurement_guru.assessment import assess
from procurement_guru.cli import main
from procurement_guru.config import Settings
from procurement_guru.db import Database
from procurement_guru.explorer import Explorer, parse_filters
from procurement_guru.export import generate, archive, options, clean, tokens, write_export, category, CATEGORIES
from procurement_guru.normalize import normalize_record
from procurement_guru.profile import load_profile

NOW = datetime.now(timezone.utc)


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / 'export.sqlite3'
    with Database(str(path)) as db:
        for index in range(1, 124):
            raw = dict(source_record_id=str(index), title=f'Project {index} RFP', agency='Agency',
                       description='Full available scope Python SQL data engineering; must verify insurance.',
                       published_at='2026-11-20', due_at=(NOW + timedelta(days=7)).isoformat(),
                       notice_url=f'https://example.org/notice/{index}', opportunity_type='RFP',
                       contact={'email': 'public@example.org'}, resourceLinks=['https://example.org/package.pdf'])
            if index == 2:
                raw['opportunity_type'] = 'award'
            if index == 3:
                raw['due_at'] = '2000-01-01'
            if index == 4:
                raw.update(description='', due_at=None)
            if index == 5:
                raw.update(opportunity_type='subcontract', title='Project 5 subcontracting opportunity')
            if index == 6:
                raw.update(opportunity_type='RFI', title='Project 6 Request for Information')
            if index == 7:
                raw.update(opportunity_type='presolicitation', title='Project 7 Upcoming procurement')
            db.upsert(normalize_record(raw, 'fixture', NOW.isoformat()))
            if index != 8:
                a = assess(db.get(index), load_profile(), NOW)
                if index == 9:
                    a['engine_version'] = 'old'
                db.save_assessment(index, a)
        db.save_review(1, 'shortlisted', 'Keep all reviewer notes', 'Read official package')
        run = db.start_run('fixture', {'limit_reached': True, 'complete_window': False})
        db.finish_run(run, dict(status='partial', fetched=123, inserted=123, updated=0, unchanged=0,
                                rejected=0, errors=['partial coverage']), {'limit_reached': True})
    return path


def json_records(result):
    lines = [json.loads(line) for content in result['files'].values() for line in content.splitlines()]
    return [r for r in lines if r['record_type'] == 'opportunity']


def test_complete_readonly_and_preservation(workspace):
    with Database(str(workspace)) as db:
        before = '\n'.join(db.connection.iterdump())
        result = generate(db, load_profile(), {'format': 'jsonl', 'full_database': '1'}, NOW)
        records = json_records(result)
        assert result['count'] == len(records) == 123
        assert len({r['id'] for r in records}) == 123
        first = next(r for r in records if r['id'] == 1)
        assert first['notes'] == 'Keep all reviewer notes'
        assert first['next_action'] == 'Read official package'
        assert first['description'].startswith('Full available scope')
        assert first['assessment']['eligibility_evidence']
        assert first['source_evidence']['contact']['email'] == 'public@example.org'
        assert first['source_evidence']['resourceLinks'] == ['https://example.org/package.pdf']
        assert first['notice_url'] == 'https://example.org/notice/1'
        assert '\n'.join(db.connection.iterdump()) == before
        assert db.connection.total_changes == 0


def test_defaults_and_categories_missing_stale(workspace):
    with Database(str(workspace)) as db:
        records = json_records(generate(db, load_profile(), {'format': 'jsonl'}, NOW))
        by_id = {r['id']: r for r in records}
        assert len(records) == 122
        assert 3 not in by_id
        assert by_id[2]['category'] == 'Awards and contractor leads'
        assert by_id[5]['category'] == 'Subcontracting intelligence'
        assert by_id[6]['category'] == 'Market intelligence'
        assert by_id[7]['category'] == 'Upcoming and planned'
        assert by_id[4]['score'] == 0
        assert by_id[4]['relevance'] == 'INSUFFICIENT INFORMATION'
        assert by_id[8]['freshness'] == 'unassessed'
        assert by_id[8]['score'] is None and by_id[8]['assessment'] is None
        assert by_id[9]['freshness'] == 'stale'
        assert by_id[9]['score'] is None
        assert by_id[9]['assessment']['technical_score'] >= 0
        assert 'Stale assessment' in by_id[9]['assessment_note']
        excluded = json_records(generate(db, load_profile(), {'format': 'jsonl', 'awards': '0', 'subcontracting': '0'}, NOW))
        assert not {2, 5} & {r['id'] for r in excluded}
        assert category(by_id[1], {'procurement_method_name': 'Individual Consultant Selection'}) == CATEGORIES[1]


def test_markdown_and_detail(workspace):
    with Database(str(workspace)) as db:
        compact = next(iter(generate(db, load_profile(), {'search': 'Project 1 RFP'}, NOW)['files'].values()))
        detailed = next(iter(generate(db, load_profile(), {'search': 'Project 1 RFP', 'detail': 'detailed'}, NOW)['files'].values()))
        assert compact.startswith('# Procurement Guru')
        for text in ('Generated:', 'Applied filters', 'Total records: 1', 'Source freshness', 'partial coverage',
                     'Upcoming submission deadlines', 'High relevance opportunities', 'Low scores',
                     'Potentially ongoing awards', 'Human reviewed', 'Active direct bids',
                     'https://example.org/notice/1', 'Full available scope', 'Keep all reviewer notes',
                     'Technical relevance does not establish eligibility'):
            assert text in compact
        assert 'content_fingerprint' not in compact
        assert 'content_fingerprint' in detailed
        assert 'not stated' in compact


def test_redaction_every_surface(workspace, monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'configured-credential-value')
    with Database(str(workspace)) as db:
        row = db.get(1)
        payload = json.loads(row['source_payload'])
        payload.update(api_key='nested-key', password='hidden-password', auth={'client_secret': 'secret-value'},
                       resourceLinks=['https://example.org/doc?token=private-token&safe=ok'],
                       comment='configured-credential-value',
                       raw_json=json.dumps({'access_token': 'serialized-secret'}))
        with db.connection:
            db.connection.execute('UPDATE opportunities SET source_payload=?,description=? WHERE id=1',
                                  (json.dumps(payload), 'password=scope-password Authorization: Bearer access-secret'))
        db.save_review(1, 'shortlisted', 'api_key=note-secret', 'Read https://user:pass@example.org Authorization: Basic encoded-credential')
        for fmt in ('markdown', 'jsonl'):
            content = ''.join(generate(db, load_profile(), {'format': fmt, 'detail': 'detailed'}, NOW)['files'].values())
            for secret in ('nested-key', 'hidden-password', 'secret-value', 'private-token',
                           'configured-credential-value', 'serialized-secret', 'scope-password', 'access-secret',
                           'note-secret', 'user:pass', 'encoded-credential'):
                assert secret not in content
        assert clean({'private_key': 'nope', 'contract_id': 'yes'}) == {'contract_id': 'yes'}


def test_splitting_no_loss(workspace, tmp_path):
    with Database(str(workspace)) as db:
        for values in ({'split': 'category'}, {'split': 'source'}, {'token_budget': '5500'}, {'token_budget': '1'}):
            result = generate(db, load_profile(), {'format': 'jsonl', 'full_database': '1', **values}, NOW)
            records = json_records(result)
            assert len(records) == len({r['id'] for r in records}) == 123
            if 'token_budget' in values:
                assert len(result['files']) > 1
                for content in result['files'].values():
                    if tokens(content) > int(values['token_budget']):
                        assert len([r for r in map(json.loads, content.splitlines()) if r['record_type'] == 'opportunity']) == 1
                        assert result['warnings']
            with zipfile.ZipFile(io.BytesIO(archive(result))) as bundle:
                assert set(bundle.namelist()) == set(result['files']) | {'manifest.json'}
        paths = write_export(result, tmp_path / 'files')
        assert len(paths) == len(result['files']) + 1
        assert all(Path(p).is_file() for p in paths)


def test_explorer_cli_web_filter_consistency(workspace, tmp_path, capsys):
    pytest.importorskip('flask')
    from procurement_guru.web import create_app
    values = {'source': 'fixture', 'status': 'open', 'min_score': '0', 'published_after': '2026-11-01',
              'deadline_before': (NOW + timedelta(days=15)).date().isoformat(), 'format': 'jsonl', 'explorer': '1'}
    with Database(str(workspace)) as db:
        expected = {r['id'] for r in Explorer(db, load_profile(), NOW).query(parse_filters(values), complete=True)['rows']}
        assert len(expected) > 100
    args = ['--db', str(workspace), 'export', '--output-dir', str(tmp_path / 'cli')]
    for key, value in values.items():
        args.extend(['--explorer'] if key == 'explorer' else ['--' + key.replace('_', '-'), value])
    assert main(args) == 0
    output = json.loads(capsys.readouterr().out)
    cli_lines = [json.loads(line) for line in Path(output['paths'][0]).read_text().splitlines()]
    cli_ids = {r['id'] for r in cli_lines if r['record_type'] == 'opportunity'}
    app = create_app(Settings(db=str(workspace)))
    client = app.test_client()
    response = client.get('/reports', query_string={**values, 'download': '1'})
    assert response.status_code == 200
    web_lines = [json.loads(line) for line in response.text.splitlines()]
    assert cli_ids == expected == {r['id'] for r in web_lines if r['record_type'] == 'opportunity'}
    page = client.get('/reports', query_string={**values, 'generate': '1'})
    assert page.status_code == 200
    for label in ('Generate Report', 'Download Report', 'Copy to Clipboard', 'approximately', 'all matching Explorer'):
        assert label in page.text
    assert 'reports.js' in page.text
    assert client.get('/static/reports.js').status_code == 200
    assert 'Export current filtered Explorer results' in client.get('/opportunities').text
    assert client.get('/reports?min_score=101').status_code == 400
    assert client.get('/reports?token_budget=-1').status_code == 400
    assert client.get('/reports?published_after=2026-12-01&published_before=2026-01-01').status_code == 400
    split = client.get('/reports?full_database=1&split=category&download=1')
    assert split.mimetype == 'application/zip'
    assert zipfile.is_zipfile(io.BytesIO(split.data))


def test_full_database_overrides_filters(workspace):
    with Database(str(workspace)) as db:
        result = generate(db, load_profile(), {'format': 'jsonl', 'full_database': '1',
                          'source': 'absent', 'min_score': '100', 'status': 'open', 'awards': '0'}, NOW)
        assert result['count'] == 123
    with pytest.raises(ValueError):
        options({'historical': 'yes'})


def test_large_multisource_markdown_and_award_facts(tmp_path):
    from procurement_guru.connectors.checkbook import normalize_contract
    with Database(str(tmp_path / 'large.sqlite3')) as db:
        for index in range(1001):
            raw = dict(source_record_id=str(index), title=f'Notice {index}', description='Unabridged scope',
                       due_at='2099-01-01', notice_url=f'https://example.org/{index}')
            db.upsert(normalize_record(raw, 'fixture', NOW.isoformat()))
        payload = dict(prime_contract_id='ABC123', prime_vendor='Example Contractor',
                       prime_contracting_agency='Agency', prime_contract_purpose='Python services',
                       prime_contract_current_amount='120000', prime_vendor_spent_to_date='50000',
                       prime_contract_start_date='2020-01-01', prime_contract_end_date='2099-01-01')
        db.upsert(normalize_contract(payload, NOW.isoformat()))
        result = generate(db, load_profile(), {'full_database': '1', 'split': 'source'}, NOW)
        assert result['count'] == 1002
        assert len(result['files']) == 2
        assert sum(content.count('### Record ') for content in result['files'].values()) == 1002
        award = next(content for name, content in result['files'].items() if 'checkbook' in name)
        for text in ('Example Contractor', '120000', '50000', 'potentially ongoing; verify source'):
            assert text in award
        assert all('## Applied filters' in content for content in result['files'].values())
        output = generate(db, load_profile(), {'format': 'jsonl', 'search': 'Python', 'full_database': '0'}, NOW)
        assert json_records(output)[0]['award_facts']['potentially_ongoing'] is True


def test_markdown_keeps_untrusted_text_in_code_and_split_metadata(workspace):
    with Database(str(workspace)) as db:
        with db.connection:
            db.connection.execute('UPDATE opportunities SET description=? WHERE id=1',
                                  ('<script>alert(1)</script>\n# Injected heading\n```\nPreserve scope verbatim',))
        result = generate(db, load_profile(), {'search': 'Project 1 RFP', 'token_budget': '1'}, NOW)
        content = next(iter(result['files'].values()))
        assert '    <script>alert(1)</script>' in content
        assert '\n    # Injected heading' in content
        assert '"token_budget": 1' in content
        assert result['warnings']
        assert content.count('### Record ') == 1


def test_export_does_not_commit_callers_transaction(workspace):
    with Database(str(workspace)) as db:
        db.connection.execute("UPDATE reviews SET notes='Pending edit' WHERE opportunity_id=1")
        assert db.connection.in_transaction
        result = generate(db, load_profile(), {'search': 'Project 1 RFP', 'format': 'jsonl'}, NOW)
        assert json_records(result)[0]['notes'] == 'Pending edit'
        assert db.connection.in_transaction
        db.connection.rollback()
        assert db.get(1)['notes'] == 'Keep all reviewer notes'


def test_split_source_filenames_cannot_collide(tmp_path):
    with Database(str(tmp_path / 'collisions.sqlite3')) as db:
        for source in ('case/source', 'case-source', 'CASE-SOURCE'):
            db.upsert(normalize_record(dict(source_record_id='1', title='Notice'), source, NOW.isoformat()))
        result = generate(db, load_profile(), {'format': 'jsonl', 'split': 'source'}, NOW)
        assert len(result['files']) == 3
        assert {r['source'] for r in json_records(result)} == {'case/source', 'case-source', 'CASE-SOURCE'}
