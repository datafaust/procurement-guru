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
PLACEHOLDER_SUB = json.loads((FIXTURE.parent/'checkbook_placeholder_subcontract.json').read_text())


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


@pytest.mark.parametrize('older_version', ['1', '', 'not published'])
def test_authoritative_normalization_assessment_and_provenance(older_version, monkeypatch):
    from procurement_guru.assessment import content_fingerprint, stale
    from procurement_guru.explorer import Explorer

    profile = load_profile()
    c = connector()
    newer = {**ROWS[1], 'prime_contract_purpose': 'Python ETL data engineering',
             'prime_contract_registration_date': '2026-11-02'}
    newer = {**newer, '_transactions': [newer, newer]}
    older = {**ROWS[0], 'prime_contract_version': older_version,
             'prime_contract_purpose': 'Hardware equipment only'}
    first_seen = '2026-11-23T12:00:00+00:00'
    later_seen = '2026-11-24T12:00:00+00:00'
    with Database(':memory:') as db:
        db.upsert(c.normalize(newer, first_seen))
        db.save_review(1, 'seek_subcontracting', 'keep notes', 'check scope')
        original = db.get(1)
        a = assess(original, profile, NOW)
        db.save_assessment(1, a)
        assert db.upsert(c.normalize(older, later_seen)) == 'updated'
        row = db.get(1)
        assert row['title'] == newer['prime_contract_purpose']
        assert row['published_at'] == original['published_at']
        assert row['retrieved_at'] == first_seen and row['last_seen_at'] == later_seen
        assert row['notes'] == 'keep notes' and row['next_action'] == 'check scope'
        assert content_fingerprint(row) == a['content_fingerprint']
        assert not stale(db.assessment(1), row, profile, NOW)
        assert Explorer(db, profile, NOW).describe(row, a)['freshness'] == 'current'
        def unexpected_assessment(*args, **kwargs):
            pytest.fail('Current persisted assessment should be reused')
        monkeypatch.setattr('procurement_guru.awards.assess', unexpected_assessment)
        lead = subcontracting_leads(db, profile, now=NOW)[0]['contracts'][0]
        assert lead['contract_version'] == '2' and lead['purpose'] == row['title']
        assert lead['retrieved_at'] == first_seen
        assert lead['technical_score'] == a['technical_score']
        for payload in (older, newer):
            assert db.upsert(c.normalize(payload, NOW.isoformat())) == 'unchanged'
        observations = db.connection.execute(
            'SELECT retrieved_at,source_payload FROM observations ORDER BY id').fetchall()
        assert [(o[0], json.loads(o[1])) for o in observations] == [(first_seen, newer), (later_seen, older)]
        assert db.get(1)['review_state'] == 'seek_subcontracting'
        report = render_report(db, profile, now=NOW, source='checkbook')
        assert newer['prime_contract_purpose'] in report and older['prime_contract_purpose'] not in report


def test_checkbook_historical_winner_repaired_on_refresh():
    c = connector()
    with Database(':memory:') as db:
        db.upsert(c.normalize(ROWS[1], '2026-11-23T12:00:00+00:00'))
        # Simulate a pre-fix out-of-order import without modifying a real database.
        old = c.normalize(ROWS[0], '2026-11-24T12:00:00+00:00')
        db.connection.execute('UPDATE opportunities SET source_payload=?,title=?',
                              (old.source_payload, 'legacy stale title'))
        db.connection.commit()
        db.upsert(old)
        row = db.get(1)
        assert json.loads(row['source_payload'])['prime_contract_version'] == '2'
        assert row['retrieved_at'] == '2026-11-23T12:00:00+00:00'
        assert row['title'] == ROWS[1]['prime_contract_purpose']


@pytest.mark.parametrize('state', ['skip', 'submitted', 'won', 'lost'])
def test_leads_respect_report_review_exclusions(state):
    profile = load_profile()
    with Database(':memory:') as db:
        ingest(db, connector([ROWS[1]]))
        db.save_assessment(1, assess(db.get(1), profile, NOW))
        assert subcontracting_leads(db, profile, now=NOW)
        db.save_review(1, state, 'reviewer decision', 'no outreach')
        before = db.stats()['observations']
        assert ingest(db, connector([ROWS[1]]))['unchanged'] == 1
        assert subcontracting_leads(db, profile, now=NOW) == []
        report = render_report(db, profile, now=NOW, source='checkbook')
        assert 'Example Analytics LLC' not in report
        assert ROWS[1]['prime_contract_id'] not in report
        assert db.get(1)['review_state'] == state
        assert db.get(1)['notes'] == 'reviewer decision'
        assert db.get(1)['next_action'] == 'no outreach'
        assert db.stats()['observations'] == before
        assert db.assessment(1) is not None



def test_distinct_unidentified_subcontracts_and_historical_provenance():
    c = connector()
    profile = load_profile()
    first_seen, later_seen = '2026-11-23T12:00:00+00:00', '2026-11-24T12:00:00+00:00'
    sub = {**ROWS[2], 'prime_contract_version': '1', 'sub_contract_reference_id': ''}
    other = {**sub, 'sub_contract_purpose': 'Python document processing',
             'sub_contract_current_amount': '7000.00', 'sub_vendor_paid_to_date': '2000.00'}
    old_payload = {**sub, '_transactions': [sub, other, sub]}
    newest = {**ROWS[1], 'prime_contract_version': '3'}  # No subs in this amendment.
    with Database(':memory:') as db:
        db.upsert(c.normalize(old_payload, first_seen))
        db.save_review(1, 'seek_subcontracting', 'retain history', 'verify current arrangements')
        db.upsert(c.normalize(newest, later_seen))
        contract = subcontracting_leads(db, profile, now=NOW)[0]['contracts'][0]
        assert contract['contract_version'] == '3'
        evidence = contract['subcontracts']
        assert len(evidence) == 2
        assert {s['sub_contract_purpose'] for s in evidence} == {'SQL analytics', 'Python document processing'}
        assert {s['sub_contract_current_amount'] for s in evidence} == {'5000.00', '7000.00'}
        assert {s['sub_vendor_paid_to_date'] for s in evidence} == {'1000.00', '2000.00'}
        for item in evidence:
            assert item['prime_contract_version'] == '1'
            assert item['prime_contract_id'] == newest['prime_contract_id']
            assert item['retrieved_at'] == first_seen
            assert item['retrieval_timestamps'] == [first_seen]
            assert item['current_status'] == 'unknown'
            assert item['source'] == 'checkbook'
            assert item['source_url'] == db.get(1)['notice_url']
        assert db.upsert(c.normalize(old_payload, NOW.isoformat())) == 'unchanged'
        assert db.upsert(c.normalize(newest, NOW.isoformat())) == 'unchanged'
        assert subcontracting_leads(db, profile, now=NOW)[0]['contracts'][0]['subcontracts'] == evidence
        assert db.stats()['observations'] == 2
        assert db.get(1)['notes'] == 'retain history'
        assert db.get(1)['review_state'] == 'seek_subcontracting'
        markdown = render_leads(subcontracting_leads(db, profile, now=NOW))
        assert 'SQL analytics' in markdown and 'Python document processing' in markdown
        from procurement_guru.report import md
        assert md(first_seen) in markdown and 'current status is unknown' in markdown


def test_referenced_subcontract_changes_and_repeated_evidence_are_preserved():
    c = connector()
    first, second = '2026-11-23T12:00:00+00:00', '2026-11-24T12:00:00+00:00'
    sub = ROWS[2]
    changed = {**sub, 'sub_vendor_paid_to_date': '2500.00'}
    with Database(':memory:') as db:
        db.upsert(c.normalize({**sub, '_transactions': [sub, sub]}, first))
        # A changed payment with the same reference is separate evidence.
        payload = {**changed, '_transactions': [sub, changed, changed]}
        db.upsert(c.normalize(payload, second))
        contract = subcontracting_leads(db, load_profile(), now=NOW)[0]['contracts'][0]
        evidence = contract['subcontracts']
        assert len(evidence) == 2
        assert {s['sub_contract_reference_id'] for s in evidence} == {'SUB1'}
        original = next(s for s in evidence if s['sub_vendor_paid_to_date'] == '1000.00')
        assert original['retrieved_at'] == first
        assert original['retrieval_timestamps'] == [first, second]
        assert db.upsert(c.normalize(payload, NOW.isoformat())) == 'unchanged'
        assert subcontracting_leads(db, load_profile(), now=NOW)[0]['contracts'][0]['subcontracts'] == evidence


@pytest.mark.parametrize('fields,expected', [
    ({}, False),
    (PLACEHOLDER_SUB, False),
    ({**PLACEHOLDER_SUB, 'sub_contract_status': 'Approved', 'sub_vendor_mwbe': 'Yes'}, False),
    ({**PLACEHOLDER_SUB, 'sub_vendor': ' n/a ', 'sub_contract_purpose': ' NULL ',
      'sub_contract_reference_id': 'unknown', 'sub_contract_current_amount': '$0.00',
      'sub_vendor_paid_to_date': '-0.00'}, False),
    ({**PLACEHOLDER_SUB, 'sub_contract_current_amount': 'NaN',
      'sub_vendor_paid_to_date': 'not published'}, False),
    *[({**PLACEHOLDER_SUB, key: value}, True) for key, value in [
        ('sub_vendor', 'Example Sub LLC'), ('sub_vendor_code', '123'),
        ('sub_contract_reference_id', 'SUB1'), ('sub_contract_purpose', 'SQL analytics'),
        ('sub_contract_start_date', '2026-01-01'), ('sub_contract_end_date', '2027-12-31'),
        ('sub_contract_registration_date', '2026-11-01'),
        ('sub_contract_original_amount', '100.00'), ('sub_contract_current_amount', '$1,000.00'),
        ('sub_vendor_paid_to_date', '0.01'), ('sub_contract_current_amount', '-25.00'),
    ]],
])
def test_subcontract_evidence_requires_substantive_facts(fields, expected):
    # A prime's Yes indicator and status/default flags cannot create evidence.
    prime = {k: v for k, v in ROWS[0].items() if not k.startswith('sub_')}
    payload = {**prime, **fields}
    with Database(':memory:') as db:
        db.upsert(connector().normalize(payload, NOW.isoformat()))
        evidence = subcontracting_leads(db, load_profile(), now=NOW)[0]['contracts'][0]['subcontracts']
        assert bool(evidence) is expected
        if expected:
            assert {k: v for k, v in evidence[0].items() if k.startswith('sub_')} == fields
        assert json.loads(db.get(1)['source_payload']) == payload


def test_placeholder_filter_preserves_history_and_all_leads_projections(tmp_path, capsys):
    from procurement_guru.cli import main
    from procurement_guru.config import Settings
    from procurement_guru.web import create_app

    path = str(tmp_path/'evidence.sqlite3')
    c, profile = connector(), load_profile()
    first, second = '2026-11-23T12:00:00+00:00', '2026-11-24T12:00:00+00:00'
    placeholder = {**ROWS[0], **PLACEHOLDER_SUB}
    # No identity, but a real scope and payment: retain this historical evidence.
    substantive = {**placeholder, 'sub_contract_purpose': 'Historical SQL integration',
                   'sub_vendor_paid_to_date': '125.00'}
    old = {**placeholder, '_transactions': [placeholder, substantive, substantive]}
    latest = {**placeholder, 'prime_contract_version': '3', '_transactions': [placeholder]}
    empty = {**placeholder, 'prime_contract_id': ROWS[-1]['prime_contract_id']}
    with Database(path) as db:
        db.upsert(c.normalize(old, first))
        db.save_review(1, 'seek_subcontracting', 'retain review', 'verify history')
        db.upsert(c.normalize(latest, second))
        db.upsert(c.normalize(empty, second))
        before = [tuple(r) for r in db.connection.execute('SELECT * FROM observations ORDER BY id')]
        groups = subcontracting_leads(db, profile, now=NOW)
        contracts = {v['contract_id']: v for v in groups[0]['contracts']}
        evidence = contracts[placeholder['prime_contract_id']]['subcontracts']
        assert len(evidence) == 1
        assert evidence[0]['prime_contract_version'] == '1'
        assert evidence[0]['retrieval_timestamps'] == [first]
        assert evidence[0]['current_status'] == 'unknown'
        assert contracts[empty['prime_contract_id']]['subcontracts'] == []
        markdown = render_leads(groups)
        report = render_report(db, profile, now=NOW, source='checkbook')
        for output in (markdown, report):
            assert 'recorded subcontract observations: 1' in output
            assert 'recorded subcontract observations: 0; evidence: not stated' in output
            assert 'Historical SQL integration' in output
            assert 'sub\\_vendor\\_mwbe' in output  # Raw fields retained, Markdown escaped.
        for payload, timestamp in ((old, first), (latest, second), (empty, second)):
            assert db.upsert(c.normalize(payload, timestamp)) == 'unchanged'
        assert [tuple(r) for r in db.connection.execute('SELECT * FROM observations ORDER BY id')] == before
        assert [json.loads(r[3]) for r in before] == [old, latest, empty]
        assert db.get(1)['notes'] == 'retain review'
        assert db.get(1)['next_action'] == 'verify history'

    assert main(['--db', path, 'leads']) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli['contractors'] == groups
    assert main(['--db', path, 'leads', '--format', 'markdown']) == 0
    assert capsys.readouterr().out.strip() == markdown.strip()
    app = create_app(Settings(db=path))
    app.testing = True
    response = app.test_client().get('/subcontracting-leads')
    assert response.status_code == 200
    assert response.data.count(b'<pre>') == 1
    assert b'Historical SQL integration' in response.data
    assert b'Subcontracting evidence: not stated.' in response.data
    with Database(path) as db:
        assert [tuple(r) for r in db.connection.execute('SELECT * FROM observations ORDER BY id')] == before
