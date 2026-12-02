import logging
import sqlite3
from procurement_guru.connectors.base import Connector, ConnectorError, QuotaExhausted, UpstreamUnavailable
from procurement_guru.coverage import finish_coverage
from procurement_guru.db import Database
from procurement_guru.models import utc_now
from procurement_guru.config import redact_credentials

logger = logging.getLogger(__name__)


def ingest(db: Database | None, connector: Connector, *, dry_run: bool = False) -> dict:
    if not dry_run and db is None:
        raise ValueError('database required outside dry-run')
    result = dict(status='success', fetched=0, inserted=0, updated=0, unchanged=0,
                  rejected=0, errors=[], dry_run=dry_run)
    run_id = db.start_run(connector.name, connector.metadata) if not dry_run else None
    stop_reason = None
    try:
        records = connector.records()
        if connector.name == 'undp':
            records = list(records)
            connector.enrich(records, db=None if dry_run else db)
        for record in records:
            result['fetched'] += 1
            try:
                opportunity = connector.normalize(redact_credentials(record), utc_now())
            except (ValueError, TypeError, KeyError) as exc:
                result['rejected'] += 1
                # Avoid leaking source payloads/contact details through diagnostic messages.
                message = f'record {result["fetched"]}: invalid source record ({type(exc).__name__})'
                result['errors'].append(message)
                logger.warning(message)
                continue
            if not dry_run:
                result[db.upsert(opportunity)] += 1
        if not dry_run and connector.name == 'undp' and connector.metadata.get('detail_enriched'):
            from procurement_guru.operations import assess_pending
            from procurement_guru.profile import load_profile
            result['assessment'] = assess_pending(db, load_profile(connector.settings.profile), source='undp')
    except (ConnectorError, OSError, sqlite3.Error) as exc:
        stop_reason = 'quota_exhausted' if isinstance(exc, QuotaExhausted) else 'unavailable' if isinstance(exc, UpstreamUnavailable) else 'failed'
        message = redact_credentials(str(exc))
        result['errors'].append(message)
        result['status'] = 'partial' if result['fetched'] else 'failed'
        logger.error('ingestion failed source=%s error=%s', connector.name, message)
    except Exception as exc:
        stop_reason = 'failed'
        # Preserve counters/earlier writes while keeping unexpected payloads and
        # transport internals out of logs and operation history.
        result['errors'].append(f'Unexpected {type(exc).__name__}; earlier records retained; check configuration and retry.')
        result['status'] = 'partial' if result['fetched'] else 'failed'
    if result['rejected'] and result['status'] == 'success':
        result['status'] = 'partial'
    finish_coverage(connector, result, stop_reason)
    if run_id is not None:
        db.finish_run(run_id, result, connector.metadata)
    return result
