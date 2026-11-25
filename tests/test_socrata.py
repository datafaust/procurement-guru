"""Synthetic fixtures only; no live HTTP or operational database access."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from procurement_guru.assessment import assess, DISQUALIFIED, MANUAL
from procurement_guru.config import Settings, load_settings, redact_credentials
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import SOCRATA_DATASETS, create_connector
from procurement_guru.connectors.socrata import SocrataConnector, fetch_json
from procurement_guru.db import Database, SCHEMA_VERSION
from procurement_guru.models import status
from procurement_guru.profile import load_profile
from procurement_guru.pipeline import ingest
from procurement_guru.report import render_report

NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)
FIXTURES = {name: json.loads((Path(__file__).parent / f'fixtures/{name}_sample.json').read_text())
            for name in ('delaware','montgomery')}


def connector(name, rows=None, **kwargs):
    rows = FIXTURES[name] if rows is None else rows
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query)
        offset, size = int(q['$offset'][0]), int(q['$limit'][0])
        return rows[offset:offset+size]
    return SocrataConnector(Settings(**kwargs), SOCRATA_DATASETS[name], fetch=fetch, now=NOW, sleep=lambda _:None)


@pytest.mark.parametrize('name', FIXTURES)
def test_mapping_provenance_and_idempotent_update(name):
    c = connector(name)
    row = c.normalize(FIXTURES[name][0], NOW.isoformat())
    assert row.source == name and row.source_record_id == FIXTURES[name][0][c.dataset.id_field]
    assert row.identity_key == 'id:' + row.source_record_id
    assert row.published_at == '2026-11-20' and row.due_at == '2099-01-04'
    assert row.due_precision == 'date' and row.source_timezone == 'America/New_York'
    assert row.description == '' and row.location is None
    assert json.loads(row.source_payload) == FIXTURES[name][0]
    assert status(asdict(row), NOW) == ('open','bid')
    with Database(':memory:') as db:
        result = ingest(db,c)
        assert result['inserted'] == len(FIXTURES[name])
        db.save_review(1,'pursue','human note','read package')
        db.save_assessment(1,assess(db.get(1),load_profile(),NOW))
        original_assessment = db.assessment(1)
        assert ingest(db,connector(name))['unchanged'] == len(FIXTURES[name])
        assert db.stats()['observations'] == len(FIXTURES[name])
        updated = [{**FIXTURES[name][0], c.dataset.fields['title']:'Revised synthetic SQL dashboard'}]
        assert ingest(db,connector(name,updated))['updated'] == 1
        assert db.get(1)['notes'] == 'human note' and db.get(1)['next_action'] == 'read package'
        assert db.get(1)['review_state'] == 'pursue' and db.assessment(1) == original_assessment
        assert db.stats()['observations'] == len(FIXTURES[name])+1
        assert db.connection.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION == 3


@pytest.mark.parametrize('name', FIXTURES)
def test_queries_and_checkpoint(name):
    calls, waits = [], []
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query); calls.append(q)
        return FIXTURES[name][int(q['$offset'][0]):int(q['$offset'][0])+int(q['$limit'][0])]
    d = replace(SOCRATA_DATASETS[name], query_filter="construction='N'")
    c = SocrataConnector(Settings(limit=3,page_size=2),d,fetch=fetch,sleep=waits.append,now=NOW)
    assert len(list(c.records())) == 3
    assert [q['$offset'] for q in calls] == [['0'],['2']]
    assert [q['$limit'] for q in calls] == [['2'],['1']]
    assert calls[0]['$where'] == [f"construction='N' AND {d.published_field} >= '2026-10-26T00:00:00' AND {d.published_field} < '2026-11-26T00:00:00'"]
    assert calls[0]['$order'] == [f'{d.published_field} DESC,{d.id_field} DESC,:id DESC']
    assert c.metadata['next_offset']==3 and c.metadata['limit_reached'] and not c.metadata['complete_window']
    assert waits == [.25]


@pytest.mark.parametrize('name', FIXTURES)
def test_partial_failure_and_dry_run(name):
    def fetch(url,settings):
        if parse_qs(urlsplit(url).query)['$offset'] == ['0']: return FIXTURES[name][:1]
        raise ConnectorError('mock unavailable')
    def make(): return SocrataConnector(Settings(limit=3,page_size=1), SOCRATA_DATASETS[name],fetch=fetch,sleep=lambda _:None)
    assert ingest(None,make(),dry_run=True)['inserted']==0
    with Database(':memory:') as db:
        c=make(); r=ingest(db,c)
        assert r['status']=='partial' and r['inserted']==1 and c.metadata['next_offset']==1
        assert db.stats()['recent_runs'][0]['status']=='partial'


@pytest.mark.parametrize('name', FIXTURES)
@pytest.mark.parametrize('change', ['missing_id','missing_title','bad_date','missing_date','bad_url'])
def test_malformed_and_uncertain_records(name,change):
    c=connector(name); row=dict(FIXTURES[name][0]); d=c.dataset
    if change=='missing_id':
        row.pop(d.id_field)
        with pytest.raises(ValueError): c.normalize(row,NOW.isoformat())
    elif change=='missing_title':
        row[d.fields['title']]=''
        with pytest.raises(ValueError): c.normalize(row,NOW.isoformat())
    elif change in {'bad_date','missing_date'}:
        row[d.fields['due_at']]='01/02/2027' if change=='bad_date' else None
        assert status(asdict(c.normalize(row,NOW.isoformat())),NOW)[0]=='unknown'
    else:
        row[d.fields.get('notice_url','unused_url')]='javascript:alert(1)'
        result=c.normalize(row,NOW.isoformat())
        assert urlsplit(result.notice_url).hostname == d.domain
        assert parse_qs(urlsplit(result.notice_url).query)['$where']==[f"{d.id_field}='{row[d.id_field]}'"]


@pytest.mark.parametrize('updates,expected', [({'status':'Closed'},'closed'),
    ({'status':'Active','cancelledpostponed':'Cancelled or Indefinitely Postponed'},'closed'),
    ({'status':'Active','cancelledpostponed':'unexpected'},'unknown'),
    ({'status':'Closed','cancelledpostponed':'unexpected'},'closed'),
    ({'status':None},'unknown'),({'status':'new unknown status'},'unknown'),
    ({'status':'Active'},'open')])
def test_montgomery_status_overrides_and_eligibility(updates,expected):
    row=asdict(connector('montgomery').normalize({**FIXTURES['montgomery'][0],**updates},NOW.isoformat()))
    assert status(row,NOW)[0]==expected
    a=assess({**row,'id':1},load_profile(),NOW)
    assert a['status']==expected
    assert a['eligibility']==(DISQUALIFIED if expected=='closed' else MANUAL)
    assert a['technical_score']>0
    assert any('Local Small Business' in c for c in a['concerns'])
    if expected!='open': assert a['actionability']!='bid'


def test_award_configuration_unknown_types_and_date_precision():
    d=replace(SOCRATA_DATASETS['montgomery'],kind='award')
    c=SocrataConnector(Settings(),d)
    row=asdict(c.normalize(FIXTURES['montgomery'][0],NOW.isoformat()))
    assert status(row,NOW)==('closed','partner_intel')
    c=connector('montgomery')
    assert c.normalize(FIXTURES['montgomery'][3],NOW.isoformat()).opportunity_type=='administrative'
    assert c.normalize(FIXTURES['montgomery'][4],NOW.isoformat()).opportunity_type=='solicitation'
    for text,state,precision in [('2026-11-25T00:00:00.000','unknown','date'),
        ('2026-11-25T11:00:00','closed','datetime'),('2027-11-07T01:30:00','unknown','unknown'),
        ('2099-01-04T15:00:00-05:00','open','datetime')]:
        row=asdict(c.normalize({**FIXTURES['montgomery'][0],'closingdate':text},NOW.isoformat()))
        assert status(row,NOW)[0]==state and row['due_precision']==precision
    assert status(asdict(connector('delaware').normalize(FIXTURES['delaware'][2],NOW.isoformat())),NOW)[0]=='closed'


@pytest.mark.parametrize('name', FIXTURES)
def test_shared_http_source_token_and_redaction(name,monkeypatch):
    key=SOCRATA_DATASETS[name].token_env
    monkeypatch.setenv(key,'per-source-secret'); monkeypatch.setenv('SOCRATA_APP_TOKEN','fallback-secret')
    calls=[]
    def opener(request,timeout):
        calls.append(request)
        if len(calls)==1: raise HTTPError(request.full_url,503,'retry',{'Retry-After':'2'},None)
        return BytesIO(b'[]')
    waits=[]
    assert fetch_json('https://example.org',Settings(),token_env=key,label=name,opener=opener,sleep=waits.append)==[]
    assert waits==[2] and calls[0].get_header('X-app-token')=='per-source-secret'
    assert 'per-source-secret' not in calls[0].full_url
    assert 'per-source-secret' not in str(redact_credentials({'error':'per-source-secret'}))
    monkeypatch.delenv(key)
    assert fetch_json('https://example.org',Settings(),token_env=key,opener=opener)==[]
    assert calls[-1].get_header('X-app-token')=='fallback-secret'


@pytest.mark.parametrize('name', FIXTURES)
def test_report_and_config(name,tmp_path):
    assert not load_settings(source=name).enabled
    config=tmp_path/'settings.toml';config.write_text(f'[{name}]\nenabled=true\ndays=60\nlimit=5\n')
    settings=load_settings(str(config),source=name)
    assert settings.enabled and settings.days==60 and settings.limit==5
    assert create_connector(name,settings).name==name
    with Database(':memory:') as db:
        ingest(db,connector(name)); profile=load_profile()
        for row in db.all(): db.save_assessment(row['id'],assess(row,profile,NOW))
        report=render_report(db,profile,now=NOW,source=name)
        assert name in report and SOCRATA_DATASETS[name].endpoint.split('/resource')[0] in report
        assert 'verify' in report.casefold() and 'Technical relevance only' in report
        if name=='montgomery': assert 'THE COUNTY MAKES NO REPRESENTATIONS' in report


@pytest.mark.parametrize('name', FIXTURES)
def test_cli_registration_and_source_routing(name,tmp_path,monkeypatch,capsys):
    from procurement_guru.cli import main
    monkeypatch.setattr('procurement_guru.cli.create_connector',lambda source,settings:connector(source))
    path=str(tmp_path/'cli.sqlite3')
    assert main(['--db',path,'ingest','--source',name])==0
    result=json.loads(capsys.readouterr().out); assert result['inserted']==len(FIXTURES[name])
    assert main(['--db',path,'assess','--source',name])==0
    assert main(['--db',path,'report','--source',name,'--output-dir',str(tmp_path)])==0
    assert list(tmp_path.glob(f'*-{name}.md'))


def test_registered_sources_browser_operations_filters_and_reports(tmp_path,monkeypatch):
    pytest.importorskip('flask')
    from procurement_guru.web import create_app
    from procurement_guru.operations import Operations
    path=tmp_path/'browser-copy.sqlite3'
    with Database(str(path)): pass
    config=tmp_path/'settings.toml'
    config.write_text('[nyc]\nenabled=false\n[sam]\nenabled=false\n[delaware]\nenabled=true\n[montgomery]\nenabled=true\n')
    monkeypatch.setattr('procurement_guru.operations.create_connector',lambda source,settings:connector(source))
    app=create_app(Settings(db=str(path),enabled=False,report_dir=str(tmp_path/'reports')),config_path=str(config))
    app.testing=True
    client=app.test_client()
    assert client.get('/sources').status_code==200
    for name in FIXTURES:
        assert f'Run {name} ingestion' in client.get('/sources').text
        assert f'<option>{name}</option>' in client.get('/reports').text
    with client.session_transaction() as session: csrf=session['csrf']
    def run(**form):
        assert client.post('/operations',data={'csrf':csrf,**form}).status_code==303
        manager=app.extensions['operations'];manager.thread.join(timeout=10)
        assert not manager.thread.is_alive()
        with Database(str(path)) as db: return Operations.history(db)[0]
    job=run(kind='refresh',source='all')
    assert job['status']=='partial'  # Explicitly disabled NYC/SAM, both new sources succeeded.
    assert job['results']['assessment']['assessed']==8
    for name in FIXTURES:
        assert job['results']['sources'][name]['inserted']==len(FIXTURES[name])
        assert f'{len(FIXTURES[name])} results' in client.get('/opportunities?source='+name).text
    with Database(str(path)) as db:
        md=[r for r in db.all('montgomery') if r['source_record_id']=='SYN-MD-01'][0]
        assert 'Local Small Business' in client.get(f"/opportunities/{md['id']}").text
        db.save_review(md['id'],'shortlisted','saved human decision','read terms')
    for name in FIXTURES:
        job=run(kind='refresh',source=name)
        assert job['results']['sources'][name]['unchanged']==len(FIXTURES[name])
        assert job['results']['assessment']['assessed']==0
    assert 'saved human decision' in client.get(f"/opportunities/{md['id']}").text
    assert 'montgomery' in client.get('/').text
    for name in ('all',*FIXTURES):
        job=run(kind='report',source=name)
        assert job['status']=='completed'
        url='/reports/'+job['results']['report']
        assert client.get(url).status_code==200
        assert client.get(url+'?download=1').status_code==200
    assert client.get('/reports/2026-11-25-unregistered.md').status_code==404
    assert client.post('/operations',data={'kind':'refresh','source':'montgomery'}).status_code==400


def test_source_types_outrank_title_acronyms_and_expired_unknown_status():
    c=connector('montgomery')
    row=asdict(c.normalize({**FIXTURES['montgomery'][0], 'type':'REOI',
                          'description':'Synthetic RFP planning expression of interest'},NOW.isoformat()))
    assert assess({**row,'id':1},load_profile(),NOW)['classification']=='administrative'
    row=asdict(c.normalize({**FIXTURES['montgomery'][0], 'status':None,
                          'closingdate':'2020-01-01'},NOW.isoformat()))
    assert status(row,NOW)[0]=='closed'


def test_custom_normalization_hook_registration_and_escaped_record_link(monkeypatch):
    from procurement_guru.connectors.registry import SOCRATA_CONNECTORS
    class Custom(SocrataConnector):
        def __init__(self,settings): super().__init__(settings,SOCRATA_DATASETS['delaware'])
        def canonical_record(self,record):
            return {**super().canonical_record(record),'description':record.get('scope')}
    monkeypatch.setitem(SOCRATA_CONNECTORS,'delaware',Custom)
    c=create_connector('delaware',Settings())
    record={**FIXTURES['delaware'][0],'contractnumber':"SYN'01",'bidurl':None,'scope':'Synthetic SQL ETL work'}
    row=c.normalize(record,NOW.isoformat())
    assert row.description=='Synthetic SQL ETL work'
    assert json.loads(row.source_payload)==record
    assert parse_qs(urlsplit(row.notice_url).query)['$where']==["contractnumber='SYN''01'"]


@pytest.mark.parametrize('updates', [{'status':{}},{'status':['Active']}, {'cancelledpostponed':{}}])
def test_invalid_status_field_types_cannot_corrupt_reporting(updates):
    c=connector('montgomery',[{**FIXTURES['montgomery'][0],**updates}])
    with Database(':memory:') as db:
        result=ingest(db,c)
        assert result['rejected']==1 and result['status']=='partial'
        assert db.stats()['opportunities']==0
        assert 'No viable open solicitation candidates' in render_report(db,load_profile(),now=NOW)
