"""Server-side browsing queries; reuse the assessment engine for derived facts.

Derived facts live only in this Explorer's request-local memory. SQL retains
filtering and ordering semantics; no persisted cache or assessment is written.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from procurement_guru.assessment import classify, stale, MANUAL, DISQUALIFIED, ELIGIBLE
from procurement_guru.awards import opportunity_value
from procurement_guru.db import REVIEW_STATES
from procurement_guru.models import status

RELEVANCE = ('HIGH RELEVANCE', 'MODERATE RELEVANCE', 'LOW RELEVANCE', 'IRRELEVANT', 'INSUFFICIENT INFORMATION')
ELIGIBILITY = (ELIGIBLE, MANUAL, DISQUALIFIED)
SORTS = {'score': "json_extract(view,'$.score') DESC NULLS LAST, published_at DESC NULLS LAST, id DESC",
         'published': 'published_at DESC NULLS LAST, id DESC',
         'deadline': 'julianday(due_at) ASC NULLS LAST, id DESC',
         'agency': "coalesce(agency,'') COLLATE NOCASE, id DESC",
         'updated': 'last_seen_at DESC, id DESC'}
STATUS = ('open', 'closed', 'unknown', 'active', 'expired', 'missing_deadline', 'upcoming')
FIELDS = ('source', 'title', 'description', 'agency', 'opportunity_type', 'published_at', 'due_at',
          'due_precision', 'source_timezone', 'notice_url', 'source_payload', 'warnings', 'location')


def parse_filters(values):
    """Bound user input before constructing any queries; SQL values are parameters."""
    allowed = {'search', 'source', 'agency', 'type', 'min_score', 'relevance', 'service',
               'eligibility', 'status', 'review', 'freshness', 'sort', 'page', 'per_page',
               'deadline_after', 'deadline_before', 'selection', 'imported_after', 'evidence', 'investigation', 'published_after', 'published_before', 'actionability'}
    result = {key: values.get(key, '').strip() for key in allowed}
    if any(len(v) > 300 for v in result.values()):
        raise ValueError('Filter values must be <=300 characters')
    for key, choices in [('relevance', RELEVANCE), ('eligibility', ELIGIBILITY),
                         ('status', STATUS), ('review', REVIEW_STATES),
                         ('freshness', ('current', 'stale', 'unassessed')),
                         ('evidence', ('sparse', 'scope_text_present')),
                         ('investigation', ('scope_check', 'metadata_check', 'routine')),
                         ('actionability', ('bid', 'monitor', 'partner_intel', 'unknown')),
                         ('sort', SORTS), ('selection', ('primary', 'partner'))]:
        if result[key] and result[key] not in choices:
            raise ValueError(f'Invalid {key} filter')
    for key in ('deadline_after', 'deadline_before', 'imported_after', 'published_after', 'published_before'):
        if result[key]:
            from datetime import date
            result[key] = date.fromisoformat(result[key]).isoformat()
    for key, default, minimum, maximum in [('page', 1, 1, 1000000), ('per_page', 25, 1, 100),
                                           ('min_score', None, 0, 100)]:
        value = int(result[key]) if result[key] else default
        if value is not None and not minimum <= value <= maximum:
            raise ValueError(f'{key} must be between {minimum} and {maximum}')
        result[key] = value
    result['sort'] = result['sort'] or 'score'
    if result['deadline_after'] and result['deadline_before'] and result['deadline_after'] > result['deadline_before']:
        raise ValueError('Deadline after must not exceed deadline before')
    if result['published_after'] and result['published_before'] and result['published_after'] > result['published_before']:
        raise ValueError('Publication after must not exceed publication before')
    return result


class Explorer:
    def __init__(self, db, profile, now=None):
        self.db = db
        self.now = now or datetime.now(timezone.utc)
        self.profile = profile
        # Compact derived JSON only: never retain raw payloads/descriptions here.
        self._views = {}
        self._generation = None
        suffix = format(id(self), 'x')
        self._savepoint = 'explorer_' + suffix
        self._lookup = 'pg_cached_' + suffix
        self._has = 'pg_has_' + suffix
        db.connection.create_function(self._lookup, 1, lambda key: self._views[key])
        db.connection.create_function(self._has, 1, lambda key: key in self._views)

    @contextmanager
    def _snapshot(self):
        # Derivation, ID selection and page fetch must see the same database,
        # including when ingestion/reviews commit concurrently. Nest safely in
        # the existing export snapshot or a caller-owned transaction.
        self.db.connection.execute('SAVEPOINT ' + self._savepoint)
        try:
            yield
        finally:
            self.db.connection.execute('RELEASE SAVEPOINT ' + self._savepoint)

    def _ensure_views(self, where='', params=()):
        connection = self.db.connection
        generation = (connection.total_changes, connection.execute('PRAGMA data_version').fetchone()[0])
        if generation != self._generation:
            self._views.clear()
            self._generation = generation
        columns = ','.join('o.' + k for k in FIELDS)
        # Stored predicates execute before JSON parsing and classification. On the
        # dashboard, metrics has already populated these facts for the same request.
        predicate = (where + ' AND ' if where else ' WHERE ') + f'NOT {self._has}(o.id)'
        for row in connection.execute(f'''SELECT o.id,{columns},a.assessment_json,
                coalesce(r.state,'new') AS review_state
                FROM opportunities o LEFT JOIN reviews r ON r.opportunity_id=o.id
                LEFT JOIN assessments a ON a.opportunity_id=o.id''' + predicate, params):
            try:
                assessment = json.loads(row['assessment_json']) if row['assessment_json'] else None
                self._views[row['id']] = json.dumps(self.describe(dict(row), assessment))
            except Exception:
                # Preserve the former SQLite-UDF error boundary for malformed
                # imported JSON/fields, without leaking their values into logs.
                error = sqlite3.OperationalError('Opportunity derivation failed')
                error.sqlite_errorcode, error.sqlite_errorname = sqlite3.SQLITE_ERROR, 'SQLITE_ERROR'
                raise error from None

    def _records(self, where=''):
        # A small materialized relation for filtering/sorting/aggregation. Raw text
        # is read only during derivation or when fetching the selected page/export.
        return f'''WITH records AS MATERIALIZED (
            SELECT o.id,o.published_at,o.due_at,o.agency,o.last_seen_at,
                   coalesce(r.state,'new') AS review_state,{self._lookup}(o.id) AS view
            FROM opportunities o LEFT JOIN reviews r ON r.opportunity_id=o.id{where})'''

    def describe(self, row, a):
        freshness = 'unassessed' if not a else 'stale' if stale(a, row, self.profile, self.now) else 'current'
        kind, _ = classify(row)
        state, action = status({**row, 'opportunity_type': kind}, self.now)
        expired = status({**row, 'source': 'deadline_only', 'opportunity_type': 'unknown'}, self.now)[0] == 'closed'
        current = a if freshness == 'current' else {}
        return {'freshness': freshness, 'classification': kind, 'status': state,
                'actionability': action, 'expired': expired,
                'published_value': opportunity_value(row['source'], json.loads(row['source_payload'])),
                'score': current.get('technical_score'), 'relevance': current.get('relevance'),
                'eligibility': current.get('eligibility'), 'services': current.get('service_areas', []),
                'evidence': current.get('evidence_completeness'),
                'investigation': current.get('investigation_priority')}

    def query(self, f, *, shortlist=False, complete=False):
        with self._snapshot():
            return self._query(f, shortlist=shortlist, complete=complete)

    def _query(self, f, *, shortlist=False, complete=False):
        conditions, params, stored, stored_params = [], [], [], []
        def add(sql, *values, early=False):
            (stored if early else conditions).append(sql)
            (stored_params if early else params).extend(values)
        def view(key):
            return f"json_extract(view,'$.{key}')"
        if f['imported_after']:
            add('substr(first_seen_at,1,10)>=?', f['imported_after'], early=True)
        for key, comparison in [('published_after', '>='), ('published_before', '<=')]:
            if f[key]:
                add(f'substr(published_at,1,10){comparison}?', f[key], early=True)
        if f['actionability']:
            add(f"{view('actionability')}=?", f['actionability'])
        if f['source']:
            add('source=?', f['source'], early=True)
        if f['agency']:
            add("instr(lower(coalesce(agency,'')),lower(?))>0", f['agency'], early=True)
        if f['search']:
            add("instr(lower(title || ' ' || description),lower(?))>0", f['search'], early=True)
        for key, name in [('type', 'classification'), ('relevance', 'relevance'), ('eligibility', 'eligibility'), ('freshness', 'freshness'), ('evidence', 'evidence'), ('investigation', 'investigation')]:
            if f[key]:
                add(f'{view(name)}=?', f[key])
        if f['min_score'] is not None:
            add(f"{view('score')}>=?", f['min_score'])
        if f['service']:
            add("EXISTS (SELECT 1 FROM json_each(json_extract(view,'$.services')) WHERE value=?)", f['service'])
        if f['review']:
            add("coalesce(r.state,'new')=?", f['review'], early=True)
        if shortlist:
            states = ('seek_subcontracting',) if f['selection'] == 'partner' else ('shortlisted', 'pursue')
            add("coalesce(r.state,'new') IN (" + ','.join('?' for _ in states) + ')', *states, early=True)
        for key, comparison in [('deadline_after', '>='), ('deadline_before', '<=')]:
            if f[key]:
                add(f'substr(due_at,1,10){comparison}?', f[key], early=True)
        state = f['status']
        if state in ('open', 'closed', 'unknown'):
            add(f"{view('status')}=?", state)
        elif state == 'expired':
            add(f"{view('expired')}=1")
        elif state == 'missing_deadline':
            add('due_at IS NULL', early=True)
        if state in ('active', 'upcoming'):
            add(f"{view('status')}='open' AND {view('actionability')}='bid'")
        if state == 'upcoming':
            add('substr(due_at,1,10)<=?', (self.now + timedelta(days=14)).date().isoformat(), early=True)
        stored_where = ' WHERE ' + ' AND '.join(stored) if stored else ''
        self._ensure_views(stored_where, stored_params)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        # One compact ordered ID result supplies count AND page boundaries, even
        # for out-of-range pages and empty results. No second full derivation.
        ids = [r[0] for r in self.db.connection.execute(
            self._records(stored_where) + ' SELECT id FROM records' + where +
            f' ORDER BY {SORTS[f["sort"]]}', (*stored_params, *params))]
        count = len(ids)
        pages = max(1, (count + f['per_page'] - 1) // f['per_page'])
        page = min(f['page'], pages)
        selected = ids if complete else ids[(page-1)*f['per_page']:page*f['per_page']]
        columns = ('o.*' if complete else 'o.id,o.title,o.agency,o.source,o.notice_url,o.published_at,o.due_at,'
                   'o.due_precision,o.source_timezone,o.last_seen_at')
        by_id = {}
        # Bound SQLite parameters for complete exports as well as normal pages.
        for start in range(0, len(selected), 500):
            batch = selected[start:start+500]
            for row in self.db.connection.execute(
                f"SELECT {columns},coalesce(r.state,'new') AS review_state,r.notes,r.next_action "
                'FROM opportunities o LEFT JOIN reviews r ON r.opportunity_id=o.id '
                'WHERE o.id IN (' + ','.join('?' for _ in batch) + ')', batch):
                item = dict(row)
                item.update(json.loads(self._views[item['id']]))
                by_id[item['id']] = item
        return {'rows': [by_id[key] for key in selected], 'total': count, 'pages': pages, 'page': page}

    def metrics(self):
        with self._snapshot():
            return self._metrics()

    def _metrics(self):
        expressions = {
            'Total sourced opportunities': '1',
            'Active solicitations': "json_extract(view,'$.status')='open' AND json_extract(view,'$.actionability')='bid'",
            'Expired response deadlines': "json_extract(view,'$.expired')=1",
            'Unknown deadlines': 'due_at IS NULL',
            'High technical relevance': "json_extract(view,'$.relevance')='HIGH RELEVANCE'",
            'Unassessed': "json_extract(view,'$.freshness')='unassessed'",
            'Stale assessments': "json_extract(view,'$.freshness')='stale'",
            'Manual eligibility review': "json_extract(view,'$.eligibility')='REQUIRES MANUAL REVIEW'",
            'Confirmed disqualifications': "json_extract(view,'$.eligibility')='CONFIRMED DISQUALIFICATION'",
            'Manually shortlisted / pursue': "review_state IN ('shortlisted','pursue')",
        }
        sql = ','.join(f'coalesce(sum(CASE WHEN {expr} THEN 1 ELSE 0 END),0) AS m{i}' for i, expr in enumerate(expressions.values()))
        self._ensure_views()
        row = self.db.connection.execute(self._records() + ' SELECT ' + sql + ' FROM records').fetchone()
        return dict(zip(expressions, row))

    def options(self):
        return {key: [row[0] for row in self.db.connection.execute(
            f'SELECT DISTINCT {key} FROM opportunities WHERE {key} IS NOT NULL ORDER BY {key}')]
                for key in ('source', 'agency')}

    def source_history(self, source, page=1, per_page=10):
        total = self.db.connection.execute('SELECT count(*) FROM source_runs WHERE source=?', (source,)).fetchone()[0]
        rows = [dict(r) for r in self.db.connection.execute(
            'SELECT * FROM source_runs WHERE source=? ORDER BY id DESC LIMIT ? OFFSET ?',
            (source, per_page, (page-1)*per_page))]
        return rows, total
