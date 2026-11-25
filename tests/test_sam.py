"""Synthetic/mocked federal integration; no live credentials or network."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit, quote

import pytest

from procurement_guru.assessment import assess, stale, content_fingerprint, MANUAL, DISQUALIFIED, ELIGIBLE
from procurement_guru.cli import main
from procurement_guru.config import SAMSettings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.sam_gov import SAMConnector, SAMFixtureConnector, fetch_json, classify, sanitize, NoRedirect
from procurement_guru.connectors.nyc_city_record import NYCConnector
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile, Profile
from procurement_guru.report import render_report, write_report

FIXTURE = Path(__file__).parent / 'fixtures/sam_sample.json'
ROWS = json.loads(FIXTURE.read_text())
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def normalized(**changes):
    return asdict(SAMConnector(SAMSettings()).normalize({**ROWS[0], **changes}, NOW.isoformat()))


def envelope(rows, total=None, offset=0):
    return {'opportunitiesData': rows, 'totalRecords': len(rows) if total is None else total, 'offset': offset}


def test_config(tmp_path, monkeypatch):
    cfg = tmp_path / 'settings.toml'
    cfg.write_text('[nyc]\nlimit=7\n[sam]\nlimit=50\ndays=14\nnaics=["541511"]\nstate="NY"\n')
    assert load_settings(str(cfg)).limit == 7
    sam = load_settings(str(cfg), source='sam')
    assert isinstance(sam, SAMSettings) and sam.limit == 50 and sam.days == 14
    assert sam.naics == ['541511'] and sam.state == 'NY'
    monkeypatch.setenv('SAM_API_KEY', 'synthetic-secret')
    assert 'synthetic-secret' not in repr(sam)


@pytest.mark.parametrize('kw', [{'days': 366}, {'ptypes': ['bad']}, {'naics': ['54151']},
                                {'psc': ['invalid']}, {'state': 'New York'}, {'zip': 10001},
                                {'max_requests': 0}, {'page_size': 1001}, {'naics': '541511'}])
def test_bad_config(kw):
    with pytest.raises(ValueError):
        SAMSettings(**kw)


def test_normalization_metadata_and_no_description_request():
    row = normalized()
    assert row['source'] == 'sam' and row['source_record_id'] == 'synthetic-sam-1'
    assert row['solicitation_id'] == 'SYN-FED-001'
    assert row['published_at'] == '2026-11-20'
    assert row['due_at'] == '2099-12-28T17:00:00-05:00'
    assert row['description'] == '' and 'API reference' in row['warnings']
    assert row['location'] == 'New York, NY, USA'
    assert json.loads(row['source_payload']) == ROWS[0]
    assert status(row, NOW) == ('open', 'bid')
    a = assess(row, load_profile(), NOW)
    assert a['technical_score'] == 100 and a['eligibility'] == MANUAL
    assert a['source_classification']['type'] == ROWS[0]['type']
    assert any('small_business' in c for c in a['concerns'])
    assert 'description not stated' in a['missing_information']
    assert a['bid_no_bid_score'] is None


@pytest.mark.parametrize('kind,expected', [('Solicitation', 'solicitation'), ('Combined Synopsis/Solicitation', 'combined_synopsis'),
    ('Presolicitation', 'presolicitation'), ('Sources Sought', 'sources_sought'), ('Request for Information', 'RFI'),
    ('Special Notice', 'special_notice'), ('Award Notice', 'award'), ('Intent to Award', 'intent_to_award'),
    ('Amendment', 'amendment'), ('Cancelled', 'cancelled'), ('Unrecognized', 'unknown')])
def test_types(kind, expected):
    row = normalized(type=kind)
    a = assess(row, load_profile(), NOW)
    assert a['classification'] == expected
    if expected not in {'solicitation', 'combined_synopsis'}:
        assert a['actionability'] != 'bid' and a['eligibility'] != ELIGIBLE


@pytest.mark.parametrize('title,expected', [('RFI Python SQL', 'RFI'), ('Amendment to Python SQL', 'amendment'),
    ('Notice of intent to award Python SQL', 'intent_to_award')])
def test_title_hints_cannot_promote_intelligence(title, expected):
    assert classify({'title': title, 'type': 'Solicitation'}) == expected
    assert classify({'title': title, 'type': 'Award Notice'}) == 'award'
    assert classify({'title': 'RFP Python SQL', 'type': 'Presolicitation'}) == 'presolicitation'


@pytest.mark.parametrize('due,expected', [(None, 'unknown'), ('bad', 'unknown'),
    ('2026-12-28 17:00:00', 'unknown'), ('2026-12-28T17:00:00', 'unknown'),
    ('2026-11-25', 'unknown'), ('2026-11-26', 'unknown'), ('2026-11-27', 'open'),
    ('2026-11-23', 'closed'), ('2026-12-28T17:00:00Z', 'open')])
def test_dates(due, expected):
    row = normalized(responseDeadLine=due)
    assert status(row, NOW)[0] == expected
    if due and '17:00:00' in due and not due.endswith('Z'):
        assert row['due_at'] is None and 'timezone absent' in row['warnings']


@pytest.mark.parametrize('updates', [{'active': 'No'}, {'status': 'cancelled'}, {'status': 'archived'}, {'type': 'Cancelled'}])
def test_inactive_never_bid(updates):
    a = assess(normalized(**updates), load_profile(), NOW)
    assert a['status'] == 'closed' and a['actionability'] != 'bid'
    assert a['eligibility'] == DISQUALIFIED and not a['expired']


def test_missing_key_visible_without_database_in_dryrun(monkeypatch):
    monkeypatch.delenv('SAM_API_KEY', raising=False)
    result = ingest(None, SAMConnector(SAMSettings()), dry_run=True)
    assert result['status'] == 'failed' and 'SAM_API_KEY' in result['errors'][0]


def test_requests_page_index_and_fixed_page_size(monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    calls, waits = [], []
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query)
        calls.append(q)
        page, size = int(q['offset'][0]), int(q['limit'][0])
        return envelope(ROWS[page*size:(page+1)*size], 5, page)
    connector = SAMConnector(SAMSettings(days=14, limit=4, page_size=2, ptypes=['o', 'k'],
                                        naics=['541511'], psc=['DA01'], state='NY', zip='10001'),
                             fetch=fetch, sleep=waits.append, now=NOW)
    result = ingest(None, connector, dry_run=True)
    assert result['fetched'] == 4 and result['status'] == 'success'
    assert [c['offset'] for c in calls] == [['0'], ['1']]
    assert [c['limit'] for c in calls] == [['2'], ['2']]
    assert calls[0]['postedFrom'] == ['11/11/2026'] and calls[0]['postedTo'] == ['11/25/2026']
    assert calls[0]['ptype'] == ['o', 'k'] and calls[0]['ncode'] == ['541511']
    assert calls[0]['ccode'] == ['DA01'] and calls[0]['state'] == ['NY'] and calls[0]['zip'] == ['10001']
    assert waits == [0.25] and connector.metadata['limit_reached']
    assert 'test-secret' not in json.dumps(connector.metadata)


def test_union_deduplicates_across_queries(monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    calls = []
    def fetch(url, settings):
        calls.append(parse_qs(urlsplit(url).query))
        return envelope([ROWS[0]])
    connector = SAMConnector(SAMSettings(naics=['541511', '541512']), fetch=fetch, sleep=lambda _: None)
    assert ingest(None, connector, dry_run=True)['fetched'] == 1
    assert len(calls) == 2 and connector.metadata['complete_window']
    assert connector.metadata['records_received'] == 2 and connector.metadata['duplicates_skipped'] == 1


@pytest.mark.parametrize('payload', [[], {}, {'totalRecords': 1, 'opportunitiesData': []},
    {'totalRecords': '1', 'opportunitiesData': [ROWS[0]]}, envelope([ROWS[0]], offset=10)])
def test_bad_envelope(payload, monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    assert ingest(None, SAMConnector(SAMSettings(), fetch=lambda *_: payload), dry_run=True)['status'] == 'failed'


def test_partial_failure_and_request_budget(monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    calls = []
    def fetch(url, settings):
        calls.append(url)
        if len(calls) > 1:
            raise ConnectorError('SAM mock outage')
        return envelope([ROWS[0]], total=2)
    with Database(':memory:') as db:
        connector = SAMConnector(SAMSettings(page_size=1), fetch=fetch, sleep=lambda _: None)
        result = ingest(db, connector)
        assert result['status'] == 'partial' and result['inserted'] == 1
        assert connector.metadata['next_page'] == 1
        assert db.stats()['recent_runs'][0]['status'] == 'partial'
        result = ingest(db, SAMConnector(SAMSettings(page_size=1, max_requests=1), fetch=lambda *_: envelope([ROWS[0]], 2), sleep=lambda _: None))
        assert result['status'] == 'partial' and 'budget' in result['errors'][0]
        assert db.stats()['opportunities'] == 1


def test_malformed_record_isolated(monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    result = ingest(None, SAMConnector(SAMSettings(), fetch=lambda *_: envelope([None, {}, ROWS[0]])), dry_run=True)
    assert result['status'] == 'partial' and result['rejected'] == 2 and result['fetched'] == 3


@pytest.mark.parametrize('code', [500, 502, 503, 504])
def test_retry(code, caplog):
    calls, waits = [], []
    def opener(req, timeout):
        calls.append(req)
        assert timeout == 30
        if len(calls) == 1:
            raise HTTPError(req.full_url, code, 'url secret', {'Retry-After': '3'}, None)
        return BytesIO(b'{"totalRecords":0,"opportunitiesData":[]}')
    assert fetch_json('https://api.sam.gov/?api_key=secret', SAMSettings(), opener=opener, sleep=waits.append)['totalRecords'] == 0
    assert waits == [3] and 'secret' not in caplog.text


@pytest.mark.parametrize('code', [400, 401, 403, 404, 429, 302])
def test_http_error_redaction_and_no_retry(code):
    def opener(req, timeout):
        raise HTTPError(req.full_url, code, 'secret is echoed', {}, None)
    with pytest.raises(ConnectorError) as exc:
        fetch_json('https://api.sam.gov/?api_key=secret', SAMSettings(), opener=opener, sleep=lambda _: pytest.fail('retry'))
    assert 'secret' not in str(exc.value) and exc.value.__suppress_context__
    assert NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.org') is None


@pytest.mark.parametrize('retry', ['600', 'nan', 'invalid'])
def test_bad_retry_header(retry):
    def opener(req, timeout):
        raise HTTPError(req.full_url, 503, 'secret', {'Retry-After': retry}, None)
    with pytest.raises(ConnectorError, match='Retry-After'):
        fetch_json('https://api.sam.gov/', SAMSettings(), opener=opener, sleep=lambda _: pytest.fail('sleep'))


def test_transport_and_json_errors():
    waits = []
    def opener(*a, **kw):
        raise URLError('secret in URL')
    with pytest.raises(ConnectorError, match='transport failure'):
        fetch_json('https://api.sam.gov/', SAMSettings(), opener=opener, sleep=waits.append)
    assert waits == [1, 2]
    with pytest.raises(ConnectorError, match='invalid JSON'):
        fetch_json('https://api.sam.gov/', SAMSettings(), opener=lambda *a, **kw: BytesIO(b'not JSON'))


def test_redaction_persisted_evidence(monkeypatch, caplog):
    secret = 'synthetic/secret+key'
    monkeypatch.setenv('SAM_API_KEY', secret)
    row = {**ROWS[0], 'api_key': secret, 'title': 'Python SQL ' + secret,
           'resourceLinks': ['https://example.org/?api_key=' + quote(secret, safe='')],
           'nested': {'API_KEY': 'another-secret', 'echo': quote(secret, safe='')}}
    with Database(':memory:') as db:
        ingest(db, SAMConnector(SAMSettings(), fetch=lambda *_: envelope([row])))
        stored = db.get(1)
        db.save_assessment(1, assess(stored, load_profile(), NOW))
        output = json.dumps(stored) + json.dumps(db.stats()) + render_report(db, load_profile(), now=NOW) + caplog.text
        assert secret not in output and quote(secret, safe='') not in output and 'another-secret' not in output
        assert 'api_key' not in json.loads(stored['source_payload'])
        assert 'REDACTED' in stored['source_payload']


@pytest.mark.parametrize('code,qualification', [('SBA', 'small_business'), ('8A', '8a'), ('HZC', 'hubzone'),
    ('WOSB', 'wosb'), ('EDWOSB', 'edwosb'), ('SDVOSBC', 'sdvosb'), ('LAS', 'set_aside_manual_check')])
def test_set_asides_unknown_then_confirmed(code, qualification):
    row = normalized(typeOfSetAside=code)
    profile = load_profile()
    a = assess(row, profile, NOW)
    evidence = next(e for e in a['eligibility_evidence'] if e.get('qualification') == qualification)
    assert evidence['finding'] == 'unknown' and a['eligibility'] == MANUAL
    assert not a['disqualifiers']
    data = deepcopy(profile.data)
    data['qualifications'][qualification] = 'not_met'
    # Metadata does not resolve proposal timing and waivers; still review.
    assert assess(row, Profile(data, 'test'), NOW)['eligibility'] == MANUAL
    data['notice_reviews'] = {'sam:synthetic-sam-1': {'complete': False, 'content_fingerprint': content_fingerprint(row),
        'evidence': 'Human reviewed synthetic terms', 'requirements': [{'qualification': qualification,
        'evidence': 'Synthetic nonwaivable proposal restriction', 'nonwaivable': True, 'timing': 'proposal'}]}}
    assert assess(row, Profile(data, 'test'), NOW)['eligibility'] == DISQUALIFIED


def test_multisource_idempotency_staleness_reviews_and_report(tmp_path):
    profile = load_profile()
    with Database(str(tmp_path / 'db')) as db:
        sam = SAMFixtureConnector(FIXTURE, SAMSettings())
        assert ingest(db, sam)['inserted'] == 5
        assert ingest(db, sam)['unchanged'] == 5
        # Deliberately reuse a SAM noticeId in NYC namespace; no collision or title merge.
        nyc = NYCConnector(load_settings())
        nyc_record = {'request_id': '990001', 'section_name': 'Procurement', 'short_title': ROWS[0]['title'],
                      'type_of_notice_description': 'Solicitation', 'selection_method_description': 'Request for Proposals',
                      'due_date': '2099-12-28T17:00:00'}
        # Source identifier isolation directly exercises the common persistence boundary.
        db.upsert(replace(nyc.normalize(nyc_record, NOW.isoformat()), source_record_id=ROWS[0]['noticeId'], identity_key='id:' + ROWS[0]['noticeId']))
        assert db.stats()['opportunities'] == 6
        for row in db.all():
            db.save_assessment(row['id'], assess(row, profile, NOW))
        db.connection.execute("UPDATE reviews SET notes='preserve',state='reviewing' WHERE opportunity_id=1")
        old = db.assessment(1)
        db.upsert(sam.normalize({**ROWS[0], 'classificationCode': 'R617'}, NOW.isoformat()))
        assert stale(old, db.get(1), profile, NOW)
        assert db.get(1)['notes'] == 'preserve' and db.stats()['observations'] == 7
        db.save_assessment(1, assess(db.get(1), profile, NOW))
        combined = render_report(db, profile, now=NOW)
        federal = render_report(db, profile, now=NOW, source='sam')
        assert 'sam: 5 stored' in combined and 'nyc: 1 stored' in combined
        assert 'latest successful ingestion' in combined and 'Federal metadata' in federal
        assert 'DA01' not in federal and 'R617' in federal
        assert 'nyc' not in federal and 'Total stored: 5' in federal
        assert '## Award intelligence' in federal and '## Market and subcontracting' in federal
        active = federal.split('## Potentially actionable solicitation leads')[1].split('## Needs review')[0]
        assert 'Synthetic API integration award' not in active
        assert 'Synthetic software development presolicitation' not in active
        assert write_report(db, profile, str(tmp_path), source='sam').name.endswith('-sam.md')


def test_cli_offline_federal_workflow(tmp_path, capsys, monkeypatch):
    prefix = ['--db', str(tmp_path / 'db')]
    assert main(prefix + ['ingest', '--sam-fixture', str(FIXTURE)]) == 0
    assert json.loads(capsys.readouterr().out)['inserted'] == 5
    assert main(prefix + ['assess', '--source', 'sam']) == 0
    capsys.readouterr()
    assert main(prefix + ['list', '--source', 'sam', '--min-score', '60', '--sort', 'score']) == 0
    assert all(r['source'] == 'sam' for r in json.loads(capsys.readouterr().out))
    assert main(prefix + ['report', '--source', 'sam', '--output-dir', str(tmp_path)]) == 0
    assert Path(json.loads(capsys.readouterr().out)['report']).exists()
    captured = []
    class Capture(SAMConnector):
        def records(self):
            captured.append(self.settings)
            yield ROWS[0]
    monkeypatch.setattr('procurement_guru.cli.SAMConnector', Capture)
    assert main(prefix + ['ingest', '--source', 'sam', '--targeted', '--dry-run']) == 0
    assert '541511' in captured[-1].naics and captured[-1].ptypes
    assert main(prefix + ['ingest', '--source', 'sam', '--broad', '--dry-run']) == 0
    assert not captured[-1].naics and not captured[-1].ptypes
    assert main(prefix + ['ingest', '--source', 'nyc', '--naics', '541511']) == 1
    assert main(prefix + ['ingest', '--source', 'sam', '--targeted', '--broad']) == 1


def test_codes_alone_do_not_establish_relevance_or_remote():
    row = normalized(title='Unclear requirement', naicsCode='541511', classificationCode='DA01',
                     placeOfPerformance=None, responseDeadLine=None)
    a = assess(row, load_profile(), NOW)
    assert a['technical_score'] == 0 and a['relevance'] == 'INSUFFICIENT INFORMATION'
    assert a['status'] == 'unknown' and a['eligibility'] == MANUAL
    assert 'remote eligibility unknown' in ';'.join(a['missing_information'])


def test_latest_success_and_failures_visible_across_sources(monkeypatch):
    with Database(':memory:') as db:
        ingest(db, SAMFixtureConnector(FIXTURE, SAMSettings()))
        monkeypatch.delenv('SAM_API_KEY', raising=False)
        assert ingest(db, SAMConnector(SAMSettings()))['status'] == 'failed'
        profile = load_profile()
        for row in db.all():
            db.save_assessment(row['id'], assess(row, profile, NOW))
        report = render_report(db, profile, now=NOW)
        assert 'SAM\\_API\\_KEY' in report and 'failed' in report
        assert db.stats()['sources'][0]['latest_success'] is not None
        assert db.stats()['opportunities'] == 5


def test_partial_final_page_uses_constant_limit(monkeypatch):
    monkeypatch.setenv('SAM_API_KEY', 'test-secret')
    calls = []
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query)
        page, size = int(q['offset'][0]), int(q['limit'][0])
        calls.append((page, size))
        return envelope(ROWS[page*size:(page+1)*size], 5, page)
    connector = SAMConnector(SAMSettings(limit=5, page_size=2), fetch=fetch, sleep=lambda _: None)
    assert ingest(None, connector, dry_run=True)['fetched'] == 5
    assert calls == [(0, 2), (1, 2), (2, 2)]
    assert connector.metadata['next_page'] == 3 and connector.metadata['complete_window']


def test_cancelled_title_downgrades_solicitation():
    row = normalized(title='CANCELLED Python SQL solicitation')
    a = assess(row, load_profile(), NOW)
    assert a['classification'] == 'cancelled' and a['status'] == 'closed' and a['actionability'] != 'bid'


def test_failed_source_with_no_records_has_visible_stats(monkeypatch):
    monkeypatch.delenv('SAM_API_KEY', raising=False)
    with Database(':memory:') as db:
        ingest(db, SAMConnector(SAMSettings()))
        summary = db.stats()['sources'][0]
        assert summary['source'] == 'sam' and summary['count'] == 0 and summary['latest_success'] is None
        report = render_report(db, load_profile(), now=NOW, source='sam')
        assert 'sam: 0 stored' in report and 'SAM coverage' in report and 'failed' in report
