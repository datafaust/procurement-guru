"""One local background operation, durable history, independent SQLite connections.

A database-adjacent flock is held from submission to completion. It protects multiple
local web instances; the database unique index is a second line of defense. No queue
service, shell execution, or credentials in parameters. Abrupt shutdown releases the
OS lock; the next startup/submit marks unfinished work interrupted, never successful.
"""
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import threading

from procurement_guru.assessment import assess, stale
from procurement_guru.config import load_settings, redact_credentials
from procurement_guru.connectors.nyc_city_record import NYCConnector
from procurement_guru.connectors.sam_gov import SAMConnector
from procurement_guru.connectors.registry import LIVE_SOURCES, create_connector
from procurement_guru.db import Database
from procurement_guru.models import utc_now
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import write_report


class Busy(ValueError):
    pass


def execution_lock(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(str(path) + '.operations.lock', 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise Busy('An operation is already queued or running. Open Operations for progress.') from None
    return lock


def assess_pending(db, profile, *, mode='pending', source=None):
    result = dict(assessed=0, newly_assessed=0, reassessed=0, unchanged=0)
    for row in db.all(source):
        old = db.assessment(row['id'])
        needed = (mode == 'all' or (not old and mode in {'pending', 'unassessed'}) or
                  (old and mode in {'pending', 'stale'} and stale(old, row, profile)))
        if needed:
            db.save_assessment(row['id'], assess(row, profile))
            result['assessed'] += 1
            result['reassessed' if old else 'newly_assessed'] += 1
        else:
            result['unchanged'] += 1
    return result


def recover_interrupted(db):
    """Call only while holding the shared execution lock; preserve quota reservations."""
    with db.connection:
        db.connection.execute("""UPDATE operations SET status='failed',ended_at=?,
            results=json_set(results,'$.error','Interrupted before completion; partial writes may have been retained.')
            WHERE status IN ('queued','running')""", (utc_now(),))
        # No operation owns the lock now. Historical running imports are uncertain too.
        db.connection.execute("""UPDATE source_runs SET status='failed',ended_at=?,
            errors='["Interrupted or unfinished import; coverage unknown; inspect retained records."]'
            WHERE status='running'""", (utc_now(),))


class Operations:
    def __init__(self, settings, profile_path=None, config_path=None):
        self.settings = settings
        self.database = str(Path(settings.db).resolve())
        self.profile_path = profile_path
        self.config_path = config_path
        self.sam_settings = replace(load_settings(config_path, source='sam'), db=self.database,
                                    profile=profile_path or settings.profile)
        self.extra_settings = {name: replace(load_settings(config_path, source=name), db=self.database,
                               profile=profile_path or settings.profile) for name in LIVE_SOURCES if name not in {'nyc','sam'}}
        self.thread = None
        # Only recover when no other process/thread holds the execution lock.
        try:
            lock = self._lock()
        except Busy:
            return
        try:
            self._recover()
        finally:
            lock.close()

    def _lock(self):
        return execution_lock(self.database)

    def _recover(self):
        with Database(self.database) as db:
            recover_interrupted(db)

    def source_settings(self, source):
        if source == 'nyc':
            return self.settings
        return self.sam_settings if source == 'sam' else self.extra_settings[source]

    def defaults(self, source):
        s = self.source_settings(source)
        return {'days': min(s.days, 14 if source == 'sam' else 30),
                'limit': min(s.limit, 25 if source == 'sam' else 100),
                'max_requests': min(getattr(s, 'max_requests', 1), 2)}

    def ready(self, source):
        s = self.source_settings(source)
        if not s.enabled:
            return False, 'Disabled in configuration'
        if source == 'sam' and not os.environ.get('SAM_API_KEY', '').strip():
            return False, 'SAM_API_KEY is not configured'
        if source == 'passport' and s.bulk_file:
            target = Path(s.bulk_file).expanduser()
            if target.is_symlink() or not target.is_file() or target.stat().st_size > 20_000_000:
                return False, 'PASSPort bulk file missing, unsafe or exceeds 20 MB; inspect local configuration'
            return True, 'Configured local PASSPort file; Refresh rereads it, upstream freshness unverified.'
        if source == 'nyscr':
            if not s.inbox_dir:
                return False, 'Configure [nyscr].inbox_dir with user-received .eml files; no mailbox access'
            from procurement_guru.connectors.local_email import email_paths
            from procurement_guru.connectors.base import ConnectorError
            try:
                email_paths(s.inbox_dir)
            except (ConnectorError, OSError):
                return False, 'NYSCR inbox missing, empty, unsafe or exceeds 200 files; inspect local configuration'
            return True, 'Local emails available; live format unverified. Refresh rereads files, never the portal.'
        return True, 'Configured; source access is confirmed only by a successful run'

    def validate(self, form):
        kind = form.get('kind', 'refresh')
        source = form.get('source', 'all')
        if kind not in {'ingest', 'assess', 'refresh', 'report'} or source not in {'all', *LIVE_SOURCES}:
            raise ValueError('Unsupported operation or source')
        mode = form.get('mode', 'pending')
        discovery = form.get('discovery', 'targeted')
        if mode not in {'pending', 'unassessed', 'stale', 'all'} or discovery not in {'targeted', 'configured', 'broad'}:
            raise ValueError('Unsupported assessment or discovery mode')
        p = dict(kind=kind, source=source, mode=mode, discovery=discovery,
                 dry_run=form.get('dry_run') == 'on')
        if p['dry_run'] and kind != 'ingest':
            raise ValueError('Dry run is available for ingestion only')
        # Separate limits keep a combined refresh conservative for SAM.
        for name in LIVE_SOURCES:
            defaults = self.defaults(name)
            for key, maximum in [('days',365), ('limit',1000), ('max_requests',10)]:
                field = f'{name}_{key}'
                raw = form.get(field, str(defaults[key]))
                try:
                    number = int(raw)
                except (ValueError, TypeError):
                    raise ValueError(f'{field} must be an integer') from None
                if not 1 <= number <= maximum:
                    raise ValueError(f'{field} must be between 1 and {maximum}')
                p[field] = number
        try:
            p['report_limit'] = int(form.get('report_limit', '10'))
        except (ValueError, TypeError):
            raise ValueError('Report limit must be an integer') from None
        if not 1 <= p['report_limit'] <= 100:
            raise ValueError('Report limit must be between 1 and 100')
        return p

    def submit(self, form):
        p = self.validate(form)
        lock = self._lock()
        row_id = None
        try:
            self._recover()
            with Database(self.database) as db, db.connection:
                row_id = db.connection.execute("""INSERT INTO operations(kind,status,started_at,parameters)
                    VALUES (?,'queued',?,?)""", (p['kind'], utc_now(), json.dumps(p))).lastrowid
            self.thread = threading.Thread(target=self._execute, args=(row_id,p,lock), daemon=True,
                                           name=f'procurement-operation-{row_id}')
            self.thread.start()
            return row_id
        except Exception:
            try:
                if row_id is not None:
                    with Database(self.database) as db:
                        self._save(db, row_id, 'failed', {'error':'Background worker could not start; retry after restarting the application.'}, True)
            finally:
                lock.close()
            raise ValueError('Could not start operation; check local storage and restart the application.') from None

    def _save(self, db, row_id, status, result, final=False):
        with db.connection:
            db.connection.execute('UPDATE operations SET status=?,results=?,ended_at=? WHERE id=?',
                                  (status, json.dumps(redact_credentials(result)), utc_now() if final else None, row_id))

    def _execute(self, row_id, p, lock):
        result = dict(sources={}, assessment={}, warnings=[])
        try:
            with Database(self.database) as db:
                self._save(db, row_id, 'running', result)
                profile = load_profile(self.profile_path or self.settings.profile)
                source = None if p['source'] == 'all' else p['source']
                if p['kind'] in {'ingest', 'refresh'}:
                    for name in (LIVE_SOURCES if source is None else (source,)):
                        ready, reason = self.ready(name)
                        if not ready:
                            result['sources'][name] = {'status':'skipped', 'reason':reason}
                            self._save(db, row_id, 'running', result)
                            continue
                        source_started = utc_now()
                        before = db.connection.execute('SELECT coalesce(max(id),0) FROM source_runs').fetchone()[0]
                        connector = None
                        try:
                            s = replace(self.source_settings(name), exhaustive=False, partition_days=None,
                                        start_date=None, end_date=None,
                                        days=p[f'{name}_days'], limit=p[f'{name}_limit'])
                            if name == 'sam':
                                filters = (profile.data.get('federal_discovery', {}) if p['discovery'] == 'targeted' else
                                           dict(ptypes=(),naics=(),psc=(),state=None,zip=None) if p['discovery']=='broad' else {})
                                s = replace(s, **filters, retries=0, max_requests=p['sam_max_requests'])
                                connector = SAMConnector(s)
                            else:
                                connector = NYCConnector(s) if name == 'nyc' else create_connector(name, s)
                            outcome = ingest(db, connector, dry_run=p['dry_run'])
                            outcome.update(started_at=source_started, ended_at=utc_now())
                            outcome['metadata'] = connector.metadata
                            complete = connector.metadata.get('local_batch_complete', False) if name == 'nyscr' else connector.metadata.get('complete_window', False)
                            if not complete and outcome['status'] == 'success':
                                outcome['status'] = 'partial'
                                outcome['errors'].append('Selected email batch was not fully processed; coverage is incomplete.' if name == 'nyscr' else 'Requested publication window was not fully processed; coverage is incomplete.')
                                if not p['dry_run']:
                                    run = db.connection.execute('SELECT max(id) FROM source_runs WHERE id>?', (before,)).fetchone()[0]
                                    if run:
                                        db.finish_run(run, outcome, connector.metadata)
                            result['sources'][name] = outcome
                        except Exception as exc:
                            # Unexpected exception messages can include credentials or payloads.
                            result['sources'][name] = {'status':'failed', 'error':f'Unexpected {type(exc).__name__}; inspect configuration and retry.'}
                            if connector:
                                result['sources'][name]['metadata'] = connector.metadata
                            with db.connection:
                                db.connection.execute("UPDATE source_runs SET status='failed',ended_at=?,errors=? WHERE id>? AND status='running'",
                                                      (utc_now(), '["Unexpected connector failure; partial records retained."]', before))
                        self._save(db, row_id, 'running', result)
                if p['kind'] in {'assess','refresh'}:
                    result['assessment'] = assess_pending(db, profile, mode=p['mode'], source=source)
                if p['kind'] == 'report':
                    from datetime import datetime, timezone
                    filename = datetime.now(timezone.utc).date().isoformat() + (f'-{source}' if source else '') + '.md'
                    target = Path(self.settings.report_dir).resolve() / filename
                    if target.is_symlink():
                        raise ValueError('Report target is a symbolic link')
                    path = write_report(db, profile, self.settings.report_dir, p['report_limit'], source=source)
                    # Redact existing historic text before offering any report to the browser.
                    path.write_text(redact_credentials(path.read_text(encoding='utf-8')), encoding='utf-8')
                    result['report'] = path.name
                statuses = [r['status'] for r in result['sources'].values()]
                if statuses and all(s in {'failed','skipped'} for s in statuses):
                    final = 'partial' if result['assessment'].get('assessed') else 'failed'
                elif any(s != 'success' for s in statuses):
                    final = 'partial'
                else:
                    final = 'completed'
                self._save(db, row_id, final, result, True)
        except Exception as exc:
            result['error'] = f'Operation failed ({type(exc).__name__}); completed writes are retained. Check configuration and retry.'
            with Database(self.database) as db:
                self._save(db, row_id, 'failed', result, True)
        finally:
            lock.close()

    @staticmethod
    def history(db):
        rows = [dict(r) for r in db.connection.execute('SELECT * FROM operations ORDER BY id DESC LIMIT 30')]
        for row in rows:
            row['parameters'] = json.loads(row['parameters'])
            row['results'] = json.loads(row['results'])
        return rows
