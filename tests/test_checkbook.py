from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from procurement_guru.config import CheckbookSettings, load_settings
from procurement_guru.connectors.checkbook import CheckbookConnector, ConnectorError, parse_response, fetch_xml
from procurement_guru.connectors.registry import create_connector, SOURCE_INFO
from procurement_guru.db import Database
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.assessment import assess
from procurement_guru.awards import subcontracting_leads, render_leads, money
from procurement_guru.models import status
from procurement_guru.report import render_report

NOW = datetime(2026,11,25,tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent/'fixtures/checkbook_sample.xml'
TOTAL, ROWS = parse_response(FIXTURE.read_bytes())


def connector(rows=None, **options):
    rows = ROWS if rows is None else rows
    settings = CheckbookSettings(**options)
    def fetch(body,settings):
        root = ET.fromstring(body)
        offset,size = int(root.findtext('records_from'))-1,int(root.findtext('max_records'))
        return len(rows),rows[offset:offset+size]
    return CheckbookConnector(settings,fetch=fetch,sleep=lambda _:None,now=NOW)


def test_filters_pagination_and_consolidation():
    c=connector(page_size=2,purpose='data & analytics',agency_code='858',industry='4',
        vendor_code='000123',vendor_name='Example',min_value='100',max_value='50000')
    root=ET.fromstring(c.request(3,2))
    criteria={n.findtext('name'):n for n in root.findall('search_criteria/criteria')}
    assert criteria['purpose'].findtext('value')=='data & analytics'
    assert criteria['current_amount'].findtext('start')=='100'
    assert criteria['registration_date'].findtext('end')=='2026-11-25'
    assert criteria['status'].findtext('value')=='registered'
    result=list(c.records())
    assert len(result)==2 and c.metadata['scanned']==5
    assert len(result[0]['_transactions'])==4
    assert result[0]['prime_contract_version']=='2'
    assert c.metadata['complete_window']
    c=connector(limit=2,page_size=1)
    assert len(list(c.records()))==1 and c.metadata['limit_reached']


def test_idempotent_updates_reviews_award_classification_and_report():
    profile=load_profile()
    with Database(':memory:') as db:
        assert ingest(db,connector())['inserted']==2
        db.save_review(1,'seek_subcontracting','human notes','verify teaming fit')
        assert ingest(db,connector())['unchanged']==2
        changed=[{**r,'prime_contract_current_amount':'75000.00'} for r in ROWS]
        assert ingest(db,connector(changed))['updated']==2
        assert db.get(1)['notes']=='human notes'
        for row in db.all():
            a=assess(row,profile,NOW)
            assert a['classification']=='award' and a['actionability']=='partner_intel'
            assert status(row,NOW)==('closed','partner_intel')
            assert '/smart_search/citywide?search_term=' in row['notice_url']
            db.save_assessment(row['id'],a)
        groups=subcontracting_leads(db,profile,now=NOW)
        assert len(groups)==1 and len(groups[0]['contracts'])==2
        assert 'provisional' in groups[0]['identity_confidence']
        first=next(c for c in groups[0]['contracts'] if c['contract_id']=='CT185820260000001')
        assert first['contract_value']=='75000.00' and first['spending']=='12345.67'
        assert len(first['subcontracts'])==1  # Repeated subcontract rows, not additional budgets.
        assert first['potentially_ongoing'] is True
        assert first['notes']=='human notes'
        report=render_report(db,profile,now=NOW,source='checkbook')
        assert 'Subcontracting Leads' in report and 'not active solicitations' in report
        assert '12345' in report and 'Official contract search' in report and 'human notes' in report
        assert 'No viable open solicitation' in report


def test_identifier_grouping_and_unknown_dates():
    rows=[{**r,'prime_vendor_code':'123','prime_contract_end_date':'ambiguous'} for r in ROWS]
    rows[-1]={**rows[-1],'prime_vendor':'Different name, same source ID'}
    with Database(':memory:') as db:
        ingest(db,connector(rows))
        groups=subcontracting_leads(db,load_profile(),now=NOW)
        assert len(groups)==1 and groups[0]['contractor_id']=='123'
        assert all(c['potentially_ongoing'] is None for c in groups[0]['contracts'])
        assert all(db.get(c['opportunity_id'])['due_at'] is None for c in groups[0]['contracts'])


def test_higher_version_survives_later_lower_version_and_missing_names_do_not_merge():
    with Database(':memory:') as db:
        ingest(db,connector())
        ingest(db,connector([{**ROWS[0],'prime_contract_current_amount':'999999'}]))
        contract=subcontracting_leads(db,load_profile(),now=NOW)[0]['contracts'][0]
        assert contract['contract_version']=='2' and contract['contract_value']=='50000.00'
    with Database(':memory:') as db:
        ingest(db,connector([{**r,'prime_vendor':''} for r in ROWS]))
        assert len(subcontracting_leads(db,load_profile(),now=NOW))==2


@pytest.mark.parametrize('data',[
    b'<html>access challenge</html>', b'not XML',
    b'<!DOCTYPE response><response/>',
    b'<response><status><result>failure</result></status></response>',
    b'<response><status><result>success</result></status><result_records><record_count>2</record_count></result_records></response>'
])
def test_invalid_api_responses(data):
    with pytest.raises(ConnectorError): parse_response(data)


def test_failed_page_visible_and_existing_data_preserved():
    with Database(':memory:') as db:
        ingest(db,connector())
        c=connector(page_size=1)
        calls=[]
        def fail(body,settings):
            calls.append(body)
            if len(calls)==1:return 3,[ROWS[0]]
            raise ConnectorError('fixture failure')
        c.fetch=fail
        result=ingest(db,c)
        assert result['status']=='failed' and 'fixture failure' in result['errors']
        assert db.stats()['opportunities']==2
        assert db.stats()['recent_runs'][0]['status']=='failed'


def test_settings_cli_and_web(tmp_path,capsys):
    from procurement_guru.cli import main
    path=tmp_path/'config.toml'
    path.write_text('[checkbook]\npurpose="analytics"\n')
    settings=load_settings(str(path),source='checkbook')
    assert settings.purpose=='analytics' and not settings.enabled
    assert create_connector('checkbook',settings).name=='checkbook'
    assert 'anonymous' in SOURCE_INFO['checkbook']['access'] or SOURCE_INFO['checkbook']['credential']=='none'
    dbpath=str(tmp_path/'test.sqlite3')
    with Database(dbpath) as db:
        ingest(db,connector())
    assert main(['--db',dbpath,'leads','--format','markdown'])==0
    assert 'Example Analytics' in capsys.readouterr().out
    from procurement_guru.web import create_app
    app=create_app(replace(settings,db=dbpath))
    app.config['TESTING']=True
    response=app.test_client().get('/subcontracting-leads')
    assert response.status_code==200
    assert b'Example Analytics' in response.data and b'review contract' in response.data


@pytest.mark.parametrize('options',[{'min_value':'NaN'},{'min_value':'-1'}, {'min_value':'3','max_value':'2'},
    {'purpose':'x'*101},{'registration_after':'not-date'}])
def test_invalid_settings(options):
    with pytest.raises(ValueError):CheckbookSettings(**options)


def test_money_and_missing_id():
    assert money('0.00')=='0.00' and money('NaN') is None and money('-') is None
    with pytest.raises(ValueError):connector().normalize({},NOW.isoformat())


def test_transport_retry_and_request():
    from urllib.error import HTTPError
    from io import BytesIO
    calls=[]; delays=[]
    def opener(request,timeout):
        calls.append(request)
        if len(calls)==1:raise HTTPError(request.full_url,429,'slow',{'Retry-After':'2'},None)
        return BytesIO(FIXTURE.read_bytes())
    total,rows=fetch_xml(b'<request/>',CheckbookSettings(),opener=opener,sleep=delays.append)
    assert total==5 and len(rows)==5 and delays==[2]
    assert calls[0].get_method()=='POST'
