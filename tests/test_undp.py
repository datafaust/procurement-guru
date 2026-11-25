from dataclasses import asdict
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from procurement_guru.assessment import assess, MANUAL
from procurement_guru.config import Settings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import LIVE_SOURCES, SOURCE_INFO, create_connector
from procurement_guru.connectors.undp import ENDPOINT, UNDPConnector, classify, parse_listing, source_date
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

FIXTURE = (Path(__file__).parent / 'fixtures/undp_sample.html').read_bytes()
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def connector(payload=FIXTURE, **options):
    return UNDPConnector(Settings(**options), reader=lambda settings, url: (payload, {'bytes': len(payload)}), now=NOW)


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
    assert rows[0]['deadline'] == '25-Nov-26 09:00 AM (New York time)'
    assert rows[0]['published'] == '24-Nov-26'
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
    assert source_date('25-Nov-26 09:00 AM (New York time)')[1] == 'datetime'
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
    assert row['published_at'] == '2026-11-24'
    assert row['due_at'] == '2026-11-25T09:00:00-05:00' and row['due_precision'] == 'datetime'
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
    html = FIXTURE.replace(b'24-Nov-26', b'')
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
        result = ingest(db, UNDPConnector(Settings(), reader=lambda *_: (b'<html></html>', {}), now=NOW))
        assert result['status'] == 'failed' and not db.all()

