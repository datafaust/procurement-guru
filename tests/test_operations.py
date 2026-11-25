"""Offline operational workflows; no procurement network calls."""
from dataclasses import replace
import json
import re
import sqlite3
import threading

import pytest
pytest.importorskip('flask')
from procurement_guru.config import Settings
from procurement_guru.db import Database, MIGRATION_2, SCHEMA, SCHEMA_VERSION
from procurement_guru.normalize import normalize_record
from procurement_guru.operations import Operations, Busy
from procurement_guru.web import create_app
from procurement_guru.connectors.base import ConnectorError


class NoticeConnector:
    name = 'nyc'
    def __init__(self, settings):
        self.settings = settings
        self.metadata = dict(complete_window=True, limit_reached=False,
                             query_start='2026-11-01', limit=settings.limit)
    def records(self):
        yield dict(source_record_id='operations-test', title='Python SQL data engineering API integration',
                   description='Reporting dashboard and analytics', opportunity_type='RFP',
                   due_at='2099-01-01', notice_url='https://example.org/notice')
    def normalize(self, record, now):
        return normalize_record(record, self.name, now)


@pytest.fixture
def operational(tmp_path, monkeypatch):
    from procurement_guru import operations
    monkeypatch.setattr(operations, 'NYCConnector', NoticeConnector)
    class Federal(NoticeConnector):
        name = 'sam'
    monkeypatch.setattr(operations, 'SAMConnector', Federal)
    monkeypatch.setenv('SAM_API_KEY', 'OFFLINE-SECRET')
    path = tmp_path / 'ops.sqlite3'
    with Database(str(path)):
        pass
    app = create_app(Settings(db=str(path), report_dir=str(tmp_path / 'reports')))
    app.testing = True
    return path, app


def post(app, **form):
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        csrf = session['csrf']
    return client.post('/operations', data=dict(csrf=csrf, **form))


def wait(app):
    app.extensions['operations'].thread.join(timeout=10)
    assert not app.extensions['operations'].thread.is_alive()
    with Database(app.extensions['operations'].database) as db:
        return Operations.history(db)[0]


def test_browser_ingest_assess_refresh_and_preservation(operational):
    path, app = operational
    assert post(app, kind='ingest', source='nyc', nyc_days='7', nyc_limit='5').status_code == 303
    job = wait(app)
    assert job['status'] == 'completed'
    assert job['results']['sources']['nyc']['inserted'] == 1
    with Database(str(path)) as db:
        assert db.assessment(1) is None
        db.save_review(1, 'pursue', 'Human decision', 'Read package')
    assert post(app, kind='assess', source='all', mode='unassessed').status_code == 303
    assert wait(app)['results']['assessment']['newly_assessed'] == 1
    assert post(app, kind='refresh', source='all').status_code == 303
    job = wait(app)
    assert job['results']['sources']['nyc']['unchanged'] == 1
    assert job['results']['sources']['sam']['inserted'] == 1
    assert job['results']['assessment']['newly_assessed'] == 1
    with Database(str(path)) as db:
        assert db.get(1)['notes'] == 'Human decision'
        assert db.get(1)['review_state'] == 'pursue'
        assert db.get(1)['next_action'] == 'Read package'
    assert post(app, kind='assess', mode='pending').status_code == 303
    assert wait(app)['results']['assessment']['assessed'] == 0
    with Database(str(path)) as db, db.connection:
        a = db.assessment(1)
        a['engine_version'] = 'old'
        db.save_assessment(1,a)
    assert post(app, kind='assess', mode='stale').status_code == 303
    assert wait(app)['results']['assessment']['reassessed'] == 1
    assert post(app, kind='assess', mode='all').status_code == 303
    assert wait(app)['results']['assessment']['assessed'] == 2
    html = app.test_client().get('/').data
    assert b'Newly assessed: 0' in html and b'Recently imported' in html
    assert b'High relevance, unreviewed' in html
    assert b'Human decision' in app.test_client().get('/opportunities/1').data
    assert b'1 results' in app.test_client().get('/opportunities?source=nyc&imported_after=2000-01-01').data
    assert b'No opportunities match' in app.test_client().get('/opportunities?imported_after=2099-01-01').data


@pytest.mark.parametrize('changes', [dict(kind='shell'),dict(source='fixture'),dict(source='../nyc'),
    dict(nyc_days='0'),dict(sam_days='366'),dict(nyc_limit='1001'),dict(sam_limit='a'),
    dict(sam_max_requests='11'),dict(mode='wrong'),dict(discovery='unsafe'),
    dict(kind='refresh',dry_run='on'),dict(report_limit='101'),dict(report_limit='abc')])
def test_invalid_parameters(operational, changes):
    _, app = operational
    assert post(app, **changes).status_code == 400
    with Database(app.extensions['operations'].database) as db:
        assert Operations.history(db) == []


def test_concurrent_jobs_do_not_block_browsing_or_review(operational, monkeypatch):
    path, app = operational
    entered, release = threading.Event(), threading.Event()
    class Slow(NoticeConnector):
        def records(self):
            entered.set()
            assert release.wait(5)
            yield from super().records()
    monkeypatch.setattr('procurement_guru.operations.NYCConnector',Slow)
    try:
        assert post(app, kind='ingest', source='nyc').status_code == 303
        assert entered.wait(3)
        with Database(str(path)) as db:
            assert Operations.history(db)[0]['status'] == 'running'
        assert app.test_client().get('/opportunities').status_code == 200
        assert b'running' in app.test_client().get('/operations').data
        assert post(app, kind='assess').status_code == 409
        other = Operations(app.extensions['operations'].settings)
        with pytest.raises(Busy):
            other.submit(dict(kind='assess'))
    finally:
        release.set()
        wait(app)
    assert post(app,kind='assess').status_code == 303
    assert wait(app)['status'] == 'completed'


def test_queued_and_interrupted_recovery(operational, monkeypatch):
    path, app = operational
    manager = app.extensions['operations']
    original = threading.Thread.start
    monkeypatch.setattr(threading.Thread,'start',lambda self: None)
    manager.submit(dict(kind='assess'))
    with Database(str(path)) as db:
        job = Operations.history(db)[0]
        assert job['status'] == 'queued'
    # Simulate process death releasing the OS lock without executing the job.
    manager.thread._args[-1].close()
    monkeypatch.setattr(threading.Thread,'start',original)
    Operations(manager.settings)
    with Database(str(path)) as db:
        job = Operations.history(db)[0]
        assert job['status'] == 'failed' and 'Interrupted' in job['results']['error']
        assert job['ended_at']


def test_partial_failure_keeps_other_source_and_assesses(operational, monkeypatch):
    path, app = operational
    class Broken(NoticeConnector):
        name = 'sam'
        def records(self):
            yield from super().records()
            raise ConnectorError('SAM HTTP 429; stop OFFLINE-SECRET')
    monkeypatch.setattr('procurement_guru.operations.SAMConnector',Broken)
    post(app,kind='refresh')
    job = wait(app)
    assert job['status'] == 'partial'
    assert job['results']['sources']['sam']['status'] == 'partial'
    assert job['results']['assessment']['assessed'] == 2
    assert 'OFFLINE-SECRET' not in json.dumps(job)
    assert b'429' in app.test_client().get('/operations').data
    with Database(str(path)) as db:
        assert db.stats()['opportunities'] == 2
        assert db.stats()['recent_runs'][0]['status'] == 'partial'


def test_cap_is_partial_and_unexpected_exception_sanitized(operational, monkeypatch):
    path, app = operational
    class Capped(NoticeConnector):
        def __init__(self,settings):
            super().__init__(settings)
            self.metadata.update(complete_window=False,limit_reached=True)
    monkeypatch.setattr('procurement_guru.operations.NYCConnector',Capped)
    post(app,kind='ingest',source='nyc')
    job = wait(app)
    assert job['status']=='partial'
    with Database(str(path)) as db:
        assert db.stats()['recent_runs'][0]['status']=='partial'
    class Unexpected(NoticeConnector):
        def records(self):
            yield from super().records()
            raise RuntimeError('Unknown secret value OFFLINE-SECRET')
    monkeypatch.setattr('procurement_guru.operations.NYCConnector',Unexpected)
    post(app,kind='refresh')
    job = wait(app)
    assert job['status']=='partial'
    assert 'Unknown secret value' not in json.dumps(job)
    assert 'OFFLINE-SECRET' not in app.test_client().get('/operations').text
    with Database(str(path)) as db:
        assert db.stats()['recent_runs'][1]['status']=='partial'


def test_readiness_disabled_config_and_skipping(operational, monkeypatch, tmp_path):
    path, app = operational
    monkeypatch.delenv('SAM_API_KEY')
    assert b'API key not configured' in app.test_client().get('/sources').data
    post(app,kind='refresh')
    job = wait(app)
    assert job['status']=='partial'
    assert job['results']['sources']['sam']['status']=='skipped'
    config = tmp_path / 'settings.toml'
    config.write_text('[sam]\nenabled=false\nlimit=8\nmax_requests=1\n')
    app2 = create_app(replace(app.extensions['operations'].settings,enabled=False), config_path=str(config))
    post(app2,kind='refresh')
    job = wait(app2)
    assert job['status']=='failed'
    assert all(r['status']=='skipped' for r in job['results']['sources'].values())
    assert app2.extensions['operations'].defaults('sam')['limit']==8
    assert b'Disabled in configuration' in app2.test_client().get('/sources').data


def test_dry_run_and_report_files(operational):
    path, app = operational
    post(app,kind='ingest',source='nyc',dry_run='on')
    job=wait(app)
    assert job['results']['sources']['nyc']['fetched']==1
    with Database(str(path)) as db:
        assert db.stats()['opportunities']==0 and not db.stats()['recent_runs']
    post(app,kind='refresh',source='nyc')
    wait(app)
    for source in ('all','nyc','sam'):
        post(app,kind='report',source=source,report_limit='5')
        job=wait(app)
        assert job['status']=='completed'
        filename=job['results']['report']
        client=app.test_client()
        r=client.get('/reports/'+filename)
        assert r.status_code==200 and r.content_type.startswith('text/plain')
        assert b'Procurement opportunity shortlist' in r.data
        assert client.get('/reports/'+filename+'?download=1').headers['Content-Disposition'].startswith('attachment;')
    client=app.test_client()
    assert client.get('/reports/settings.toml').status_code==404
    assert client.get('/reports/2099-01-01.md').status_code==404
    reports=__import__('pathlib').Path(app.extensions['operations'].settings.report_dir)
    secret=reports.parent/'secret'
    secret.write_text('private')
    (reports/'2000-01-01.md').symlink_to(secret)
    assert client.get('/reports/2000-01-01.md').status_code==404
    assert b'2000-01-01' not in client.get('/reports').data


def test_csrf_all_state_changes(operational):
    _,app=operational
    client=app.test_client()
    assert client.post('/operations',data={'kind':'assess'}).status_code==400
    client.get('/')
    with client.session_transaction() as s:
        csrf=s['csrf']
    assert client.post('/operations',data={'csrf':csrf,'kind':'report'},headers={'Origin':'https://evil.example'}).status_code==400
    assert client.get('/operations?kind=refresh').status_code==200
    with Database(app.extensions['operations'].database) as db:
        assert not Operations.history(db)


def test_migrate_v2_preserves_tables(tmp_path):
    path=tmp_path/'v2.sqlite3'
    with sqlite3.connect(path) as c:
        c.executescript(SCHEMA+MIGRATION_2+'PRAGMA user_version=2;')
    with Database(str(path)) as db:
        assert db.connection.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION
        assert Operations.history(db)==[]


def test_sam_modes_request_budget_and_cli_writer_lock(operational, monkeypatch, capsys):
    path,app=operational
    seen=[]
    class Capture(NoticeConnector):
        name='sam'
        def __init__(self,settings):
            super().__init__(settings)
            seen.append(settings)
    monkeypatch.setattr('procurement_guru.operations.SAMConnector',Capture)
    for mode in ('targeted','broad','configured'):
        post(app,kind='ingest',source='sam',discovery=mode,sam_max_requests='1')
        assert wait(app)['status']=='completed'
    assert seen[0].naics and not seen[1].naics
    assert all(s.retries==0 and s.max_requests==1 for s in seen)
    from procurement_guru.cli import main
    lock=app.extensions['operations']._lock()
    try:
        assert main(['--db',str(path),'assess'])==1
        assert main(['--db',str(path),'stats'])==0
    finally:
        lock.close()
    assert main(['--db',str(path),'assess'])==0


def test_worker_exception_and_report_symlink_are_sanitized(operational, monkeypatch):
    path,app=operational
    def fail(*args,**kwargs):
        raise RuntimeError('unknown-secret OFFLINE-SECRET')
    monkeypatch.setattr('procurement_guru.operations.assess_pending',fail)
    post(app,kind='assess')
    job=wait(app)
    assert job['status']=='failed' and job['ended_at']
    assert 'unknown-secret' not in json.dumps(job)
    assert 'OFFLINE-SECRET' not in app.test_client().get('/operations').text
    from pathlib import Path
    from datetime import datetime,timezone
    directory=Path(app.extensions['operations'].settings.report_dir)
    directory.mkdir()
    private=directory.parent/'private.txt'
    private.write_text('do not overwrite')
    (directory/(datetime.now(timezone.utc).date().isoformat()+'.md')).symlink_to(private)
    post(app,kind='report')
    assert wait(app)['status']=='failed'
    assert private.read_text()=='do not overwrite'


def test_failed_worker_start_is_not_left_queued(operational,monkeypatch):
    _,app=operational
    def fail(self):
        raise RuntimeError('private OFFLINE-SECRET')
    monkeypatch.setattr(threading.Thread,'start',fail)
    response=post(app,kind='assess')
    assert response.status_code==400
    assert b'OFFLINE-SECRET' not in response.data
    with Database(app.extensions['operations'].database) as db:
        job=Operations.history(db)[0]
        assert job['status']=='failed' and job['ended_at']
    lock=app.extensions['operations']._lock()
    lock.close()


def test_sam_failed_search_is_counted_without_retry(monkeypatch):
    from procurement_guru.config import SAMSettings
    from procurement_guru.connectors.sam_gov import SAMConnector
    from procurement_guru.pipeline import ingest
    monkeypatch.setenv('SAM_API_KEY','test-key')
    calls=[]
    def fail(url,settings):
        calls.append(url)
        raise ConnectorError('SAM HTTP 429; retry later')
    connector=SAMConnector(SAMSettings(retries=0),fetch=fail)
    with Database(':memory:') as db:
        result=ingest(db,connector)
    assert result['status']=='failed' and connector.metadata['search_attempts']==1
    assert len(calls)==1 and 'test-key' not in json.dumps(connector.metadata)


def test_undp_configured_detail_refresh(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from pathlib import Path
    from procurement_guru import operations
    from procurement_guru.connectors.undp import UNDPConnector
    fixture = Path(__file__).parent / 'fixtures'
    listing = (fixture / 'undp_sample.html').read_bytes().replace(b'RFP - Data &amp; Results Systems Specialist', b'RFP Python developer')
    detail = (fixture / 'undp_detail.html').read_bytes()
    calls = []
    def factory(name, settings):
        assert name == 'undp' and settings.detail_limit == 1
        def reader(url, settings):
            calls.append(url)
            return detail, {}
        return UNDPConnector(settings, reader=lambda *_: (listing, {}), detail_reader=reader,
                             now=datetime(2026, 11, 25, 17, tzinfo=timezone.utc))
    monkeypatch.setattr(operations, 'create_connector', factory)
    config = tmp_path / 'config.toml'
    config.write_text('[undp]\nenabled=true\ndetail_limit=1\ndetail_request_interval=0\n')
    path = tmp_path / 'browser.sqlite3'
    with Database(str(path)):
        pass
    app = create_app(Settings(db=str(path)), config_path=str(config))
    app.testing = True
    assert post(app, kind='refresh', source='undp').status_code == 303
    result = wait(app)['results']['sources']['undp']
    assert result['metadata']['detail_enriched'] == 1
    with Database(str(path)) as db:
        row = next(r for r in db.all() if r['description'])
        assert db.assessment(row['id'])['technical_score'] > 0
        db.save_review(row['id'], 'reviewing', 'browser note', 'read scope')
    assert post(app, kind='refresh', source='undp').status_code == 303
    result = wait(app)['results']['sources']['undp']
    assert result['metadata']['detail_cached'] == 1 and len(calls) == 1
    with Database(str(path)) as db:
        assert db.get(row['id'])['notes'] == 'browser note'
