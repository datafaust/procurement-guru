from dataclasses import asdict, replace
from datetime import datetime, timezone
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from procurement_guru.assessment import assess, MANUAL
from procurement_guru.config import PASSPortSettings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.bulk import read_bulk, assigned_json, MAX_BYTES
from procurement_guru.connectors.passport import PASSPortConnector, ENDPOINT, FIELDS
from procurement_guru.db import Database
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

NOW = datetime(2026, 11, 25, 15, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / 'fixtures/passport_sample.js'


def connector(settings=None, **kwargs):
    return PASSPortConnector(settings or PASSPortSettings(limit=200), path=FIXTURE, now=NOW, **kwargs)


def test_slice_repeat_change_and_reports(tmp_path):
    with Database(str(tmp_path/'test.sqlite3')) as db:
        first = ingest(db, connector())
        assert first['inserted'] == 7 and not first['errors']
        row = db.all('passport')[0]
        db.save_review(row['id'], 'shortlisted', 'keep me', 'check package')
        a = assess(row, load_profile(), NOW)
        db.save_assessment(row['id'], a)
        assert ingest(db, connector())['unchanged'] == 7
        record = json.loads(row['source_payload'])
        record['title'] += ' changed'
        assert db.upsert(connector().normalize(record, NOW.isoformat())) == 'updated'
        updated = db.get(row['id'])
        assert updated['notes'] == 'keep me'
        assert db.assessment(row['id']) == a
        assert db.connection.execute('select count(*) from opportunities').fetchone()[0] == 7
        for r in db.all():
            db.save_assessment(r['id'], assess(r, load_profile(), NOW))
        for source in (None, 'passport'):
            report = render_report(db, load_profile(), now=NOW, source=source)
            assert 'PASSPort file freshness' in report and 'snapshot 7' in report
            assert 'passport.cityofnewyork.us/page.aspx/en/bpm/process_manage_extranet/' in report
            assert 'registration remains unverified' in report


@pytest.mark.parametrize('state,kind,expected', [
    ('Released','RFP','open'), ('Planned','presolicitation','unknown'),
    ('Closed','RFP','closed'), ('Cancelled','cancelled','closed'),
    ('Selections Made','RFP','closed'), ('Responses Received','RFP','closed'),
    ('Awarded','award','closed'), ('Unfamiliar','RFP','unknown')])
def test_lifecycle(state, kind, expected):
    row = next(connector().records())
    row.update(status=state, procurement_method='Competitive Sealed Proposal', due_date='12/15/2026 3:00:00 PM')
    a = assess(asdict(connector().normalize(row, NOW.isoformat())), load_profile(), NOW)
    assert a['status'] == expected and a['classification'] == kind
    if state != 'Released':
        assert a['actionability'] != 'bid'


@pytest.mark.parametrize('date,precision,state', [('', 'unknown','unknown'),
    ('11/25/2026','date','unknown'), ('12/15/2026 12:00:00 AM','date','open'),
    ('bad','unknown','unknown'), ('11/1/2026 1:30:00 AM','unknown','unknown'),
    ('11/24/2026 3:00:00 PM','datetime','closed'), ('12/15/2026 3:00:00 PM','datetime','open')])
def test_dates(date, precision, state):
    row = next(connector().records()); row.update(status='Released', due_date=date)
    opportunity = connector().normalize(row, NOW.isoformat())
    assert opportunity.due_precision == precision and opportunity.due_text == (date or None)
    a = assess(asdict(opportunity), load_profile(), NOW)
    assert a['status'] == state
    if precision == 'datetime':
        assert opportunity.due_at.endswith('-05:00')


def test_am72_and_missing_metadata():
    row = next(connector().records()); row.update(status='Released', procurement_method='RFI (M/WBE)')
    opportunity = connector().normalize(row, NOW.isoformat())
    a = assess(asdict(opportunity), load_profile(), NOW)
    assert a['classification'] == 'small_purchase' and a['eligibility'] == MANUAL
    assert any('certification' in x for x in a['concerns'])
    assert opportunity.description == '' and opportunity.location is None
    assert json.loads(opportunity.source_payload)['epin'] == row['epin']
    assert 'budget not stated/validated' in a['missing_information']


def test_bounds_and_dry_run(tmp_path):
    c = connector(PASSPortSettings(limit=2))
    result = ingest(None, c, dry_run=True)
    assert result['fetched'] == 2 and result['inserted'] == 0
    assert c.metadata['limit_reached'] and not c.metadata['complete_window']
    assert c.metadata['last_modified'] is None and len(c.metadata['sha256']) == 64
    c = connector(PASSPortSettings(days=1, limit=200))
    assert len(list(c.records())) == 7  # Undated rows remain available for review.
    c = PASSPortConnector(PASSPortSettings(),path=tmp_path/'missing')
    assert ingest(None,c,dry_run=True)['status'] == 'failed'


@pytest.mark.parametrize('body', [b'var public_rfx_data=[]; evil();', b'alert(1)',
    b'var public_rfx_data = [["x"]];', b'var public_rfx_data = [null];',
    b'var public_rfx_data = [[1,2,3,4,5,6,7,8,9,10,11,12]];'])
def test_invalid_schema_no_writes(tmp_path, body):
    path=tmp_path/'bad.js'; path.write_bytes(body)
    with Database(str(tmp_path/'test.sqlite3')) as db:
        ingest(db,connector())
        result=ingest(db,PASSPortConnector(PASSPortSettings(),path=path))
        assert result['status']=='failed' and result['fetched']==0 and len(db.all())==7


def test_bulk_transport(tmp_path):
    class Response(io.BytesIO):
        headers={'Last-Modified':'Wed, 25 Nov 2026 05:37:01 GMT','ETag':'example'}
    calls=[]
    def opener(request, timeout):
        calls.append(request)
        return Response(FIXTURE.read_bytes())
    payload,metadata=read_bulk(PASSPortSettings(),ENDPOINT,opener=opener)
    assert metadata['etag']=='example' and metadata['last_modified']
    assert len(assigned_json(payload,'public_rfx_data'))==7
    assert not any(k.lower() in {'authorization','x-app-token'} for k in calls[0].headers)
    def forbidden(request, timeout):
        raise HTTPError(ENDPOINT,403,'forbidden',{},None)
    with pytest.raises(ConnectorError,match='HTTP 403'):
        read_bulk(PASSPortSettings(),ENDPOINT,opener=forbidden,sleep=lambda _:pytest.fail('no denial retry'))
    path=tmp_path/'large';path.write_bytes(b'x'*(MAX_BYTES+1))
    with pytest.raises(ConnectorError,match='20 MB'):
        read_bulk(PASSPortSettings(),ENDPOINT,path)
    link=tmp_path/'link';link.symlink_to(FIXTURE.resolve())
    with pytest.raises(ConnectorError,match='unsafe'):
        read_bulk(PASSPortSettings(),ENDPOINT,link)


def test_cli_settings(tmp_path):
    from procurement_guru.cli import main
    assert not load_settings(source='passport').enabled
    with pytest.raises(ValueError): PASSPortSettings(bulk_file='')
    database=tmp_path/'cli.sqlite3'
    args=['--db',str(database),'ingest','--source','passport','--bulk-file',str(FIXTURE),'--limit','200']
    assert main(args)==0 and main(args)==0
    assert main(['--db',str(database),'assess','--source','passport'])==0
    assert main(['ingest','--source','nyc','--bulk-file',str(FIXTURE),'--dry-run'])==1
    assert main(args+['--page-size','10'])==1


def test_browser_workflows(tmp_path):
    pytest.importorskip('flask')
    import re
    from procurement_guru.web import create_app
    from procurement_guru.operations import Operations
    database=tmp_path/'browser.sqlite3'
    with Database(str(database)): pass
    config=tmp_path/'settings.toml'
    config.write_text(f'[nyc]\nenabled=false\n[sam]\nenabled=false\n[passport]\nenabled=true\nbulk_file="{FIXTURE.resolve()}"\n[assessment]\nreport_dir="{tmp_path}/reports"\n')
    app=create_app(replace(load_settings(str(config)),db=str(database)),config_path=str(config));app.testing=True
    client=app.test_client()
    def post(**values):
        token=re.search(rb'name="csrf" value="([^"]+)"',client.get('/sources').data)[1].decode()
        assert client.post('/operations',data=dict(csrf=token,**values)).status_code==303
        app.extensions['operations'].thread.join(10)
        with Database(str(database)) as db:return Operations.history(db)[0]
    assert b'passport' in client.get('/sources').data
    assert post(kind='ingest',source='passport',dry_run='on')['results']['sources']['passport']['fetched']==7
    job=post(kind='refresh',source='passport')
    assert job['status']=='completed' and job['results']['assessment']['assessed']==7
    assert b'7 results' in client.get('/opportunities?source=passport').data
    response=client.get('/opportunities/1')
    assert b'PASSPort Public metadata' in response.data and b'Procurement Method' in response.data
    csrf=re.search(rb'name="csrf" value="([^"]+)"',response.data)[1].decode()
    assert client.post('/opportunities/1',data=dict(csrf=csrf,state='shortlisted',notes='Keep',next_action='Verify')).status_code==303
    assert post(kind='refresh',source='all')['results']['sources']['passport']['unchanged']==7
    assert b'Keep' in client.get('/shortlist').data
    for source in ('all','passport'):
        name=post(kind='report',source=source)['results']['report']
        assert client.get('/reports/'+name).status_code==200
        assert client.get('/reports/'+name+'?download=1').status_code==200


def test_duplicate_ids_and_invalid_identity(tmp_path):
    rows=assigned_json(FIXTURE.read_bytes(),'public_rfx_data')
    rows.append(rows[0])
    path=tmp_path/'duplicates.js';path.write_text('var public_rfx_data = '+json.dumps(rows)+';')
    assert ingest(None,PASSPortConnector(PASSPortSettings(),path=path),dry_run=True)['status']=='failed'
    row=next(connector().records());row['rfp_id']='../unsafe'
    with pytest.raises(ValueError):connector().normalize(row,NOW.isoformat())


def test_bulk_transient_retry_and_rate_limit():
    calls=[];sleeps=[]
    class Response(io.BytesIO):headers={}
    def opener(request,timeout):
        calls.append(1)
        if len(calls)==1:raise HTTPError(ENDPOINT,503,'unavailable',{},None)
        return Response(b'var public_rfx_data=[];')
    read_bulk(PASSPortSettings(),ENDPOINT,opener=opener,sleep=sleeps.append)
    assert len(calls)==2 and sleeps==[1]
    def limited(request,timeout):raise HTTPError(ENDPOINT,429,'limited',{'Retry-After':'120'},None)
    with pytest.raises(ConnectorError,match='429'):
        read_bulk(PASSPortSettings(),ENDPOINT,opener=limited,sleep=lambda _:pytest.fail('no rate-limit retries'))
