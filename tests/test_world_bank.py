from dataclasses import asdict
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from procurement_guru.assessment import assess, MANUAL, DISQUALIFIED
from procurement_guru.config import Settings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import create_connector, LIVE_SOURCES, SOURCE_INFO
from procurement_guru.connectors.world_bank import WorldBankConnector, ENDPOINT
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

ROWS = json.loads((Path(__file__).parent / 'fixtures/world_bank.json').read_text())
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def connector(rows=ROWS, **options):
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query)
        offset, size = int(q['os'][0]), int(q['rows'][0])
        return {'procnotices':rows[offset:offset+size], 'total':str(len(rows)), 'os':str(offset)}
    return WorldBankConnector(Settings(**options), fetch=fetch, sleep=lambda _:None, now=NOW)


def test_mapping_provenance_and_unknown_eligibility():
    row = asdict(connector().normalize(ROWS[0], NOW.isoformat()))
    assert row['source_record_id'] == 'OP99000001'
    assert row['agency'] == 'Synthetic Ministry of Health' and row['location'] == 'Kenya'
    assert row['published_at'] == '2026-11-24' and row['published_text'] == '24-Nov-2026'
    assert row['due_at'] == '2026-12-15' and row['due_precision'] == 'date'
    assert row['source_timezone'] == 'unknown'
    assert row['solicitation_id'] == 'SYN-WB-01'
    assert 'Develop a health information system' in row['description'] and '<p>' not in row['description']
    assert json.loads(row['source_payload']) == ROWS[0]
    assert parse_qs(urlsplit(row['notice_url']).query)['id'] == ['OP99000001']
    assert status(row,NOW) == ('open','bid')
    result = assess({**row,'id':1},load_profile(),NOW)
    assert result['eligibility'] == MANUAL and result['technical_score'] >= 65
    assert any('US-based' in x for x in result['missing_information'])


def test_paging_publication_window_cap_and_metadata():
    c = connector(limit=3,page_size=2)
    fetch = c.fetch
    calls=[]
    def record(url,settings):
        calls.append(parse_qs(urlsplit(url).query)); return fetch(url,settings)
    c.fetch=record
    with Database(':memory:') as db:
        assert ingest(db,c)['inserted']==3
    assert [q['os'] for q in calls] == [['0'],['2']]
    assert [q['rows'] for q in calls] == [['2'],['1']]
    assert calls[0]['submission_strdate'] == ['2026-10-26']
    assert calls[0]['submission_enddate'] == ['2026-11-25']
    assert calls[0]['srt']==['submission_date'] and calls[0]['order']==['desc']
    assert c.metadata['limit_reached'] and not c.metadata['complete_window']
    assert c.metadata['next_offset']==3
    c=connector(page_size=1000); assert len(list(c.records()))==5
    assert c.metadata['complete_window'] and not c.metadata['limit_reached']


def test_repeat_updates_review_and_report():
    with Database(':memory:') as db:
        assert ingest(db,connector())['inserted']==5
        db.save_review(1,'shortlisted','human decision','inspect eligibility')
        assert ingest(db,connector())['unchanged']==5
        changed=[{**ROWS[0],'notice_text':'Updated DHIS2 data quality scope'},*ROWS[1:]]
        assert ingest(db,connector(changed))['updated']==1
        assert db.get(1)['notes']=='human decision'
        profile=load_profile()
        for row in db.all():db.save_assessment(row['id'],assess(row,profile,NOW))
        report=render_report(db,profile,now=NOW,source='world_bank')
        assert ENDPOINT in report and 'P999001' in report and 'Kenya' in report
        assert 'US-based' in report and 'timezone unverified' in report
        assert 'World Bank coverage' in report


@pytest.mark.parametrize('index,kind,state,action',[(0,'solicitation','open','bid'),
    (1,'presolicitation','unknown','monitor'),(2,'award','closed','partner_intel'),
    (3,'IFB','closed','monitor'),(4,'IFB','unknown','unknown')])
def test_lifecycle_and_assessment(index,kind,state,action):
    row={**asdict(connector().normalize(ROWS[index],NOW.isoformat())),'id':1}
    a=assess(row,load_profile(),NOW)
    assert a['classification']==kind
    assert status(row,NOW)==(state,action)
    assert a['eligibility'] != 'ELIGIBLE FOR FURTHER REVIEW'
    if index==3:
        assert a['eligibility']==DISQUALIFIED
        assert any('notice_status=Cancelled' in x['evidence'] for x in a['eligibility_evidence'])


@pytest.mark.parametrize('due,expected,precision',[(None,None,'unknown'),('12/01/2026',None,'unknown'),
    ('2026-11-25T00:00:00Z','unknown','date'),('2020-01-01T00:00:00Z','closed','date'),
    ('2026-12-01T14:00:00',None,'unknown')])
def test_conservative_dates(due,expected,precision):
    row=asdict(connector().normalize({**ROWS[0],'submission_deadline_date':due},NOW.isoformat()))
    assert row['due_precision']==precision
    assert status(row,NOW)[0]==(expected or 'unknown')
    if due is None:assert row['due_at'] is None  # submission_date is never a deadline


@pytest.mark.parametrize('payload',[{},None,{'procnotices':{},'total':'1','os':'0'},
    {'procnotices':[],'total':'1','os':'0'},{'procnotices':ROWS,'total':'5','os':'7'}])
def test_bad_pages(payload):
    c=WorldBankConnector(Settings(),fetch=lambda *_:payload,now=NOW)
    with Database(':memory:') as db:
        assert ingest(db,c)['status']=='failed'
        assert not db.all()


def test_partial_failure_and_invalid_record():
    c=connector(page_size=1)
    fetch=c.fetch
    def fail(url,settings):
        if parse_qs(urlsplit(url).query)['os']==['1']:raise ConnectorError('synthetic outage')
        return fetch(url,settings)
    c.fetch=fail
    with Database(':memory:') as db:
        r=ingest(db,c)
        assert r['status']=='partial' and r['inserted']==1 and c.metadata['next_offset']==1
        r=ingest(db,connector([{},ROWS[0]]))
        assert r['rejected']==1 and r['unchanged']==1 and r['status']=='partial'
    c=connector([ROWS[0],ROWS[0]],page_size=1)
    with Database(':memory:') as db:assert ingest(db,c)['status']=='partial'


def test_shared_retries_without_socrata_credential(monkeypatch):
    from procurement_guru.connectors.socrata import fetch_json
    monkeypatch.setenv('SOCRATA_APP_TOKEN','must-not-send')
    calls=[];waits=[]
    def opener(request,timeout):
        calls.append(request)
        if len(calls)==1:raise HTTPError(request.full_url,429,'retry',{'Retry-After':'2'},None)
        return BytesIO(b'{"procnotices":[],"total":"0","os":"0"}')
    monkeypatch.setattr('procurement_guru.connectors.world_bank.fetch_json',lambda url,settings,**kw:
        fetch_json(url,settings,opener=opener,sleep=waits.append,**kw))
    assert list(WorldBankConnector(Settings()).records())==[]
    assert waits==[2] and calls[0].get_header('X-app-token') is None


def test_registration_cli_and_config(tmp_path,monkeypatch,capsys):
    from procurement_guru.cli import main
    assert 'world_bank' in LIVE_SOURCES and 'no key' in SOURCE_INFO['world_bank']['ready']
    assert not load_settings(source='world_bank').enabled
    path=tmp_path/'config.toml';path.write_text('[world_bank]\nenabled=true\ndays=60\nlimit=3\n')
    s=load_settings(str(path),source='world_bank')
    assert s.enabled and s.days==60 and s.limit==3
    assert create_connector('world_bank',s).name=='world_bank'
    monkeypatch.setattr('procurement_guru.cli.create_connector',lambda *_:connector())
    db=str(tmp_path/'cli.sqlite3')
    assert main(['--db',db,'ingest','--source','world_bank'])==0
    assert json.loads(capsys.readouterr().out)['inserted']==5
    assert main(['--db',db,'assess','--source','world_bank'])==0
    assert main(['--db',db,'report','--source','world_bank','--output-dir',str(tmp_path)])==0
    assert list(tmp_path.glob('*-world_bank.md'))


def test_browser_refresh_explorer_and_reports(tmp_path,monkeypatch):
    pytest.importorskip('flask')
    from procurement_guru.web import create_app
    from procurement_guru.operations import Operations
    path=str(tmp_path/'web.sqlite3')
    with Database(path):pass
    config=tmp_path/'config.toml';config.write_text('[world_bank]\nenabled=true\n')
    monkeypatch.setattr('procurement_guru.operations.create_connector',lambda *_:connector())
    app=create_app(Settings(db=path,report_dir=str(tmp_path/'reports')),config_path=str(config));app.testing=True
    client=app.test_client()
    assert 'Run world_bank ingestion' in client.get('/sources').text
    with client.session_transaction() as session:csrf=session['csrf']
    def run(kind):
        assert client.post('/operations',data={'csrf':csrf,'kind':kind,'source':'world_bank'}).status_code==303
        app.extensions['operations'].thread.join(timeout=10)
        with Database(path) as db:return Operations.history(db)[0]
    result=run('refresh')
    assert result['status']=='completed' and result['results']['sources']['world_bank']['inserted']==5
    assert result['results']['assessment']['assessed']==5
    assert '5 results' in client.get('/opportunities?source=world_bank').text
    detail=client.get('/opportunities/1').text
    assert 'P999001' in detail and 'Kenya' in detail and '14:00' in detail
    assert run('refresh')['results']['sources']['world_bank']['unchanged']==5
    result=run('report'); assert result['status']=='completed'
    assert client.get('/reports/'+result['results']['report']).status_code==200


@pytest.mark.parametrize('text',['monitoring and evaluation','M&E','MEL','DHIS2','digital health',
    'health information systems','indicator reporting','data quality','program performance'])
def test_profile_vocabulary(text):
    row={**asdict(connector().normalize({**ROWS[0],'bid_description':text,'notice_text':''},NOW.isoformat())),'id':1}
    assert assess(row,load_profile(),NOW)['technical_score']>0
