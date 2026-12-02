"""Synchronous single-lock nightly batch; no scheduler, subprocess or work queue."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
import os
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from procurement_guru.config import Settings, load_settings, load_nightly_settings, redact_credentials
from procurement_guru.connectors.base import QuotaExhausted, UpstreamUnavailable
from procurement_guru.connectors.registry import LIVE_SOURCES, SOURCE_INFO, SOCRATA_DATASETS, create_connector
from procurement_guru.coverage import finish_coverage
from procurement_guru.db import Database
from procurement_guru.models import utc_now
from procurement_guru.operations import execution_lock, recover_interrupted, assess_pending
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import write_report

logger = logging.getLogger(__name__)
COUNTS = ('fetched', 'inserted', 'updated', 'unchanged', 'rejected')


def _save(db, operation_id, result, final=False):
    with db.connection:
        db.connection.execute('UPDATE operations SET status=?,ended_at=?,results=? WHERE id=?',
            (('completed' if result['status'] == 'success' else result['status']) if final else 'running',
             result.get('ended_at') if final else None,
             json.dumps(redact_credentials(result)), operation_id))


def _failed_source(db, name, message, state='failed', after=0):
    """Configuration/readiness failures are durable even when no connector exists."""
    metadata = dict(access_method=SOURCE_INFO[name]['access'], ingestion_mode='exhaustive')
    result = dict(status='failed', **{key:0 for key in COUNTS}, errors=[message], dry_run=False)
    connector = SimpleNamespace(name=name, settings=Settings(exhaustive=True), metadata=metadata)
    finish_coverage(connector, result, state)
    pending = db.connection.execute(
        "SELECT id FROM source_runs WHERE source=? AND id>? AND status='running' ORDER BY id DESC LIMIT 1",
        (name, after)).fetchone()
    run_id = pending['id'] if pending else db.start_run(name, metadata)
    db.finish_run(run_id, result, metadata)
    return {**result, 'metadata':metadata}


def _reserve_sam(db, operation_id, result, options, settings):
    if settings.db == ':memory:':
        raise UpstreamUnavailable('Nightly SAM requires a persistent database for shared request accounting')
    today = datetime.now(timezone.utc).date().isoformat()
    if options.sam_budget_date != today or options.sam_request_budget is None:
        raise UpstreamUnavailable('Nightly SAM requires a verified sam_request_budget and current UTC sam_budget_date')
    spent = 0
    for row in db.connection.execute("SELECT results FROM operations WHERE kind='nightly' AND id<>? "
            "AND json_extract(parameters,'$.sam_budget_date')=?", (operation_id, today)):
        charge = json.loads(row['results']).get('sam_budget', {}).get('charged', 0)
        if type(charge) is not int or charge < 0:
            raise ValueError('Invalid saved SAM request accounting; inspect operation history')
        spent += charge
    remaining = max(0, options.sam_request_budget - spent)
    allocated = min(settings.max_requests, remaining)
    result['sam_budget'] = dict(date=today, daily_allocation=options.sam_request_budget,
        previously_charged=spent, available_before=remaining, reserved=allocated,
        charged=allocated, requests=None, uncertain=bool(allocated))
    # Commit before any network call. An interrupted run consumes the full reservation.
    _save(db, operation_id, result)
    if not allocated:
        raise QuotaExhausted('Nightly SAM daily allocation exhausted by prior batches; no request attempted')
    return replace(settings, verified_request_budget=allocated, retries=0)


def _source_outcome(result):
    """A processed local file must not masquerade as successful upstream refresh."""
    coverage = result.get('coverage', {})
    return (result['status'] == 'success' and coverage.get('state') == 'exhausted'
            and coverage.get('upstream') == 'attempted'
            and not result.get('metadata', {}).get('detail_failed'))


def _status(result):
    sources = list(result['sources'].values())
    if not any(s['status'] != 'failed' for s in sources):
        return 'failed'
    return 'success' if all(_source_outcome(s) for s in sources) and not result['errors'] else 'partial'


def run_nightly(settings, config_path=None, *, sources=None, sam_request_budget=None,
                sam_budget_date=None, output_dir=None, report_limit=10):
    options = load_nightly_settings(config_path)
    overrides = {key:value for key,value in dict(sources=sources,
        sam_request_budget=sam_request_budget, sam_budget_date=sam_budget_date).items() if value is not None}
    options = replace(options, **overrides)
    selected = tuple(options.sources or LIVE_SOURCES)
    if type(report_limit) is not int or report_limit < 1:
        raise ValueError('report_limit must be positive')
    profile = load_profile(settings.profile)
    directory = output_dir or settings.report_dir
    batch_time = datetime.now(timezone.utc)
    lock = execution_lock(settings.db) if settings.db != ':memory:' else nullcontext()
    with lock, Database(settings.db) as db:
        recover_interrupted(db)
        parameters = dict(sources=selected, exhaustive=True,
            sam_budget_date=options.sam_budget_date, sam_request_budget=options.sam_request_budget)
        with db.connection:
            operation_id = db.connection.execute("INSERT INTO operations(kind,status,started_at,parameters) "
                "VALUES ('nightly','running',?,?)", (utc_now(), json.dumps(parameters))).lastrowid
        result = dict(id=operation_id, status='running', started_at=utc_now(), ended_at=None,
            planned_sources=list(selected), sources={}, assessment=dict(assessed=0,newly_assessed=0,reassessed=0,unchanged=0,sources={}),
            counts={key:0 for key in COUNTS}, errors=[], warnings=[], report=None, report_path=None)
        _save(db, operation_id, result)
        for name in selected:
            started = utc_now()
            before = db.connection.execute('SELECT coalesce(max(id),0) FROM source_runs').fetchone()[0]
            connector = None
            try:
                source_settings = replace(load_settings(config_path, source=name), db=settings.db,
                    profile=settings.profile, exhaustive=True)
                if name != 'nyscr' and source_settings.end_date is None:
                    zone = SOCRATA_DATASETS[name].timezone if name in SOCRATA_DATASETS else (
                        'America/New_York' if name == 'passport' else 'UTC')
                    source_settings = replace(source_settings, end_date=batch_time.astimezone(ZoneInfo(zone)).date().isoformat())
                if name == 'sam':
                    if not os.environ.get('SAM_API_KEY', '').strip():
                        raise UpstreamUnavailable('SAM_API_KEY is not configured; no request attempted')
                    source_settings = _reserve_sam(db, operation_id, result, options, source_settings)
                if name == 'nyscr' and not source_settings.inbox_dir:
                    raise UpstreamUnavailable('NYSCR local inbox is not configured; no upstream acquisition is available')
                connector = create_connector(name, source_settings)
                if name == 'sam':
                    fetch = connector.fetch
                    def dated_fetch(url, transport):
                        if datetime.now(timezone.utc).date().isoformat() != options.sam_budget_date:
                            raise UpstreamUnavailable('SAM verified budget date elapsed; no request attempted')
                        return fetch(url, transport)
                    connector.fetch = dated_fetch
                logger.info('nightly source_start batch=%s source=%s', operation_id, name)
                outcome = ingest(db, connector)
                outcome['metadata'] = connector.metadata
            except Exception as exc:
                state = 'quota_exhausted' if isinstance(exc, QuotaExhausted) else 'unavailable' if isinstance(exc, UpstreamUnavailable) else 'failed'
                message = str(exc) if isinstance(exc, (QuotaExhausted, UpstreamUnavailable)) else (
                    f'Source setup/execution failed ({type(exc).__name__}); inspect configuration; earlier writes retained')
                outcome = _failed_source(db, name, redact_credentials(message), state, before)
            if name == 'sam' and result.get('sam_budget', {}).get('reserved'):
                requests = connector.metadata.get('requests') if connector else None
                budget = result['sam_budget']
                if type(requests) is int and 0 <= requests <= budget['reserved']:
                    budget.update(charged=requests, requests=requests, uncertain=False)
                # Unknown attempt count retains its full reservation, including setup failure.
            outcome.update(started_at=started, ended_at=utc_now())
            result['sources'][name] = outcome
            for key in COUNTS:
                result['counts'][key] += outcome[key]
            if outcome.get('coverage', {}).get('upstream') in {'unavailable', 'not_refreshed'}:
                result['warnings'].append(f'{name}: upstream was not refreshed; stored/local data may be stale')
            if outcome.get('metadata', {}).get('detail_failed'):
                result['warnings'].append(f'{name}: optional detail enrichment failed; listing coverage is separate')
            _save(db, operation_id, result)
            logger.info('nightly source_end batch=%s source=%s status=%s coverage=%s',
                        operation_id, name, outcome['status'], outcome['coverage']['state'])
        # Assess each selected source independently, including prior records after failed refresh.
        for name in selected:
            try:
                counts = assess_pending(db, profile, source=name)
                result['assessment']['sources'][name] = dict(status='success', **counts)
                for key, value in counts.items():
                    result['assessment'][key] += value
            except Exception as exc:
                message = f'{name}: assessment failed ({type(exc).__name__}); current assessments may be incomplete'
                result['errors'].append(message)
                result['assessment']['sources'][name] = dict(status='failed', error=message)
            _save(db, operation_id, result)
        result['status'] = _status(result)
        result['ended_at'] = utc_now()  # Ingestion/assessment end, before report output.
        _save(db, operation_id, result)
        try:
            path = write_report(db, profile, directory, report_limit, batch=result)
            result.update(report=path.name, report_path=str(path.resolve()))
        except Exception as exc:
            result['status'] = 'failed'
            result['errors'].append(f'Markdown report failed ({type(exc).__name__}); inspect output directory and retry')
        result['ended_at'] = utc_now()
        _save(db, operation_id, result, final=True)
        return redact_credentials(result)
