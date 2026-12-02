"""Offline traversal regressions: synthetic payloads and temporary databases only."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import xml.etree.ElementTree as ET

import pytest

from procurement_guru.cli import main, parser
from procurement_guru.config import Settings, SAMSettings, NYSCRSettings, PASSPortSettings, UNDPSettings, load_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import SOCRATA_DATASETS
from procurement_guru.connectors.socrata import SocrataConnector, fetch_json as socrata_fetch
from procurement_guru.connectors.nyc_city_record import NYCConnector
from procurement_guru.connectors.sam_gov import SAMConnector, fetch_json as sam_fetch
from procurement_guru.connectors.nyscr import NYSCRConnector
from procurement_guru.connectors.passport import PASSPortConnector
from procurement_guru.connectors.undp import UNDPConnector
from procurement_guru.db import Database
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

FIXTURES = Path(__file__).parent / 'fixtures'
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def soda(name, count=105, **options):
    field = SOCRATA_DATASETS[name].id_field
    fixture = json.loads((FIXTURES / f'{name}_sample.json').read_text())[0]
    rows = [{**fixture, field: str(90000000000+i)} for i in range(count)]
    calls, waits = [], []
    def fetch(url, settings):
        query = parse_qs(urlsplit(url).query)
        calls.append(query)
        offset, size = int(query['$offset'][0]), int(query['$limit'][0])
        return rows[offset:offset+size]
    settings = Settings(**options)
    connector = (NYCConnector(settings, fetch=fetch, now=NOW, sleep=waits.append) if name == 'nyc' else
                 SocrataConnector(settings, SOCRATA_DATASETS[name], fetch=fetch, now=NOW, sleep=waits.append))
    return connector, calls, waits


@pytest.mark.parametrize('name', ['nyc', 'delaware', 'montgomery'])
def test_socrata_exhaustive_beyond_default_cap_repeated_and_omitted(name, tmp_path):
    def make():
        return soda(name, exhaustive=True, page_size=50)
    with Database(str(tmp_path / 'test.sqlite3')) as db:
        c, calls, waits = make()
        result = ingest(db, c)
        assert result['inserted'] == 105
        assert result['coverage']['state'] == 'exhausted'
        assert [q['$offset'] for q in calls] == [['0'], ['50'], ['100']]
        assert waits == [.25, .25]
        db.save_review(1, 'pursue', 'keep this', 'read notice')
        assert ingest(db, make()[0])['unchanged'] == 105
        assert db.get(1)['notes'] == 'keep this'
        before = db.get(1)['source_payload']
        ingest(db, soda(name, count=0, exhaustive=True)[0])
        assert len(db.all()) == 105 and db.get(1)['source_payload'] == before
        metadata = json.loads(db.stats()['recent_runs'][0]['metadata'])
        assert metadata['coverage_result']['traversal_exhausted']
        assert 'exhausted' in render_report(db, load_profile(), now=NOW)


def test_bounded_compatibility_and_exhaustive_safety_ceiling():
    bounded, _, _ = soda('delaware')
    result = ingest(None, bounded, dry_run=True)
    assert result['fetched'] == 100 and result['status'] == 'success'
    assert result['coverage']['state'] == 'partial'
    capped, _, _ = soda('delaware', exhaustive=True, max_records=102)
    result = ingest(None, capped, dry_run=True)
    assert result['fetched'] == 102 and result['status'] == 'partial'
    assert result['coverage']['reason'] == 'safety_limit'


def test_socrata_exact_page_requires_empty_terminal_page_and_explicit_scope():
    c, calls, _ = soda('nyc', count=100, exhaustive=True, page_size=50,
                       start_date='2020-01-01', end_date='2020-12-31')
    assert ingest(None, c, dry_run=True)['coverage']['traversal_exhausted']
    assert calls[-1]['$offset'] == ['100']
    assert "start_date >= '2020-01-01T00:00:00'" in calls[0]['$where'][0]
    assert "start_date < '2021-01-01T00:00:00'" in calls[0]['$where'][0]


@pytest.mark.parametrize('failure', ['envelope', 'repeat', 'rejection'])
def test_socrata_malformed_and_repeated_pages_never_complete(failure):
    c, _, _ = soda('delaware', count=2, exhaustive=True, page_size=1)
    fetch = c.fetch
    first = fetch('https://example.invalid/?%24offset=0&%24limit=1', c.settings)
    def broken(url, settings):
        if parse_qs(urlsplit(url).query)['$offset'] == ['0']:
            return first
        return {} if failure == 'envelope' else first if failure == 'repeat' else [{}]
    c.fetch = broken
    result = ingest(None, c, dry_run=True)
    assert result['coverage']['state'] != 'exhausted' and result['status'] != 'success'


@pytest.mark.parametrize('payload', [{}, {'procnotices':[], 'total':2, 'os':0}])
def test_world_bank_malformed_response(payload):
    from procurement_guru.connectors.world_bank import WorldBankConnector
    c = WorldBankConnector(Settings(exhaustive=True), fetch=lambda *args: payload)
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'failed'


def test_world_bank_beyond_cap_and_scope():
    from procurement_guru.connectors.world_bank import WorldBankConnector
    fixture = json.loads((FIXTURES/'world_bank.json').read_text())[0]
    rows = [{**fixture, 'id':f'OP{99000000+i}'} for i in range(105)]
    calls = []
    def fetch(url, settings):
        q = parse_qs(urlsplit(url).query); calls.append(q)
        offset, size = int(q['os'][0]), int(q['rows'][0])
        return dict(procnotices=rows[offset:offset+size], total=105, os=offset)
    c = WorldBankConnector(Settings(exhaustive=True, start_date='2021-01-01', end_date='2026-11-25'),
                           fetch=fetch, sleep=lambda _:None)
    assert ingest(None, c, dry_run=True)['fetched'] == 105
    assert c.metadata['complete_window'] and len(calls) == 2
    assert calls[0]['submission_strdate'] == ['2021-01-01']


def test_checkbook_exhaustive_scans_transactions_and_preserves_version(tmp_path):
    from procurement_guru.config import CheckbookSettings
    from procurement_guru.connectors.checkbook import CheckbookConnector, parse_response
    fixture = parse_response((FIXTURES/'checkbook_sample.xml').read_bytes())[1][0]
    # One contract, 105 transactions; the highest version occurs on the final page.
    rows = [{**fixture, 'prime_contract_version':str(i)} for i in range(105)]
    calls = []
    def make(data):
        def fetch(body, settings):
            root = ET.fromstring(body); calls.append(root)
            offset, size = int(root.findtext('records_from'))-1, int(root.findtext('max_records'))
            return len(data), data[offset:offset+size]
        return CheckbookConnector(CheckbookSettings(exhaustive=True, page_size=50,
            start_date='2020-01-01', end_date='2026-11-25'), fetch=fetch, sleep=lambda _:None)
    with Database(str(tmp_path/'checkbook.sqlite3')) as db:
        result = ingest(db, make(rows))
        assert result['inserted'] == 1 and result['coverage']['state'] == 'exhausted'
        assert [c.findtext('records_from') for c in calls] == ['1', '51', '101']
        db.save_review(1, 'pursue', 'keep review', '')
        assert ingest(db, make(rows))['unchanged'] == 1
        ingest(db, make(rows[:10]))
        assert json.loads(db.get(1)['source_payload'])['prime_contract_version'] == '104'
        assert db.get(1)['notes'] == 'keep review'
    c = make(rows)
    c.fetch = lambda *args: (105, [])
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'failed'


def test_passport_snapshot_is_scoped_and_local_freshness_separate():
    c = PASSPortConnector(PASSPortSettings(exhaustive=True, limit=1,
        start_date='2026-11-01', end_date='2026-11-25'), path=FIXTURES/'passport_sample.js', now=NOW)
    result = ingest(None, c, dry_run=True)
    assert result['fetched'] == 7 and result['coverage']['scope'] == 'listing_snapshot'
    assert result['coverage']['state'] == 'exhausted'
    assert result['coverage']['upstream'] == 'not_refreshed'
    assert c.metadata['query_end_exclusive'] == '2026-11-26'
    c = PASSPortConnector(PASSPortSettings(exhaustive=True), reader=lambda *args:(b'bad', {}))
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'failed'


def test_undp_snapshot_exhaustion_is_not_historical_or_detail_coverage():
    payload = (FIXTURES/'undp_sample.html').read_bytes()
    c = UNDPConnector(UNDPSettings(exhaustive=True, limit=1, start_date='2026-11-01', end_date='2026-11-25'),
                      reader=lambda *args:(payload, {}), now=NOW)
    result = ingest(None, c, dry_run=True)
    assert result['fetched'] == 2 and result['coverage']['state'] == 'exhausted'
    assert not c.metadata['complete_window']  # Existing historical-coverage signal remains conservative.
    assert result['coverage']['details'] == dict(requested=0, failed=0, exhaustive=False)
    c = UNDPConnector(UNDPSettings(exhaustive=True), reader=lambda *args:(b'bad', {}))
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'failed'


def test_nyscr_complete_local_batch_and_old_email_cannot_replace_newer(tmp_path):
    original = (FIXTURES/'nyscr_sample.eml').read_text()
    old = tmp_path/'old.eml'; old.write_text(original)
    new = tmp_path/'new.eml'
    new.write_text(original.replace('25 Nov 2026', '26 Nov 2026').replace('Synthetic Python SQL', 'Updated Python SQL'))
    settings = NYSCRSettings(exhaustive=True, limit=1)
    with Database(str(tmp_path/'nyscr.sqlite3')) as db:
        result = ingest(db, NYSCRConnector(settings, path=new))
        assert result['fetched'] > 1 and result['coverage']['state'] == 'exhausted'
        assert result['coverage']['upstream'] == 'unavailable'
        assert result['coverage']['scope'] == 'local_email_batch'
        db.save_review(1, 'pursue', 'preserve me', '')
        ingest(db, NYSCRConnector(settings, path=old))
        assert db.get(1)['title'].startswith('Updated') and db.get(1)['notes'] == 'preserve me'
        assert ingest(db, NYSCRConnector(settings, path=old))['unchanged'] == result['fetched']
    c = NYSCRConnector(replace(settings, max_records=1), path=old)
    result = ingest(None, c, dry_run=True)
    assert result['fetched'] == 0 and result['coverage']['state'] == 'failed'


def sam(monkeypatch, rows=105, **options):
    monkeypatch.setenv('SAM_API_KEY', 'synthetic')
    fixture = json.loads((FIXTURES/'sam_sample.json').read_text())[0]
    data = [{**fixture, 'noticeId':f'notice-{i}'} for i in range(rows)]
    calls = []
    def fetch(url, settings):
        assert settings.retries == 0
        q = parse_qs(urlsplit(url).query); calls.append(q)
        page, size = int(q['offset'][0]), int(q['limit'][0])
        return dict(opportunitiesData=data[page*size:(page+1)*size], totalRecords=rows, offset=page)
    settings = SAMSettings(exhaustive=True, verified_request_budget=10, **options)
    return SAMConnector(settings, fetch=fetch, sleep=lambda _:None, now=NOW), calls


def test_sam_beyond_cap_and_quota_shared_by_filters_and_partitions(monkeypatch):
    c, calls = sam(monkeypatch, page_size=50)
    assert ingest(None, c, dry_run=True)['fetched'] == 105
    assert c.metadata['complete_window'] and len(calls) == 3
    c, calls = sam(monkeypatch, page_size=50, max_requests=2)
    result = ingest(None, c, dry_run=True)
    assert len(calls) == 2 and result['coverage']['state'] == 'quota_exhausted'
    assert result['status'] == 'partial' and result['fetched'] == 100
    c, calls = sam(monkeypatch, rows=0, max_requests=2, naics=['541511','541512'],
                   start_date='2020-01-01', end_date='2020-01-04', partition_days=2)
    result = ingest(None, c, dry_run=True)
    assert len(calls) == 2 and result['coverage']['state'] == 'quota_exhausted'
    assert c.metadata['partitions_completed'] == 1


def test_sam_partitions_are_inclusive_nonoverlapping_newest_first(monkeypatch):
    c, calls = sam(monkeypatch, rows=0, start_date='2020-01-01', end_date='2021-01-02', partition_days=365)
    result = ingest(None, c, dry_run=True)
    assert result['coverage']['state'] == 'exhausted'
    assert [(q['postedFrom'][0], q['postedTo'][0]) for q in calls] == [
        ('12/31/2020', '01/02/2021'), ('01/01/2020', '12/30/2020')]


def test_sam_verified_allowance_required_and_429_no_retries(monkeypatch):
    c, calls = sam(monkeypatch)
    c.settings = replace(c.settings, verified_request_budget=None)
    result = ingest(None, c, dry_run=True)
    assert not calls and result['coverage']['state'] == 'unavailable'
    c, calls = sam(monkeypatch)
    attempts = []
    def opener(*args, **kwargs):
        attempts.append(1)
        raise HTTPError('https://example.invalid', 429, 'quota', {}, None)
    c.fetch = lambda url, settings: sam_fetch(url, settings, opener=opener, sleep=lambda _:None)
    result = ingest(None, c, dry_run=True)
    assert len(attempts) == 1 and c.metadata['requests'] == 1
    assert result['coverage']['state'] == 'quota_exhausted'


def test_sam_transient_failure_cannot_spend_hidden_retry_budget(monkeypatch):
    c, _ = sam(monkeypatch)
    attempts = []
    def opener(*args, **kwargs):
        attempts.append(1)
        raise HTTPError('https://example.invalid', 503, 'unavailable', {}, None)
    c.fetch = lambda url, settings: sam_fetch(url, settings, opener=opener)
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'failed'
    assert len(attempts) == 1


def test_http_429_is_distinct_for_socrata():
    c, _, _ = soda('nyc', exhaustive=True, retries=0)
    def opener(*args, **kwargs):
        raise HTTPError('https://example.invalid', 429, 'quota', {}, None)
    c.fetch = lambda url, settings:socrata_fetch(url, settings, opener=opener)
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'quota_exhausted'


@pytest.mark.parametrize('options', [dict(max_records=0), dict(exhaustive=1), dict(start_date='20260101'),
    dict(start_date='2026-02-30'), dict(start_date='2026-02-01', end_date='2026-01-01'), dict(partition_days=2)])
def test_invalid_scope_settings(options):
    with pytest.raises(ValueError):
        Settings(**options)


def test_config_cli_override_and_offline_fixture(tmp_path, capsys):
    config = tmp_path/'settings.toml'
    config.write_text('[passport]\nexhaustive=true\nlimit=1\nstart_date="2026-11-01"\nend_date="2026-11-25"\n')
    assert load_settings(str(config), source='passport').exhaustive
    args = ['--config', str(config), '--db', str(tmp_path/'unused.sqlite3'), 'ingest', '--source', 'passport',
            '--bulk-file', str(FIXTURES/'passport_sample.js'), '--dry-run']
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['fetched'] == 7
    assert main([*args, '--bounded']) == 0
    assert json.loads(capsys.readouterr().out)['fetched'] == 1
    assert not (tmp_path/'unused.sqlite3').exists()
    assert parser().parse_args(['ingest', '--source', 'nyc']).exhaustive is None


def test_sam_verified_budget_is_stricter_than_search_cap(monkeypatch):
    c, calls = sam(monkeypatch, page_size=1)
    c.settings = replace(c.settings, verified_request_budget=1, max_requests=10)
    result = ingest(None, c, dry_run=True)
    assert len(calls) == 1 and result['fetched'] == 1
    assert result['coverage']['state'] == 'quota_exhausted'


def test_coverage_rejections_do_not_erase_verified_traversal_exhaustion():
    c, _, _ = soda('delaware', exhaustive=True)
    c.fetch = lambda *args:[{}]
    result = ingest(None, c, dry_run=True)
    assert result['coverage']['traversal_exhausted']
    assert result['coverage']['state'] == 'partial'
    assert result['coverage']['reason'] == 'records_rejected'


def test_scope_defaults_look_back_from_explicit_end():
    c, calls, _ = soda('nyc', exhaustive=True, count=0, end_date='2020-01-31', days=30)
    ingest(None, c, dry_run=True)
    assert c.metadata['query_start'] == '2020-01-01'
    assert c.metadata['query_end_exclusive'] == '2020-02-01'


def test_exhaustive_settings_do_not_expand_browser_operations(tmp_path, monkeypatch):
    from procurement_guru import operations
    captured = []
    def factory(settings):
        captured.append(settings)
        return soda('nyc', count=105, exhaustive=settings.exhaustive, limit=settings.limit,
                    days=settings.days)[0]
    monkeypatch.setattr(operations, 'NYCConnector', factory)
    db_path = str(tmp_path/'browser.sqlite3')
    ops = operations.Operations(Settings(db=db_path, exhaustive=True, start_date='2000-01-01'))
    ops.submit(dict(kind='ingest', source='nyc', nyc_limit='1'))
    ops.thread.join(timeout=10)
    assert not ops.thread.is_alive()
    assert captured and not captured[0].exhaustive and captured[0].start_date is None
    with Database(db_path) as db:
        assert len(db.all()) == 1


def test_long_rate_limit_delay_is_quota_exhaustion_without_sleep():
    c, _, _ = soda('nyc', exhaustive=True)
    def opener(*args, **kwargs):
        raise HTTPError('https://example.invalid', 429, 'quota', {'Retry-After':'120'}, None)
    def sleep(_):
        pytest.fail('Long Retry-After must stop instead of sleeping')
    c.fetch = lambda url, settings:socrata_fetch(url, settings, opener=opener, sleep=sleep)
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'quota_exhausted'


def test_sam_exhaustive_rerun_preserves_reviews_and_reports_budget(tmp_path, monkeypatch):
    with Database(str(tmp_path/'sam.sqlite3')) as db:
        c, _ = sam(monkeypatch)
        assert ingest(db, c)['inserted'] == 105
        db.save_review(1, 'pursue', 'manual decision', 'check agency')
        c, _ = sam(monkeypatch)
        assert ingest(db, c)['unchanged'] == 105
        assert db.get(1)['notes'] == 'manual decision'
        c, _ = sam(monkeypatch, max_requests=1, page_size=50)
        result = ingest(db, c)
        assert result['coverage']['state'] == 'quota_exhausted'
        assert 'quota\\_exhausted' in render_report(db, load_profile(), now=NOW)
        assert len(db.all()) == 105


def test_sam_exact_safety_boundary_can_prove_complete(monkeypatch):
    c, _ = sam(monkeypatch, rows=1, max_records=1)
    assert ingest(None, c, dry_run=True)['coverage']['state'] == 'exhausted'
    assert c.metadata['queries_completed'] == 1
    assert c.metadata['partitions_completed'] == 1
