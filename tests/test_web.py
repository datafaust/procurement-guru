"""Offline browsing, security and review regression tests for the optional UI."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import builtins
import json
import os
from pathlib import Path
import re
import sqlite3

import pytest

pytest.importorskip('flask')
from procurement_guru.assessment import assess, MANUAL
from procurement_guru.cli import main
from procurement_guru.config import Settings, SAMSettings
from procurement_guru.connectors.sam_gov import SAMFixtureConnector
from procurement_guru.db import Database, SCHEMA_VERSION, SCHEMA
from procurement_guru.explorer import Explorer, parse_filters
from procurement_guru.normalize import normalize_record
from procurement_guru.profile import load_profile
from procurement_guru.web import create_app


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / 'web.sqlite3'
    now = datetime.now(timezone.utc)
    future = (now + timedelta(days=7)).isoformat()
    expired = (now - timedelta(days=3)).isoformat()
    rows = [
        dict(title='Python SQL API integration RFP', agency='Alpha', due_at=future, description='Data engineering and analytics'),
        dict(title='Python analytics RFQ', agency='Beta', due_at=future, description='Must verify insurance'),
        dict(title='Uncertain project', agency='Gamma', due_at=None, description='Scope not available'),
        dict(title='Expired Python RFP', agency='Alpha', due_at=expired),
        dict(title='Python SQL award', agency='Delta', opportunity_type='award', due_at=future),
        dict(title='Historical Python RFP', agency='Beta', due_at=future),
        dict(title='Unassessed RFP', agency='Epsilon', due_at=future),
    ]
    with Database(str(path)) as db:
        for index, raw in enumerate(rows, 1):
            record = dict(source_record_id=str(index), notice_url=f'https://example.org/notice/{index}',
                          published_at=f'2026-11-{index:02d}', opportunity_type='RFP', description='Python')
            record.update(raw)
            db.upsert(normalize_record(record, 'fixture', now.isoformat()))
            if index != 7:
                row = db.get(index)
                a = assess(row, load_profile(), now)
                if index == 6:
                    a['engine_version'] = 'old'
                db.save_assessment(index, a)
        run = db.start_run('fixture', {'complete_window': False, 'limit_reached': True})
        db.finish_run(run, dict(status='partial', fetched=7, inserted=7, updated=0, unchanged=0,
                                rejected=1, errors=['synthetic partial failure']), {'complete_window': False})
    app = create_app(Settings(db=str(path)))
    app.testing = True
    return path, app


def ids(response):
    return [int(x) for x in re.findall(rb'href="/opportunities/(\d+)\?', response.data)]


def token(client, row_id=1):
    response = client.get(f'/opportunities/{row_id}')
    assert response.status_code == 200
    return re.search(rb'name="csrf" value="([^"]+)"', response.data)[1].decode()


def save(client, row_id=1, **changes):
    form = dict(csrf=token(client, row_id), state='shortlisted', notes='Inspect integration niche', next_action='Read package')
    form.update(changes)
    return client.post(f'/opportunities/{row_id}', data=form)


def test_deployment_gate_blocks_review_and_background_submission(workspace, tmp_path, monkeypatch):
    path, app = workspace
    gate = tmp_path / 'maintenance'
    monkeypatch.setenv('PROCUREMENT_GURU_MAINTENANCE_FILE', str(gate))
    client = app.test_client()
    csrf = token(client)
    gate.touch()
    with Database(str(path)) as db:
        before = dict(db.get(1))
        operations = db.connection.execute('SELECT count(*) FROM operations').fetchone()[0]
    assert client.post('/opportunities/1', data=dict(csrf=csrf, state='pursue')).status_code == 503
    assert client.post('/operations', data=dict(csrf=csrf, kind='assess')).status_code == 503
    for route in ('/healthz', '/', '/opportunities', '/shortlist', '/operations'):
        assert client.get(route).status_code == 200
    with Database(str(path)) as db:
        assert dict(db.get(1)) == before
        assert db.connection.execute('SELECT count(*) FROM operations').fetchone()[0] == operations
    gate.unlink()
    assert client.post('/opportunities/1', data=dict(csrf=csrf, state='pursue')).status_code == 303


def test_startup_and_static(workspace):
    path, app = workspace
    client = app.test_client()
    for url in ('/', '/opportunities', '/opportunities/1', '/shortlist', '/sources', '/static/app.css'):
        r = client.get(url)
        assert r.status_code == 200
        assert r.headers['X-Content-Type-Options'] == 'nosniff'
        assert "script-src 'none'" in r.headers['Content-Security-Policy']
        assert r.headers['Referrer-Policy'] == 'same-origin'
    assert str(path).encode() in client.get('/').data
    assert not app.debug
    with pytest.raises(ValueError, match='Database not found'):
        create_app(Settings(db=str(path.parent / 'missing.sqlite3')))
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version=999')
    with pytest.raises(ValueError, match='Unsupported database'):
        create_app(Settings(db=str(path)))


@pytest.mark.parametrize('revision', [None, '', '   ', 'unknown', 'fb63895a1234567890abcdef1234567890abcdef12'])
def test_footer_revision_across_pages(workspace, monkeypatch, revision):
    _, app = workspace
    if revision is not None:
        monkeypatch.setenv('PROCUREMENT_GURU_REVISION', revision)
    expected = (revision or '').strip() or 'unknown'
    client = app.test_client()
    for route in ('/', '/opportunities', '/opportunities/1', '/shortlist',
                  '/subcontracting-leads', '/sources', '/operations', '/reports'):
        response = client.get(route)
        assert response.status_code == 200
        footer = re.search(r'<footer>(.*?)</footer>', response.get_data(as_text=True), re.S)[1]
        assert f'Revision: <code>{expected}</code>' in footer
        assert ('(unknown/development build)' in footer) == (expected == 'unknown')
        assert 'Local, single-user procurement intelligence' in footer
        assert 'Verify source terms and availability.' in footer
    if revision:
        assert client.get('/healthz').json['revision'] == revision


def test_footer_revision_is_escaped(workspace, monkeypatch):
    _, app = workspace
    monkeypatch.setenv('PROCUREMENT_GURU_REVISION', '<script>alert(1)</script>')
    response = app.test_client().get('/')
    assert b'Revision: <code>&lt;script&gt;alert(1)&lt;/script&gt;</code>' in response.data
    assert b'<script>alert(1)</script>' not in response.data


def test_dashboard_metrics(workspace):
    path, app = workspace
    with Database(str(path)) as db:
        metrics = Explorer(db, load_profile()).metrics()
        assert metrics['Total sourced opportunities'] == 7
        assert metrics['Active solicitations'] == 4
        assert metrics['Expired response deadlines'] == 1
        assert metrics['Unknown deadlines'] == 1
        assert metrics['Unassessed'] == 1
        assert metrics['Stale assessments'] == 1
        assert metrics['Confirmed disqualifications'] == 1
        assert metrics['Manually shortlisted / pursue'] == 0
        assert metrics['Manual eligibility review'] == 4
    html = app.test_client().get('/').data
    assert b'7</strong><span>Total sourced opportunities' in html
    assert b'stale' in html.lower()
    assert b'partial' in html
    assert b'Comprehensive bid/no-bid' not in html or b'not a comprehensive' in html


@pytest.mark.parametrize(('query', 'expected'), [
    ('source=fixture', [1,5,2,4,3,7,6]), ('source=sam', []),
    ('search=Python&agency=beta', [2,6]), ('search=%25', []),
    ('search=%27%20OR%201=1--', []), ('type=award', [5]),
    ('type=RFQ', [2]), ('min_score=65&sort=score', [1,5,2]),
    ('relevance=HIGH+RELEVANCE', [1,5,2]),
    ('eligibility=REQUIRES+MANUAL+REVIEW', [1,5,2,3]),
    ('freshness=stale', [6]), ('freshness=unassessed', [7]),
    ('freshness=current', [1,5,2,4,3]), ('status=expired', [4]),
    ('status=missing_deadline', [3]), ('status=unknown', [3]),
    ('status=active', [1,2,7,6]), ('status=upcoming', [1,2,7,6]),
    ('review=shortlisted', []), ('sort=agency', [4,1,6,2,5,7,3]),
    ('sort=published&per_page=2&page=2', [5,4]),
    ('page=999&per_page=3', [6]),
    ('deadline_before=2000-01-01', []),
])
def test_filters_and_sorting(workspace, query, expected):
    response = workspace[1].test_client().get('/opportunities?' + query)
    assert response.status_code == 200
    assert ids(response) == expected


def test_service_filter_and_deadline_order(workspace):
    path, app = workspace
    with Database(str(path)) as db:
        area = db.assessment(1)['service_areas'][0]
    r = app.test_client().get('/opportunities', query_string={'service': area})
    assert 1 in ids(r) and 6 not in ids(r) and 7 not in ids(r)
    r = app.test_client().get('/opportunities?sort=deadline')
    assert ids(r)[0] == 4 and ids(r)[-1] == 3


@pytest.mark.parametrize(('source', 'payload', 'expected'), [
    ('checkbook', {'prime_contract_current_amount': '1234567.89'},
     b'1,234,567.89 USD<small>Current contract value'),
    ('sam', {'award': {'amount': 25000}}, b'25,000 USD<small>Award amount'),
    ('nyc', {'contract_amount': '100000.00'},
     b'100,000.00 currency unverified<small>Reported contract amount'),
    ('checkbook', {'prime_contract_current_amount': 0}, b'0 USD<small>Current contract value'),
    ('sam', {'award': {'amount': 'NaN'}}, b'<td>not stated</td>'),
    ('sam', {'award': {'amount': True}}, b'<td>not stated</td>'),
    ('sam', {'award': 'unknown'}, b'<td>not stated</td>'),
    ('fixture', {'contract_amount': 50000}, b'<td>not stated</td>'),
])
def test_published_value_column(workspace, source, payload, expected):
    path, app = workspace
    with Database(str(path)) as db:
        db.connection.execute('UPDATE opportunities SET source=?,source_payload=? WHERE id=1',
                              (source, json.dumps(payload)))
        db.connection.commit()
    response = app.test_client().get('/opportunities?search=Python+SQL+API')
    assert response.status_code == 200
    assert ids(response) == [1]
    assert b'<th>Published value</th>' in response.data
    assert expected in response.data


def test_pagination_and_back_filters(workspace):
    client = workspace[1].test_client()
    html = client.get('/opportunities?source=fixture&per_page=2').data
    assert b'Page 1 of 4' in html and b'page=2' in html
    assert b'source=fixture' in html
    detail = client.get('/opportunities/1?source=fixture&per_page=2&page=2&search=Python')
    assert b'source=fixture' in detail.data and b'page=2' in detail.data
    assert b'No opportunities match' in client.get('/opportunities?source=missing').data


@pytest.mark.parametrize('query', ['page=-1', 'per_page=0', 'per_page=101', 'page=x',
    'min_score=101', 'min_score=-1', 'min_score=1.5', 'freshness=invalid', 'sort=drop+table',
    'review=bogus', 'status=yes', 'deadline_before=not-a-date',
    'deadline_after=2027-01-01&deadline_before=2026-01-01', 'search=' + 'a'*301])
def test_input_validation(workspace, query):
    assert workspace[1].test_client().get('/opportunities?' + query).status_code == 400


def test_details_and_missing_metadata(workspace):
    client = workspace[1].test_client()
    html = client.get('/opportunities/1').data
    for text in (b'Technical assessment', b'Positive keyword matches', b'Preliminary eligibility',
                 b'Missing information', b'Scoring arithmetic', b'Official notice', b'budget not stated',
                 b'comprehensive bid/no-bid score', b'Assessment'):
        assert text.lower() in html.lower()
    assert b'Historical assessment' in client.get('/opportunities/6').data
    assert b'Unassessed' in client.get('/opportunities/7').data
    assert b'not stated' in client.get('/opportunities/3').data
    assert client.get('/opportunities/999').status_code == 404


def test_reviews_shortlist_and_restart(workspace):
    path, app = workspace
    client = app.test_client()
    assert save(client).status_code == 303
    assert ids(client.get('/shortlist')) == [1]
    assert b'Inspect integration niche' in client.get('/shortlist').data
    assert ids(client.get('/opportunities?review=shortlisted')) == [1]
    assert save(client, 2, state='pursue').status_code == 303
    assert set(ids(client.get('/shortlist'))) == {1,2}
    assert save(client, 1, state='seek_subcontracting').status_code == 303
    assert ids(client.get('/shortlist')) == [2]
    assert ids(client.get('/shortlist?selection=partner')) == [1]
    restarted = create_app(Settings(db=str(path))).test_client()
    assert b'Inspect integration niche' in restarted.get('/opportunities/1').data
    assert ids(restarted.get('/shortlist?selection=partner')) == [1]


def test_review_survives_import_assessment_and_profile_changes(workspace, tmp_path):
    path, app = workspace
    save(app.test_client(), notes='Human notes', next_action='Human action', state='pursue')
    with Database(str(path)) as db:
        row = db.get(1)
        from procurement_guru.models import Opportunity
        imported = Opportunity(**{key: row[key] for key in Opportunity.__dataclass_fields__})
        db.upsert(imported)
        db.upsert(replace(imported, title='Updated Python RFP', source_payload='{"amended":true}'))
        profile = load_profile()
        db.save_assessment(1, assess(db.get(1), profile))
        assert db.get(1)['notes'] == 'Human notes'
        assert db.get(1)['review_state'] == 'pursue'
        assert db.get(1)['next_action'] == 'Human action'
    profile_text = Path('src/procurement_guru/default_profile.toml').read_text()
    profile_file = tmp_path / 'profile.toml'
    profile_file.write_text(profile_text + '\n# local profile\n')
    profile_file.write_text(profile_file.read_text().replace('team_size = 1', 'team_size = 2'))
    changed = create_app(Settings(db=str(path)), str(profile_file)).test_client()
    html = changed.get('/opportunities/1').data
    assert b'Human notes' in html and b'Historical assessment' in html


def test_csrf_and_review_validation(workspace):
    path, app = workspace
    client = app.test_client()
    for payload in ({'state':'pursue'}, {'csrf':'wrong', 'state':'pursue'}, {'csrf':'🐍', 'state':'pursue'}):
        assert client.post('/opportunities/1', data=payload).status_code == 400
    for changes in (dict(state='invalid'), dict(notes='a'*10001), dict(next_action='b'*1001)):
        assert save(client, **changes).status_code == 400
    assert client.post('/opportunities/1', data={'csrf':token(client),'state':'pursue'},
                       headers={'Origin':'https://evil.example'}).status_code == 400
    assert client.get('/', headers={'Host':'evil.example'}).status_code == 400
    with Database(str(path)) as db:
        assert db.get(1)['review_state'] == 'new'
    assert client.post('/opportunities/1', data={'csrf':token(client),'state':'pursue'},
                       headers={'Origin':'http://localhost'}).status_code == 303


def test_unsafe_content_and_credentials(workspace, monkeypatch):
    path, app = workspace
    monkeypatch.setenv('SAM_API_KEY', 'SENSITIVE-KEY')
    with Database(str(path)) as db:
        db.connection.execute("UPDATE opportunities SET title=?,description=?,notice_url=? WHERE id=1",
                              ('<script>alert(1)</script>', '<img src=x onerror=alert(1)> SENSITIVE-KEY', 'javascript:alert(1)'))
        db.connection.execute("UPDATE source_runs SET errors=?", (json.dumps(['key SENSITIVE-KEY https://api.sam.gov/?api_key=OTHER-KEY']),))
        db.connection.commit()
    client = app.test_client()
    for url in ('/opportunities/1', '/opportunities', '/sources'):
        html = client.get(url).data
        assert b'<script>' not in html and b'<img src=x' not in html
        assert b'href="javascript:' not in html
        assert b'SENSITIVE-KEY' not in html and b'OTHER-KEY' not in html
    assert b'&lt;script&gt;' in client.get('/opportunities/1').data
    assert save(client, notes='<script>hello</script>').status_code == 303
    assert b'&lt;script&gt;hello&lt;/script&gt;' in client.get('/opportunities/1').data


def test_federal_metadata_and_source_readiness(workspace, monkeypatch):
    path, app = workspace
    connector = SAMFixtureConnector('tests/fixtures/sam_sample.json', SAMSettings())
    with Database(str(path)) as db:
        from procurement_guru.pipeline import ingest
        ingest(db, connector)
        row = db.all('sam')[0]
        row_id = row['id']
    client = app.test_client()
    html = client.get(f'/opportunities/{row_id}').data
    for label in (b'Federal metadata', b'NAICS', b'Product and Service Code', b'Set-aside', b'Attachment references', b'not fetched'):
        assert label in html
    monkeypatch.delenv('SAM_API_KEY', raising=False)
    assert b'API key not configured' in client.get('/sources').data
    monkeypatch.setenv('SAM_API_KEY', 'DONT-DISPLAY')
    html = client.get('/sources?source=sam').data
    assert b'API key configured' in html and b'DONT-DISPLAY' not in html
    assert b'live validation pending' in html
    assert b'synthetic partial failure' in client.get('/sources?source=fixture').data
    assert client.get('/sources?source=invalid').status_code == 400


def test_source_history_pagination(workspace):
    path, app = workspace
    with Database(str(path)) as db:
        for _ in range(12):
            db.start_run('fixture', {})
    html = app.test_client().get('/sources?source=fixture').data
    assert b'13 runs' in html and b'page=2' in html
    assert b'partial' in app.test_client().get('/sources?source=fixture&page=2').data


def test_existing_v1_migration(tmp_path):
    path = tmp_path / 'v1.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA + '\nPRAGMA user_version=1;')
    app = create_app(Settings(db=str(path)))
    assert app.test_client().get('/opportunities').status_code == 200
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION


def test_cli_compatibility_and_missing_dependency(workspace, monkeypatch):
    path, _ = workspace
    assert main(['--db', str(path), 'stats']) == 0
    from flask import Flask
    seen = {}
    monkeypatch.setattr(Flask, 'run', lambda self, **kwargs: seen.update(kwargs))
    assert main(['--db', str(path), 'web', '--port', '5051']) == 0
    assert seen == dict(host='127.0.0.1', port=5051, debug=False, use_reloader=False)
    assert main(['--db', str(path), 'web', '--port', '65536']) == 1
    original = builtins.__import__
    def no_web(name, *args, **kwargs):
        if name == 'procurement_guru.web':
            raise ModuleNotFoundError('flask')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', no_web)
    assert main(['--db', str(path), 'web']) == 1
    assert main(['--db', str(path), 'list']) == 0


def test_database_removed_during_session(workspace):
    path, app = workspace
    path.unlink()
    assert app.test_client().get('/opportunities').status_code == 503
    assert not path.exists()


def test_updated_sort_and_credential_link_rejection(workspace):
    path, app = workspace
    with Database(str(path)) as db:
        db.connection.execute("UPDATE opportunities SET last_seen_at='2099-01-01T00:00:00+00:00' WHERE id=1")
        db.connection.execute("UPDATE opportunities SET notice_url='https://api.sam.gov/?api_key=OLD-KEY' WHERE id=2")
        db.connection.commit()
    client = app.test_client()
    assert ids(client.get('/opportunities?sort=updated'))[0] == 1
    html = client.get('/opportunities/2').data
    assert b'OLD-KEY' not in html
    assert b'href="https://api.sam.gov/?api_key=' not in html


def test_database_error_and_invalid_profile_messages(workspace, tmp_path):
    path, _ = workspace
    profile_file = tmp_path / 'profile.toml'
    profile_file.write_text(Path('src/procurement_guru/default_profile.toml').read_text())
    app = create_app(Settings(db=str(path)), str(profile_file))
    profile_file.write_text('version=')
    assert app.test_client().get('/').status_code == 503
    profile_file.write_text(Path('src/procurement_guru/default_profile.toml').read_text())
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version=999')
    assert app.test_client().get('/').status_code == 503


def test_post_body_limits_and_no_review_on_get(workspace):
    path, app = workspace
    client = app.test_client()
    assert client.get('/opportunities/1?state=pursue&notes=not-saved').status_code == 200
    assert client.post('/opportunities/1', data={'notes':'x'*70000}).status_code == 413
    with Database(str(path)) as db:
        assert db.get(1)['review_state'] == 'new' and db.get(1)['notes'] == ''


def test_web_refuses_unsupported_sqlite(workspace, monkeypatch):
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 34, 0))
    with pytest.raises(ValueError, match='SQLite 3.35'):
        create_app(Settings(db=str(workspace[0])))


def test_scope_evidence_filters_and_indicators(workspace):
    path, app = workspace
    with Database(str(path)) as db:
        row = db.get(1)
        row['description'] = ''
        db.connection.execute("UPDATE opportunities SET description='' WHERE id=1")
        db.save_assessment(1, assess(row, load_profile()))
    client = app.test_client()
    response = client.get('/opportunities?evidence=sparse&investigation=scope_check')
    assert response.status_code == 200 and ids(response) == [1]
    assert b'Scope: sparse' in response.data
    assert client.get('/opportunities?investigation=qualified').status_code == 400
    detail = client.get('/opportunities/1')
    assert detail.status_code == 200 and b'Supporting code points:' in detail.data


def test_health_is_versioned_and_has_no_storage_or_session_side_effects(workspace, monkeypatch):
    from importlib.metadata import version
    path, app = workspace
    before = {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
    def forbidden(*args, **kwargs):
        raise AssertionError('Health must not access application storage or profile')
    monkeypatch.setattr('procurement_guru.web.Database', forbidden)
    monkeypatch.setattr('procurement_guru.web.load_profile', forbidden)
    client = app.test_client()
    for _ in range(2):
        response = client.get('/healthz')
        assert response.status_code == 200
        assert response.json == {'status': 'ok', 'version': version('procurement-guru'),
                                 'revision': 'unknown'}
        assert 'Set-Cookie' not in response.headers
    assert before == {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
    assert client.get('/healthz', headers={'Host': 'untrusted.example'}).status_code == 400


def test_wsgi_preserves_explicit_configuration(workspace, monkeypatch, tmp_path):
    from procurement_guru.wsgi import application
    path, _ = workspace
    config = tmp_path / 'wsgi.toml'
    config.write_text('[database]\npath=' + json.dumps(str(path)) + '\n[nyc]\nlimit=17\n')
    monkeypatch.setenv('PROCUREMENT_GURU_CONFIG', str(config))
    app = application()
    assert app.extensions['operations'].config_path == str(config)
    assert app.extensions['operations'].settings.limit == 17
    assert app.test_client().get('/healthz').status_code == 200


def test_additional_hosts_from_protected_env(workspace):
    path, _ = workspace
    Path(os.environ['PROCUREMENT_GURU_ENV_FILE']).write_text(
        'PROCUREMENT_GURU_ALLOWED_HOSTS= Serve.Example.Test, second.example.test, ,serve.example.test\n')
    app = create_app(Settings(db=str(path)))
    assert app.config['TRUSTED_HOSTS'] == [
        'localhost', '127.0.0.1', '[::1]', 'serve.example.test', 'second.example.test']
    client = app.test_client()
    for host in ('localhost', '127.0.0.1', 'serve.example.test', 'second.example.test'):
        assert client.get('/healthz', headers={'Host': host}).status_code == 200
    for host in ('evil.example', 'sub.serve.example.test', 'serve.example.test.evil.example'):
        response = client.get('/healthz', headers={'Host': host, 'X-Forwarded-Host': 'serve.example.test'})
        assert response.status_code == 400
        assert b'configured allowed hostname' in response.data


@pytest.mark.parametrize('value', ['*', '*.example.test', '.example.test', 'https://example.test',
    'example.test:443', 'example.test/path', 'example.test@evil.test', 'bad host',
    '-bad.test', 'bad-.test', 'bad..test', 'example.test.', 'a' * 64 + '.test',
    'good.test,*.evil.test'])
def test_invalid_allowed_hosts_fail_startup(workspace, monkeypatch, value):
    monkeypatch.setenv('PROCUREMENT_GURU_ALLOWED_HOSTS', value)
    with pytest.raises(ValueError, match='PROCUREMENT_GURU_ALLOWED_HOSTS'):
        create_app(Settings(db=str(workspace[0])))


def test_https_origin_through_http_proxy(workspace, monkeypatch):
    path, _ = workspace
    monkeypatch.setenv('PROCUREMENT_GURU_ALLOWED_HOSTS', 'serve.example.test')
    app = create_app(Settings(db=str(path)))
    client = app.test_client()
    base = 'http://serve.example.test'
    response = client.get('/opportunities/1', base_url=base)
    csrf = re.search(rb'name="csrf" value="([^"]+)"', response.data)[1].decode()
    form = dict(csrf=csrf, state='pursue', notes='Proxy review', next_action='Read notice')
    for origin in ('https://evil.example', 'https://sub.serve.example.test',
                   'https://serve.example.test:444', 'null'):
        assert client.post('/opportunities/1', base_url=base, data=form, headers={
            'Origin': origin, 'X-Forwarded-Host': 'evil.example',
            'X-Forwarded-Proto': 'https'}).status_code == 400
    for bad_token in ('', 'wrong'):
        assert client.post('/opportunities/1', base_url=base, data={**form, 'csrf': bad_token},
                           headers={'Origin': 'https://serve.example.test'}).status_code == 400
    assert client.post('/opportunities/1', base_url=base, data=form,
                       headers={'Origin': 'https://serve.example.test'}).status_code == 303
    with Database(str(path)) as db:
        assert db.get(1)['review_state'] == 'pursue'
        assert db.get(1)['notes'] == 'Proxy review'
    # Forwarded headers cannot rewrite the origin or relax scheme checks.
    secure = 'https://serve.example.test'
    client.get('/opportunities/1', base_url=secure)
    assert client.post('/opportunities/1', base_url=secure, data=form, headers={
        'Origin': base, 'X-Forwarded-Proto': 'http'}).status_code == 400


@pytest.mark.parametrize('kind', ['sqlite', 'os'])
def test_storage_errors_log_only_sanitized_diagnostics(workspace, monkeypatch, caplog, kind):
    path, app = workspace
    def fail(*args, **kwargs):
        if kind == 'sqlite':
            error = sqlite3.OperationalError('private-password secret SQL')
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            error.sqlite_errorname = 'SQLITE_BUSY'
            raise error
        raise PermissionError(13, 'private-password', '/private/secret')
    monkeypatch.setattr(Explorer, 'query', fail)
    response = app.test_client().get('/opportunities?search=private-query')
    assert response.status_code == 503
    assert 'request_storage_error' in caplog.text
    assert '/opportunities' in caplog.text
    assert 'elapsed_seconds' in caplog.text
    if kind == 'sqlite':
        assert 'SQLITE_BUSY' in caplog.text and 'sqlite_code' in caplog.text
    else:
        assert '"errno": 13' in caplog.text
    for secret in ('private-password', 'private-query', 'secret SQL', '/private/secret'):
        assert secret not in caplog.text and secret.encode() not in response.data


def test_malformed_imported_json_retains_safe_storage_error(workspace, caplog):
    path, app = workspace
    with sqlite3.connect(path) as db:
        db.execute("UPDATE opportunities SET source_payload=? WHERE id=1", ('private-secret-malformed-json',))
    response = app.test_client().get('/opportunities')
    assert response.status_code == 503
    assert 'SQLITE_ERROR' in caplog.text
    assert 'private-secret' not in caplog.text and b'private-secret' not in response.data
