"""Offline batch orchestration; every connector is mocked or reads local fixtures."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from procurement_guru import nightly
from procurement_guru.cli import main
from procurement_guru.config import Settings, NightlySettings, load_nightly_settings
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.registry import LIVE_SOURCES
from procurement_guru.connectors.sam_gov import SAMConnector
from procurement_guru.db import Database
from procurement_guru.normalize import normalize_record
from procurement_guru.operations import Busy, Operations, execution_lock
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

FIXTURES = Path(__file__).parent/'fixtures'


def today():
    return datetime.now(timezone.utc).date().isoformat()


class MockConnector:
    def __init__(self, name, settings, *, failure=None, calls=None):
        self.name, self.settings, self.failure, self.calls = name, settings, failure, calls
        self.metadata = dict(access_method='mock_http', complete_window=False)
        self.fetch = self._fetch

    def _fetch(self, url, settings):
        self.metadata['requests'] = self.metadata.get('requests', 0) + 1
        return {}

    def records(self):
        if self.calls is not None:
            self.calls.append(self.name)
        if self.name == 'sam':
            self.fetch('https://example.invalid', self.settings)
        if self.failure == 'before':
            raise ConnectorError('synthetic failed source')
        yield dict(source_record_id=f'test-{self.name}', title='Synthetic Python SQL analytics',
                   description='ETL data engineering and reporting dashboard',
                   due_at='2099-01-01', notice_url='https://example.invalid/notice', opportunity_type='RFP',
                   prime_contract_id=f'test-{self.name}', prime_contract_version='1',
                   prime_contract_purpose='Synthetic Python SQL analytics')
        if self.failure == 'after':
            raise ConnectorError('synthetic later page failure')
        self.metadata.update(complete_window=self.name != 'undp',
                             snapshot_selection_complete=True, local_batch_complete=True)

    def normalize(self, record, now):
        return normalize_record(record, self.name, now)

    def enrich(self, records, db=None):
        pass


@pytest.fixture
def setup(tmp_path):
    path = tmp_path/'batch.sqlite3'
    config = tmp_path/'settings.toml'
    config.write_text('[assessment]\nreport_dir="' + str(tmp_path/'reports') + '"\n')
    settings = Settings(db=str(path), report_dir=str(tmp_path/'reports'))
    return settings, config


def mock_sources(monkeypatch, failures=None, callback=None):
    failures = failures or {}
    calls = []
    def factory(name, settings):
        if callback:
            callback(name, settings)
        return MockConnector(name, settings, failure=failures.get(name), calls=calls)
    monkeypatch.setattr(nightly, 'create_connector', factory)
    return calls


def test_all_nine_sources_sequential_one_lock_report_and_local_caveats(setup, monkeypatch):
    settings, config = setup
    config.write_text(config.read_text()+'[nyscr]\ninbox_dir="unused-mock-folder"\n')
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    checked = []
    def check(name, source_settings):
        with pytest.raises(Busy):
            execution_lock(settings.db)
        checked.append(name)
        assert source_settings.exhaustive and source_settings.db == settings.db
        if name == 'sam':
            assert source_settings.retries == 0
    calls = mock_sources(monkeypatch, callback=check)
    write = nightly.write_report
    def report(*args, **kwargs):
        with pytest.raises(Busy):
            execution_lock(settings.db)
        return write(*args, **kwargs)
    monkeypatch.setattr(nightly, 'write_report', report)
    result = nightly.run_nightly(settings, str(config), sam_request_budget=4, sam_budget_date=today())
    assert calls == list(LIVE_SOURCES) == checked
    assert result['status'] == 'partial', result['errors']  # NYSCR local processing is not upstream refresh.
    assert result['counts']['inserted'] == 9
    assert result['assessment']['assessed'] == 9
    assert result['sam_budget']['charged'] == 1 and not result['sam_budget']['uncertain']
    assert result['sources']['nyscr']['coverage']['upstream'] == 'unavailable'
    assert result['sources']['undp']['coverage']['scope'] == 'listing_snapshot'
    assert not result['sources']['undp']['metadata']['complete_window']
    text = Path(result['report_path']).read_text()
    assert 'Nightly batch summary' in text and 'NYSCR' in text and 'stale' in text
    with Database(settings.db) as db:
        job = Operations.history(db)[0]
        assert job['kind'] == 'nightly' and job['status'] == 'partial' and job['ended_at']
        assert job['results']['counts']['inserted'] == 9
        assert len(db.stats()['recent_runs']) == 9
        assert 'Nightly batch summary' in render_report(db, load_profile())
    lock = execution_lock(settings.db)
    lock.close()


def test_source_failure_and_partial_pages_continue_assess_and_report(setup, monkeypatch):
    settings, config = setup
    calls = mock_sources(monkeypatch, failures={'nyc':'before', 'delaware':'after'})
    result = nightly.run_nightly(settings, str(config), sources=['nyc','delaware','world_bank'])
    assert calls == ['nyc','delaware','world_bank']
    assert result['sources']['nyc']['status'] == 'failed'
    assert result['sources']['delaware']['status'] == 'partial'
    assert result['status'] == 'partial' and result['counts']['inserted'] == 2
    assert result['assessment']['assessed'] == 2
    assert 'synthetic failed source' in Path(result['report_path']).read_text()


def test_all_sources_failed_still_writes_report_and_assesses_existing(setup, monkeypatch):
    settings, config = setup
    mock_sources(monkeypatch)
    nightly.run_nightly(settings, str(config), sources=['nyc'])
    mock_sources(monkeypatch, failures={'nyc':'before'})
    result = nightly.run_nightly(settings, str(config), sources=['nyc'])
    assert result['status'] == 'failed' and Path(result['report_path']).exists()
    assert result['assessment']['unchanged'] == 1
    assert result['counts']['inserted'] == 0


def test_rerun_idempotency_and_reviewer_preservation(setup, monkeypatch):
    settings, config = setup
    mock_sources(monkeypatch)
    first = nightly.run_nightly(settings, str(config), sources=['nyc'])
    assert first['status'] == 'success'
    with Database(settings.db) as db:
        db.save_review(1, 'pursue', 'manual decision', 'read agency notice')
    second = nightly.run_nightly(settings, str(config), sources=['nyc'])
    assert second['counts']['unchanged'] == 1 and second['counts']['inserted'] == 0
    assert second['assessment']['unchanged'] == 1
    with Database(settings.db) as db:
        assert len(db.all()) == 1 and db.get(1)['notes'] == 'manual decision'
        assert Operations.history(db)[0]['status'] == 'completed'


def test_bad_individual_config_does_not_block_other_sources(setup, monkeypatch):
    settings, config = setup
    config.write_text(config.read_text()+'[nyc]\npage_size=2000\n')
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(settings, str(config), sources=['nyc','delaware'])
    assert calls == ['delaware'] and result['status'] == 'partial'
    with Database(settings.db) as db:
        runs = db.stats()['recent_runs']
        assert len(runs) == 2 and any(r['source']=='nyc' and r['status']=='failed' for r in runs)


def test_unavailable_sources_are_explicit_without_factory_or_budget_use(setup, monkeypatch):
    settings, config = setup
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(settings, str(config), sources=['sam','nyscr'])
    assert calls == [] and 'sam_budget' not in result
    assert all(s['coverage']['state'] == 'unavailable' for s in result['sources'].values())
    assert result['status'] == 'failed' and Path(result['report_path']).is_file()


@pytest.mark.parametrize('date', [None, '2020-01-01', '2099-01-01'])
def test_sam_requires_current_dated_allocation_even_if_stage1_budget_exists(setup, monkeypatch, date):
    settings, config = setup
    config.write_text(config.read_text()+'[sam]\nverified_request_budget=100\n')
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(settings, str(config), sources=['sam'], sam_request_budget=5, sam_budget_date=date)
    assert calls == [] and result['sources']['sam']['coverage']['state'] == 'unavailable'


def test_sam_daily_allocation_shared_across_reruns_and_failures(setup, monkeypatch):
    settings, config = setup
    config.write_text(config.read_text()+'[sam]\nmax_requests=1\npage_size=1\n')
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    fixture = json.loads((FIXTURES/'sam_sample.json').read_text())[0]
    calls = []
    def fetch(url, s):
        calls.append(1)
        assert s.retries == 0 and s.verified_request_budget == 1
        return dict(opportunitiesData=[fixture], totalRecords=2, offset=0)
    monkeypatch.setattr(nightly, 'create_connector', lambda n,s:SAMConnector(s,fetch=fetch,sleep=lambda _:None))
    for prior in range(3):
        result = nightly.run_nightly(settings, str(config), sources=['sam'], sam_request_budget=3, sam_budget_date=today())
        assert result['sam_budget']['previously_charged'] == prior
        assert result['sam_budget']['charged'] == 1
        assert result['sources']['sam']['coverage']['state'] == 'quota_exhausted'
    result = nightly.run_nightly(settings, str(config), sources=['sam'], sam_request_budget=3, sam_budget_date=today())
    assert len(calls) == 3 and result['sam_budget']['reserved'] == 0
    assert result['sources']['sam']['coverage']['state'] == 'quota_exhausted'


def test_sam_failed_http_attempt_is_charged(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    def fetch(*args):
        raise ConnectorError('synthetic HTTP failure')
    monkeypatch.setattr(nightly, 'create_connector', lambda n,s:SAMConnector(s,fetch=fetch))
    result = nightly.run_nightly(settings, str(config), sources=['sam'], sam_request_budget=2, sam_budget_date=today())
    assert result['sam_budget']['charged'] == 1 and not result['sam_budget']['uncertain']
    assert result['sources']['sam']['coverage']['state'] == 'failed'


def test_interrupted_sam_reservation_survives_recovery(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    def fetch(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(nightly, 'create_connector', lambda n,s:SAMConnector(s,fetch=fetch))
    with pytest.raises(KeyboardInterrupt):
        nightly.run_nightly(settings, str(config), sources=['sam'], sam_request_budget=3, sam_budget_date=today())
    with Database(settings.db) as db:
        saved = Operations.history(db)[0]
        assert saved['status'] == 'running'
        assert saved['results']['sam_budget']['charged'] == 3
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(settings, str(config), sources=['sam','nyc'], sam_request_budget=3, sam_budget_date=today())
    assert calls == ['nyc'] and result['sam_budget']['available_before'] == 0
    with Database(settings.db) as db:
        previous = Operations.history(db)[1]
        assert previous['status'] == 'failed' and previous['results']['sam_budget']['uncertain']
        assert 'Interrupted' in previous['results']['error']


def test_busy_batch_does_not_modify_db_or_fetch(setup, monkeypatch):
    settings, config = setup
    calls = mock_sources(monkeypatch)
    lock = execution_lock(settings.db)
    try:
        with pytest.raises(Busy):
            nightly.run_nightly(settings, str(config), sources=['nyc'])
        assert not Path(settings.db).exists() and calls == []
    finally:
        lock.close()


def test_assessment_error_isolated_and_report_attempted(setup, monkeypatch):
    settings, config = setup
    mock_sources(monkeypatch)
    assess = nightly.assess_pending
    def fail(db, profile, *, source):
        if source == 'nyc':
            raise ValueError('untrusted document text')
        return assess(db,profile,source=source)
    monkeypatch.setattr(nightly, 'assess_pending', fail)
    result = nightly.run_nightly(settings, str(config), sources=['nyc','delaware'])
    assert result['status'] == 'partial' and Path(result['report_path']).exists()
    assert result['assessment']['sources']['delaware']['assessed'] == 1
    assert 'untrusted document text' not in json.dumps(result)


def test_report_failure_saved_and_lock_released(setup, monkeypatch):
    settings, config = setup
    mock_sources(monkeypatch)
    def fail(*args, **kwargs):
        raise OSError('synthetic output problem')
    monkeypatch.setattr(nightly, 'write_report', fail)
    result = nightly.run_nightly(settings, str(config), sources=['nyc'])
    assert result['status'] == 'failed' and result['report'] is None
    with Database(settings.db) as db:
        assert Operations.history(db)[0]['results']['errors'] == result['errors']
    lock = execution_lock(settings.db)
    lock.close()


@pytest.mark.parametrize('options', [dict(sources=[]), dict(sources=['nyc','nyc']), dict(sources=['unknown']),
    dict(sam_request_budget=0), dict(sam_request_budget=True), dict(sam_budget_date='20260101')])
def test_nightly_config_validation(options):
    with pytest.raises(ValueError):
        NightlySettings(**options)


def test_cli_config_subset_and_exit_codes_without_live_calls(setup, monkeypatch, capsys):
    settings, config = setup
    config.write_text(config.read_text()+'[nightly]\nsources=["nyc"]\n[nyc]\nenabled=false\n')
    calls = mock_sources(monkeypatch)
    prefix = ['--config',str(config),'--db',settings.db,'nightly']
    assert main(prefix) == 0
    assert json.loads(capsys.readouterr().out)['sources'].keys() == {'nyc'}
    assert calls == ['nyc']  # Browser enabled=false does not change nightly selection.
    assert main([*prefix,'--source','sam']) == 1
    assert json.loads(capsys.readouterr().out)['sources']['sam']['coverage']['state'] == 'unavailable'
    mock_sources(monkeypatch, failures={'nyc':'before'})
    assert main([*prefix,'--source','nyc','--source','delaware']) == 3
    assert json.loads(capsys.readouterr().out)['report']


def test_cli_source_configuration_error_is_not_global(setup, monkeypatch, capsys):
    settings, config = setup
    config.write_text(config.read_text()+'[nyc]\nlimit=0\n')
    mock_sources(monkeypatch)
    assert main(['--config',str(config),'--db',settings.db,'nightly','--source','nyc','--source','delaware']) == 3
    assert json.loads(capsys.readouterr().out)['sources']['delaware']['inserted'] == 1


def test_real_local_fixture_batch_no_network(setup):
    settings, config = setup
    config.write_text(config.read_text()+'[nightly]\nsources=["passport","nyscr"]\n'
        '[passport]\nbulk_file="'+str(FIXTURES/'passport_sample.js')+'"\nstart_date="2026-11-01"\nend_date="2026-11-25"\n'
        '[nyscr]\ninbox_dir="'+str(FIXTURES/'nyscr_sample.eml')+'"\n')
    result = nightly.run_nightly(settings,str(config))
    assert result['counts']['inserted'] == 10 and result['assessment']['assessed'] == 10
    assert result['status'] == 'partial' and len(result['warnings']) == 2
    assert 'upstream' in Path(result['report_path']).read_text()


def test_sam_in_memory_database_cannot_bypass_durable_accounting(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(replace(settings, db=':memory:'), str(config), sources=['sam'],
                                  sam_request_budget=2, sam_budget_date=today())
    assert calls == [] and result['sources']['sam']['coverage']['state'] == 'unavailable'


def test_failed_atomic_report_preserves_previous_artifact(setup, monkeypatch):
    from procurement_guru import report
    settings, config = setup
    mock_sources(monkeypatch)
    first = nightly.run_nightly(settings,str(config),sources=['nyc'])
    path = Path(first['report_path'])
    before = path.read_bytes()
    def fail(*args):
        raise OSError('synthetic failed atomic replacement')
    monkeypatch.setattr(report.os, 'replace', fail)
    second = nightly.run_nightly(settings,str(config),sources=['nyc'])
    assert second['status'] == 'failed' and second['report'] is None
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


def test_quota_reservation_is_durable_before_fetch_and_finalized_after(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    def fetch(*args):
        with Database(settings.db) as db:
            job = Operations.history(db)[0]
            assert job['status'] == 'running'
            assert job['results']['sam_budget']['charged'] == 4
            assert job['results']['sam_budget']['uncertain']
        return dict(opportunitiesData=[],totalRecords=0,offset=0)
    monkeypatch.setattr(nightly,'create_connector',lambda name,s:SAMConnector(s,fetch=fetch))
    result = nightly.run_nightly(settings,str(config),sources=['sam'],sam_request_budget=4,sam_budget_date=today())
    assert result['status'] == 'success' and result['sam_budget']['charged'] == 1


def test_source_scope_end_frozen_to_batch_start_and_existing_dates_preserved(setup, monkeypatch):
    settings, config = setup
    config.write_text(config.read_text()+'[nyc]\nend_date="2020-01-31"\n')
    captured = {}
    mock_sources(monkeypatch, callback=lambda name,s:captured.update({name:s}))
    nightly.run_nightly(settings,str(config),sources=['nyc','delaware','world_bank'])
    assert captured['nyc'].end_date == '2020-01-31'
    assert captured['world_bank'].end_date == today()
    assert captured['delaware'].end_date


def test_malformed_saved_quota_accounting_fails_closed(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    with Database(settings.db) as db, db.connection:
        db.connection.execute("INSERT INTO operations(kind,status,started_at,parameters,results) VALUES ('nightly','failed',?,?,?)",
            (datetime.now(timezone.utc).isoformat(),json.dumps(dict(sam_budget_date=today())),
             json.dumps(dict(sam_budget=dict(charged=-1)))))
    calls = mock_sources(monkeypatch)
    result = nightly.run_nightly(settings,str(config),sources=['sam','nyc'],sam_request_budget=4,sam_budget_date=today())
    assert calls == ['nyc'] and result['sources']['sam']['coverage']['state'] == 'failed'


def test_recovered_report_lists_sources_not_completed(setup, monkeypatch):
    settings, config = setup
    monkeypatch.setenv('SAM_API_KEY', 'MOCK-SECRET')
    def fetch(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(nightly,'create_connector',lambda n,s:SAMConnector(s,fetch=fetch))
    with pytest.raises(KeyboardInterrupt):
        nightly.run_nightly(settings,str(config),sources=['sam','nyc'],sam_request_budget=2,sam_budget_date=today())
    with Database(settings.db) as db:
        from procurement_guru.operations import recover_interrupted
        lock = execution_lock(settings.db)
        try:
            recover_interrupted(db)
        finally:
            lock.close()
        text = render_report(db,load_profile())
        assert 'Sources not completed: sam, nyc.' in text and 'Interrupted' in text


def test_report_handles_interruption_before_initial_batch_results(setup):
    from procurement_guru.operations import recover_interrupted
    settings, config = setup
    with Database(settings.db) as db, db.connection:
        db.connection.execute("INSERT INTO operations(kind,status,started_at,parameters) VALUES ('nightly','running',?,?)",
            (datetime.now(timezone.utc).isoformat(),json.dumps(dict(sources=['nyc','sam']))))
    lock = execution_lock(settings.db)
    try:
        with Database(settings.db) as db:
            recover_interrupted(db)
            text = render_report(db,load_profile())
            assert 'Sources not completed: nyc, sam.' in text
            assert 'Interrupted' in text
    finally:
        lock.close()
