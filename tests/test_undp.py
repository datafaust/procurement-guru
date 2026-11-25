from dataclasses import asdict
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from procurement_guru.assessment import assess, MANUAL
from procurement_guru.config import Settings, UNDPSettings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import LIVE_SOURCES, SOURCE_INFO, create_connector
from procurement_guru.connectors.undp import ENDPOINT, UNDPConnector, classify, parse_detail, parse_listing, source_date
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

FIXTURE = (Path(__file__).parent / 'fixtures/undp_sample.html').read_bytes()
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def connector(payload=FIXTURE, **options):
    return UNDPConnector(UNDPSettings(**options), reader=lambda settings, url: (payload, {'bytes': len(payload)}), now=NOW)


def test_metadata_reports_validated_live_access():
    metadata = connector().metadata
    assert metadata['live_validation'] == 'successful 2026-11-25'


def test_registry_and_default_settings():
    assert 'undp' in LIVE_SOURCES
    assert SOURCE_INFO['undp']['endpoint'] == ENDPOINT
    assert load_settings(None, source='undp').enabled is False
    assert isinstance(create_connector('undp', Settings(days=7, limit=50)), UNDPConnector)


def test_parse_listing_rows_and_safety():
    rows = parse_listing(FIXTURE)
    assert rows[0]['id'] == '52066' and rows[0]['id_kind'] == 'nego_id'
    assert rows[0]['title'] == 'RFP - Data & Results Systems Specialist'
    assert rows[0]['reference'] == 'UNDP/123/2026 Second line'
    assert rows[0]['office_country'] == 'Country Office/Kenya'
    assert rows[0]['procurement_method'] == 'International'
    assert rows[0]['deadline'] == '15-Dec-26 09:00 AM (New York time)'
    assert rows[0]['published'] == '25-Nov-26'
    assert rows[0]['detail_url'].startswith('https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=52066')
    assert rows[1]['id'] == 'notice:98765' and rows[1]['id_kind'] == 'notice_id'
    with pytest.raises(ConnectorError):
        parse_listing(b'<div>no listing</div>')


@pytest.mark.parametrize('payload', [
    b'<a class="vacanciesTable__row" href="/other.cfm?x=1"></a>',
    b'<a class="vacanciesTable__row" href="http://procurement-notices.undp.org/view_negotiation.cfm?nego_id=1"></a>',
    b'<a class="vacanciesTable__row" href="/view_negotiation.cfm?nego_id=1&x=2"></a>',
    b'<a class="vacanciesTable__row" href="/view_notice.cfm?notice_id=1"><div class="vacanciesTable__cell">a</div></a>',
])
def test_parser_rejects_unexpected_links_and_layouts(payload):
    with pytest.raises(ConnectorError):
        parse_listing(payload)


def test_source_dates_and_classify():
    assert source_date('24-Nov-26') == ('2026-11-24', 'date', None, 'unknown')
    assert source_date('15-Dec-26 09:00 AM (New York time)')[1] == 'datetime'
    assert source_date('25-Nov-26 09:00 AM')[2] and source_date('not a date')[2]
    assert source_date('')[1] == 'unknown'
    assert classify({'procurement_method': 'RFP'}) == 'RFP'
    assert classify({'procurement_method': 'EOI - something'}) == 'solicitation'
    assert classify({'procurement_method': ''}) == 'unknown'


def test_normalize_record_flags_and_payload():
    row = asdict(connector().normalize(parse_listing(FIXTURE)[0], NOW.isoformat()))
    assert row['source_record_id'] == '52066'
    assert row['agency'] == 'Country Office' and row['location'] == 'Kenya'
    assert row['solicitation_id'] == 'UNDP/123/2026 Second line'
    assert row['opportunity_type'] == 'unknown'
    assert row['published_at'] == '2026-11-25'
    assert row['due_at'] == '2026-12-15T09:00:00-05:00' and row['due_precision'] == 'datetime'
    assert row['source_timezone'] == 'America/New_York'
    assert row['description'] == ''
    warnings = json.loads(row['warnings'])
    assert any('Description not stated' in w for w in warnings)
    assert any('eligibility unverified' in w for w in warnings)
    assert json.loads(row['source_payload'])['id'] == '52066'


def test_window_limit_and_metadata():
    c = connector(days=1, limit=1)
    records = list(c.records())
    assert [r['id'] for r in records] == ['notice:98765']
    assert c.metadata['limit_reached'] and c.metadata['matching_records'] == 2
    c = connector(limit=5)
    assert len(list(c.records())) == 2
    assert not c.metadata['limit_reached'] and c.metadata['snapshot_records'] == 2
    # The blanked publication survives for review; the other dated row stays in-window.
    html = FIXTURE.replace(b'25-Nov-26', b'')
    c = connector(html, days=1, limit=5)
    assert len(list(c.records())) == 2


def test_ingest_assess_review_and_report():
    with Database(':memory:') as db:
        first = ingest(db, connector())
        assert first['inserted'] == 2 and first['status'] == 'success'
        db.save_review(1, 'shortlisted', 'human note', 'inspect eligibility')
        assert ingest(db, connector())['unchanged'] == 2
        assert db.get(1)['notes'] == 'human note'
        profile = load_profile()
        for row in db.all():
            db.save_assessment(row['id'], assess(row, profile, NOW))
        report = render_report(db, profile, now=NOW, source='undp', limit=10)
        assert 'view_notice.cfm?notice_id=98765' in report and 'notice:98765' in report
        assert 'scope' in report.lower()
        assert 'UNDP coverage' in report


def test_assessment_eligibility_stays_manual():
    row = {**asdict(connector().normalize(parse_listing(FIXTURE)[1], NOW.isoformat())), 'id': 1}
    result = assess(row, load_profile(), NOW)
    assert result['eligibility'] == MANUAL
    assert status(row, NOW)[0] in {'open', 'unknown'}


def test_invalid_identifier_is_rejected():
    with pytest.raises(ValueError):
        connector().normalize({**parse_listing(FIXTURE)[0], 'id': 'x'}, NOW.isoformat())


def test_partial_failure_preserves_records():
    good, bad = list(connector().records())
    bad['title'] = ''
    with Database(':memory:') as db:
        result = ingest(db, connector(payload=json.dumps(bad).encode()))
        assert result['status'] == 'failed' and result['fetched'] == 0
        # Fixture pipeline rejects the malformed row but keeps the good one.
        result = ingest(db, UNDPConnector(UNDPSettings(), reader=lambda *_: (b'<html></html>', {}), now=NOW))

DETAIL_HTML = (Path(__file__).parent / 'fixtures/undp_detail.html').read_bytes()
SPARSE_HTML = (Path(__file__).parent / 'fixtures/undp_detail_sparse.html').read_bytes()
PROMISING = FIXTURE.replace(b'RFP - Data &amp; Results Systems Specialist', b'RFP - Python developer').replace(b'IC - Analytics Workflow Consultant', b'IC - Python developer').replace(b'26-Nov-26', b'28-Nov-26')


def detail_connector(*, payload=PROMISING, fail=None, **options):
    calls = []
    def reader(url, settings):
        calls.append(url)
        if fail and fail in url:
            raise ConnectorError('simulated failure')
        return DETAIL_HTML, {'bytes': len(DETAIL_HTML), 'sha256': 'synthetic'}
    c = connector(payload=payload, **options)
    c.detail_reader = reader
    c.calls = calls
    return c


def test_parse_detail_scope_only():
    text = parse_detail(DETAIL_HTML)
    assert 'Python data pipeline' in text and 'onsite coordination' in text
    for excluded in ('Menu', 'Global', 'registration', 'Unrelated', 'arbitrary', 'RAG', 'new to the portal', 'draft response', 'forgotten password'):
        assert excluded not in text
    assert parse_detail(DETAIL_HTML.replace(b'Introduction', b'Description')) == text
    with pytest.raises(ConnectorError):
        parse_detail(SPARSE_HTML)


def test_detail_disabled_and_dry_run():
    c = detail_connector()
    with Database(':memory:') as db:
        assert ingest(db, c)['inserted'] == 2
        assert c.calls == [] and all(not r['description'] for r in db.all())
        c = detail_connector(detail_limit=1, detail_request_interval=0)
        assert ingest(db, c, dry_run=True)['fetched'] == 2
        assert len(c.calls) == 1 and all(not r['description'] for r in db.all())
        assert db.stats()['recent_runs'][0]['fetched'] == 2


def test_enrichment_cache_listing_preservation_and_reassessment():
    from procurement_guru.operations import assess_pending
    c = detail_connector(detail_limit=2, detail_request_interval=0)
    with Database(':memory:') as db:
        ingest(db, connector(payload=PROMISING))
        assess_pending(db, load_profile())
        before = {r['id']: db.assessment(r['id'])['technical_score'] for r in db.all()}
        db.save_review(1, 'pursue', 'keep me', 'inspect scope')
        result = ingest(db, c)
        assert result['updated'] == 2 and result['assessment']['reassessed'] == 2
        assert len(c.calls) == 2
        for row in db.all():
            assert db.assessment(row['id'])['technical_score'] > before[row['id']]
            payload = json.loads(row['source_payload'])
            assert payload['detail_metadata']['url'] == row['notice_url']
            assert payload['detail_metadata']['retrieved_at'] == NOW.isoformat()
            assert payload['reference'] == row['solicitation_id']
        repeat = detail_connector(detail_limit=2, detail_request_interval=0)
        assert ingest(db, repeat)['unchanged'] == 2
        assert repeat.calls == [] and repeat.metadata['detail_cached'] == 2
        enriched = db.get(1)
        listing = connector(payload=PROMISING.replace(b'UNDP/124/2026', b'AMENDED-124'))
        ingest(db, listing)
        assert db.get(1)['description'] == enriched['description']
        assert db.get(1)['notes'] == 'keep me' and db.get(1)['next_action'] == 'inspect scope'
        assert db.get(1)['review_state'] == 'pursue'
        assert db.get(1)['solicitation_id'] == 'AMENDED-124'
        assert json.loads(db.get(1)['source_payload'])['detail_metadata'] == json.loads(enriched['source_payload'])['detail_metadata']
        changed = detail_connector(payload=PROMISING.replace(b'UNDP/124/2026', b'AMENDED-124'),
                                   detail_limit=2, detail_request_interval=0)
        ingest(db, changed)
        assert len(changed.calls) == 1 and 'notice_id' in changed.calls[0]
        assert db.get(1)['notes'] == 'keep me'



def test_detail_refresh_expiry_and_failure_keeps_old_scope():
    from datetime import timedelta
    with Database(':memory:') as db:
        ingest(db, detail_connector(detail_limit=2, detail_request_interval=0))
        before = db.get(1)['description']
        c = detail_connector(detail_limit=2, detail_request_interval=0, fail='notice_id')
        c.now = NOW + timedelta(days=8)
        assert ingest(db, c)['status'] == 'success'
        # Date-only legacy notice expired; only the still-open negotiation refreshes.
        assert len(c.calls) == 1 and 'nego_id' in c.calls[0]
        assert db.get(1)['description'] == before
        c = detail_connector(detail_limit=2, detail_request_interval=0, fail='nego_id')
        c.now = NOW + timedelta(days=16)
        saved_metadata = json.loads(next(r for r in db.all() if r['source_record_id'] == '52066')['source_payload'])['detail_metadata']
        result = ingest(db, c)
        assert result['status'] == 'success' and c.metadata['detail_failed'] == 1
        assert all(r['description'] for r in db.all())
        assert json.loads(next(r for r in db.all() if r['source_record_id'] == '52066')['source_payload'])['detail_metadata'] == saved_metadata


def test_detail_cap_failures_delays_and_partial_success(monkeypatch):
    sleeps = []
    monkeypatch.setattr('procurement_guru.connectors.undp.time.sleep', sleeps.append)
    c = detail_connector(detail_limit=2, detail_request_interval=1.5, fail='nego_id')
    with Database(':memory:') as db:
        result = ingest(db, c)
        assert result['status'] == 'success' and result['inserted'] == 2
        assert len(c.calls) == 2 and sleeps == [1.5]
        assert c.metadata['detail_failed'] == 1 and c.metadata['detail_enriched'] == 1
        assert c.metadata['detail_errors'][0]['source_record_id'] == '52066'
        assert sum(bool(r['description']) for r in db.all()) == 1
    c = detail_connector(detail_limit=1, detail_request_interval=0, fail='nego_id')
    with Database(':memory:') as db:
        ingest(db, c)
        assert len(c.calls) == 1


@pytest.mark.parametrize('payload', [
    PROMISING.replace(b'15-Dec-26 09:00 AM (New York time)', b'').replace(b'28-Nov-26', b''),
    PROMISING.replace(b'15-Dec-26', b'01-Nov-26').replace(b'28-Nov-26', b'01-Nov-26'),
    FIXTURE.replace(b'IC - Analytics Workflow Consultant', b'Office chairs and tables'),
])
def test_unpromising_closed_unknown_not_requested(payload):
    c = detail_connector(payload=payload, detail_limit=5, detail_request_interval=0)
    with Database(':memory:') as db:
        assert ingest(db, c)['status'] == 'success'
        assert c.calls == []


@pytest.mark.parametrize('options', [dict(detail_limit=-1), dict(detail_limit=51),
    dict(detail_request_interval=float('nan')), dict(detail_request_interval=-1),
    dict(detail_refresh_days=0), dict(detail_refresh_days=True)])
def test_detail_settings_validation(options):
    with pytest.raises(ValueError):
        UNDPSettings(**options)


def test_detail_config_and_cli(tmp_path, caplog):
    from procurement_guru.cli import main
    path = tmp_path / 'settings.toml'
    path.write_text('[undp]\ndetail_limit=2\ndetail_request_interval=2.5\ndetail_refresh_days=3\n')
    settings = load_settings(str(path), source='undp')
    assert (settings.detail_limit, settings.detail_request_interval, settings.detail_refresh_days) == (2, 2.5, 3)
    assert main(['--db', ':memory:', 'ingest', '--source', 'nyc', '--detail-limit', '1']) == 1
    assert '--detail-limit requires --source undp' in caplog.text


@pytest.mark.parametrize('marker', [
    'Please indicate whether you intend to submit a bid',
    'Should you be interested, please submit a bid',
    'Interested suppliers must submit their offer directly in the system',
    'Proposal should be submitted directly in the portal',
])
def test_detail_portal_footer_in_same_paragraph(marker):
    scope = ('Develop Python data pipelines and SQL analytics. ' * 6).strip()
    html = ('<div class="postContent"><h2>Introduction</h2><p>' + scope +
            ' ' + marker + '. Use the forgotten password feature.</p></div>')
    assert parse_detail(html.encode()) == scope


def test_unchanged_detail_refresh_preserves_verified_requirements_and_provenance():
    from copy import deepcopy
    from datetime import timedelta
    from procurement_guru.assessment import content_fingerprint, DISQUALIFIED
    from procurement_guru.profile import Profile

    with Database(':memory:') as db:
        ingest(db, detail_connector(detail_limit=2, detail_request_interval=0))
        before = next(r for r in db.all() if r['source_record_id'] == '52066')
        db.save_review(before['id'], 'skip', 'verified restriction', 'retain evidence')
        profile = load_profile()
        data = deepcopy(profile.data)
        data['qualifications']['test_requirement'] = 'not_met'
        data['notice_reviews'] = {'undp:52066': {
            'content_fingerprint': content_fingerprint(before), 'complete': True,
            'evidence': 'Verified synthetic requirement', 'requirements': [{
                'qualification': 'test_requirement', 'timing': 'proposal',
                'nonwaivable': True, 'evidence': 'Required at proposal time'}]}}
        profile = Profile(data, profile.fingerprint)
        c = detail_connector(detail_limit=2, detail_request_interval=0)
        c.now = NOW + timedelta(days=8)
        ingest(db, c)
        after = db.get(before['id'])
        old_metadata = json.loads(before['source_payload'])['detail_metadata']
        new_metadata = json.loads(after['source_payload'])['detail_metadata']
        assert new_metadata['retrieved_at'] != old_metadata['retrieved_at']
        assert content_fingerprint(before) == content_fingerprint(after)
        assert assess(after, profile, c.now)['eligibility'] == DISQUALIFIED
        assert (after['review_state'], after['notes'], after['next_action']) == (
            'skip', 'verified restriction', 'retain evidence')
        assert db.stats()['observations'] > 2
        changed = {**after, 'description': after['description'] + ' Changed requirements.'}
        assert content_fingerprint(changed) != content_fingerprint(after)
        assert assess(changed, profile, c.now)['eligibility'] == MANUAL
        payload = json.loads(after['source_payload'])
        payload['reference'] = 'AMENDED'
        assert content_fingerprint({**after, 'source_payload': json.dumps(payload)}) != content_fingerprint(after)


def test_detail_http_attempt_budget_delays_and_failures_not_cached(monkeypatch):
    from urllib.error import HTTPError
    from procurement_guru.connectors.undp import fetch_html

    attempts, delays = [], []
    def fail(request, **kwargs):
        attempts.append(request.full_url)
        raise HTTPError(request.full_url, 503, 'synthetic failure', {}, None)
    monkeypatch.setattr('procurement_guru.connectors.undp.time.sleep', delays.append)
    with Database(':memory:') as db:
        for run in (1, 2):
            c = detail_connector(detail_limit=2, detail_request_interval=10, retries=2)
            c.detail_reader = lambda url, settings: fetch_html(url, settings, opener=fail, sleep=delays.append)
            result = ingest(db, c)
            assert result['status'] == 'success'
            assert len(attempts) == 2 * run and delays == [10] * run
            metadata = json.loads(db.stats()['recent_runs'][0]['metadata'])
            assert metadata['detail_requested'] == metadata['detail_failed'] == 2
            assert len(metadata['detail_errors']) == 2
            assert metadata['detail_cached'] == metadata['detail_enriched'] == 0
            assert all(not r['description'] for r in db.all())


def test_malformed_listing_row_is_rejected_without_aborting_enrichment():
    payload = PROMISING.replace(b'RFP - Python developer', b'')
    c = detail_connector(payload=payload, detail_limit=2, detail_request_interval=0)
    with Database(':memory:') as db:
        result = ingest(db, c)
        assert result['status'] == 'partial'
        assert (result['fetched'], result['inserted'], result['rejected']) == (2, 1, 1)
        assert len(result['errors']) == 1 and 'invalid source record' in result['errors'][0]
        assert len(c.calls) == 1 and db.all()[0]['description']


def test_parser_version_invalidates_detail_cache(monkeypatch):
    with Database(':memory:') as db:
        ingest(db, detail_connector(detail_limit=2, detail_request_interval=0))
        monkeypatch.setattr('procurement_guru.connectors.undp.DETAIL_PARSER_VERSION', 3)
        c = detail_connector(detail_limit=2, detail_request_interval=0)
        ingest(db, c)
        assert len(c.calls) == 2 and c.metadata['detail_cached'] == 0
        assert all(json.loads(r['source_payload'])['detail_metadata']['parser_version'] == 3 for r in db.all())
        cached = detail_connector(detail_limit=2, detail_request_interval=0)
        ingest(db, cached)
        assert not cached.calls and cached.metadata['detail_cached'] == 2


@pytest.mark.parametrize('override', [False, True])
def test_cli_profile_reaches_candidate_selection_and_reassessment(tmp_path, monkeypatch, override):
    from procurement_guru import cli
    configured = tmp_path / 'configured.toml'
    custom = tmp_path / 'override.toml'
    default = Path('src/procurement_guru/default_profile.toml').read_text()
    configured.write_text(default)
    custom.write_text(default.replace('"Python"', '"quasar"'))
    settings = UNDPSettings(profile=str(configured), detail_limit=1, detail_request_interval=0)
    monkeypatch.setattr(cli, 'load_settings', lambda *a, **kw: settings)
    calls = []
    payload = FIXTURE.replace(b'RFP - Data &amp; Results Systems Specialist', b'RFP quasar').replace(
        b'IC - Analytics Workflow Consultant', b'Office chairs')
    def factory(name, effective):
        assert effective.profile == str(custom if override else configured)
        def reader(*args):
            calls.append(args[0])
            return DETAIL_HTML, {}
        return UNDPConnector(effective, reader=lambda *_: (payload, {}), detail_reader=reader, now=NOW)
    monkeypatch.setattr(cli, 'create_connector', factory)
    database = tmp_path / 'cli.sqlite3'
    args = ['--db', str(database)]
    if override:
        args += ['--profile', str(custom)]
    assert cli.main(args + ['ingest', '--source', 'undp']) == 0
    assert len(calls) == int(override)
    if override:
        with Database(str(database)) as db:
            row = next(r for r in db.all() if r['description'])
            assert db.assessment(row['id'])['profile_fingerprint'] == load_profile(str(custom)).fingerprint


@pytest.mark.parametrize('destination', [
    'https://example.invalid/notice', 'http://127.0.0.1/private',
    ENDPOINT + 'attachment.pdf', ENDPOINT + 'view_negotiation.cfm?nego_id=999',
])
def test_detail_redirects_refused_before_any_followup_request(monkeypatch, destination):
    from io import BytesIO
    from email.message import Message
    from urllib.request import HTTPSHandler, build_opener
    from urllib.response import addinfourl
    from procurement_guru.connectors import undp

    calls = []
    class RedirectResponse(HTTPSHandler):
        def https_open(self, request):
            calls.append(request.full_url)
            headers = Message()
            headers['Location'] = destination
            response = addinfourl(BytesIO(b''), headers, request.full_url, 302)
            response.msg = 'Found'
            return response
    monkeypatch.setattr(undp, 'build_opener', lambda handler: build_opener(handler, RedirectResponse()))
    with pytest.raises(ConnectorError, match='redirect refused'):
        undp.fetch_html(ENDPOINT + 'view_negotiation.cfm?nego_id=52066', UNDPSettings())
    assert len(calls) == 1
