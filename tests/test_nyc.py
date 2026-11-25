from dataclasses import asdict
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from procurement_guru.config import Settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.nyc_city_record import NYCConnector, classify, fetch_json
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.pipeline import ingest

ROWS = json.loads((Path(__file__).parent / 'fixtures/nyc_sample.json').read_text())
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def test_normalization():
    connector = NYCConnector(Settings(), now=NOW)
    row = connector.normalize(ROWS[0], NOW.isoformat())
    assert row.source == 'nyc'
    assert row.source_record_id == '990001'
    assert row.identity_key == 'id:990001'
    assert row.published_at == '2026-11-20'
    assert row.solicitation_id == 'SYN-01'
    assert row.description == 'Synthetic SQL reporting work.'
    assert row.notice_url == 'https://example.org/synthetic-notice'
    assert json.loads(row.source_payload) == ROWS[0]
    assert status(asdict(row), NOW) == ('open', 'bid')
    no_due = connector.normalize(ROWS[2], NOW.isoformat())
    assert status(asdict(no_due), NOW) == ('unknown', 'unknown')
    assert parse_qs(urlsplit(no_due.notice_url).query)['$where'] == ['request_id=990003']
    # A publication end_date must never become a response deadline.
    assert connector.normalize({**ROWS[2], 'end_date': '2099-01-01'}, NOW.isoformat()).due_at is None


def test_midnight_and_unknown_types():
    connector = NYCConnector(Settings())
    row = connector.normalize({**ROWS[0], 'due_date': '2026-11-25T00:00:00.000'}, NOW.isoformat())
    assert row.due_at == '2026-11-25'
    assert row.due_precision == 'date'
    assert status(asdict(row), NOW)[0] == 'unknown'
    assert classify('Award', 'Request for Proposals') == 'award'
    for notice in ('Intent to Award', 'Vendor List', 'Intent to Negotiate', None):
        assert classify(notice, 'Request for Proposals') == 'unknown'
    with pytest.raises(ValueError):
        connector.normalize({**ROWS[0], 'section_name': 'Personnel'}, NOW.isoformat())


def test_pagination_limit_and_run_metadata():
    calls, sleeps = [], []
    def fetch(url, settings):
        query = parse_qs(urlsplit(url).query)
        calls.append(query)
        offset = int(query['$offset'][0])
        size = int(query['$limit'][0])
        return ROWS[offset:offset + size]
    connector = NYCConnector(Settings(limit=3, page_size=2), fetch=fetch, sleep=sleeps.append, now=NOW)
    with Database(':memory:') as db:
        result = ingest(db, connector)
        assert result['inserted'] == 3
        assert [q['$offset'] for q in calls] == [['0'], ['2']]
        assert [q['$limit'] for q in calls] == [['2'], ['1']]
        assert "section_name='Procurement'" in calls[0]['$where'][0]
        assert connector.metadata['limit_reached'] is True
        assert connector.metadata['complete_window'] is False
        assert connector.metadata['next_offset'] == 3
        assert sleeps == [0.25]
        assert ingest(db, NYCConnector(Settings(limit=3), fetch=fetch))['unchanged'] == 3


def test_partial_failure_keeps_prior_page_and_review():
    def fetch(url, settings):
        if parse_qs(urlsplit(url).query)['$offset'] == ['0']:
            return [ROWS[0]]
        raise ConnectorError('mock second-page outage')
    with Database(':memory:') as db:
        result = ingest(db, NYCConnector(Settings(limit=3, page_size=1), fetch=fetch, sleep=lambda _: None))
        assert result['status'] == 'partial'
        assert result['inserted'] == 1
        run = db.stats()['recent_runs'][0]
        assert run['status'] == 'partial'
        assert json.loads(run['metadata'])['next_offset'] == 1
        assert 'outage' in run['errors']
        assert db.get(1)['review_state'] == 'new'


@pytest.mark.parametrize('payload', [{}, None, 'wrong', [None, None]])
def test_invalid_page(payload):
    with Database(':memory:') as db:
        result = ingest(db, NYCConnector(Settings(limit=1), fetch=lambda *_: payload))
        assert result['status'] == 'failed'
        assert db.stats()['opportunities'] == 0


def test_malformed_row_does_not_abort_page():
    connector = NYCConnector(Settings(), fetch=lambda *_: [{}, ROWS[0], None])
    with Database(':memory:') as db:
        result = ingest(db, connector)
        assert result['inserted'] == 1
        assert result['rejected'] == 2
        assert result['status'] == 'partial'
        assert connector.metadata['complete_window'] is True


def test_http_retry_and_optional_token(monkeypatch):
    calls, waits = [], []
    monkeypatch.setenv('SOCRATA_APP_TOKEN', 'synthetic-secret')
    def opener(request, timeout):
        calls.append(request)
        assert timeout == 30
        if len(calls) == 1:
            raise HTTPError(request.full_url, 429, 'rate limited', {'Retry-After': '3'}, None)
        return BytesIO(b'[]')
    assert fetch_json('https://example.org', Settings(), opener=opener, sleep=waits.append) == []
    assert waits == [3]
    assert calls[0].get_header('X-app-token') == 'synthetic-secret'
    assert 'synthetic-secret' not in calls[0].full_url


@pytest.mark.parametrize('code', [400, 401, 403, 404])
def test_http_nonretryable(code):
    def opener(request, timeout):
        raise HTTPError(request.full_url, code, 'error', {}, None)
    with pytest.raises(ConnectorError, match=str(code)):
        fetch_json('https://example.org', Settings(), opener=opener,
                   sleep=lambda _: pytest.fail('must not retry'))


def test_retry_exhaustion_and_bad_json():
    waits = []
    def opener(request, timeout):
        raise URLError('mock timeout')
    with pytest.raises(ConnectorError, match='transport failure'):
        fetch_json('https://example.org', Settings(), opener=opener, sleep=waits.append)
    assert waits == [1, 2]
    with pytest.raises(ConnectorError, match='invalid JSON'):
        fetch_json('https://example.org', Settings(), opener=lambda *a, **k: BytesIO(b'<html>'))
    def limited(request, timeout):
        raise HTTPError(request.full_url, 429, 'slow down', {'Retry-After': '600'}, None)
    with pytest.raises(ConnectorError, match='long retry delay'):
        fetch_json('https://example.org', Settings(), opener=limited,
                   sleep=lambda _: pytest.fail('must stop for long Retry-After'))
