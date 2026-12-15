# Frozen Explorer from f24244b; semantic oracle and before/after benchmark only.
"""Server-side browsing queries; reuse the assessment engine for derived facts.

SQLite functions keep dates/fingerprints in Python's existing rules, while SQL
performs filtering, sorting, counting and pagination. No assessment is rewritten.
"""
from datetime import datetime, timedelta, timezone
import json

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
        db.connection.create_function('pg_view', 2, self._view)
        obj = ','.join(f"'{k}',o.{k}" for k in FIELDS)
        self.cte = f'''WITH records AS MATERIALIZED (
            SELECT o.*,coalesce(r.state,'new') AS review_state,r.notes,r.next_action,
            pg_view(json_object({obj}),a.assessment_json) AS view
            FROM opportunities o LEFT JOIN reviews r ON r.opportunity_id=o.id
            LEFT JOIN assessments a ON a.opportunity_id=o.id)'''

    def _view(self, row_json, assessment_json):
        return json.dumps(self.describe(json.loads(row_json), json.loads(assessment_json) if assessment_json else None))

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
        conditions, params = [], []
        def add(sql, *values):
            conditions.append(sql)
            params.extend(values)
        def view(key):
            return f"json_extract(view,'$.{key}')"
        if f['imported_after']:
            add('substr(first_seen_at,1,10)>=?', f['imported_after'])
        for key, comparison in [('published_after', '>='), ('published_before', '<=')]:
            if f[key]:
                add(f'substr(published_at,1,10){comparison}?', f[key])
        if f['actionability']:
            add(f"{view('actionability')}=?", f['actionability'])
        if f['source']:
            add('source=?', f['source'])
        if f['agency']:
            add("instr(lower(coalesce(agency,'')),lower(?))>0", f['agency'])
        if f['search']:
            add("instr(lower(title || ' ' || description),lower(?))>0", f['search'])
        for key, name in [('type', 'classification'), ('relevance', 'relevance'), ('eligibility', 'eligibility'), ('freshness', 'freshness'), ('evidence', 'evidence'), ('investigation', 'investigation')]:
            if f[key]:
                add(f'{view(name)}=?', f[key])
        if f['min_score'] is not None:
            add(f"{view('score')}>=?", f['min_score'])
        if f['service']:
            add("EXISTS (SELECT 1 FROM json_each(json_extract(view,'$.services')) WHERE value=?)", f['service'])
        if f['review']:
            add('review_state=?', f['review'])
        if shortlist:
            states = ('seek_subcontracting',) if f['selection'] == 'partner' else ('shortlisted', 'pursue')
            add('review_state IN (' + ','.join('?' for _ in states) + ')', *states)
        for key, comparison in [('deadline_after', '>='), ('deadline_before', '<=')]:
            if f[key]:
                add(f'substr(due_at,1,10){comparison}?', f[key])
        state = f['status']
        if state in ('open', 'closed', 'unknown'):
            add(f"{view('status')}=?", state)
        elif state == 'expired':
            add(f"{view('expired')}=1")
        elif state == 'missing_deadline':
            add('due_at IS NULL')
        if state in ('active', 'upcoming'):
            add(f"{view('status')}='open' AND {view('actionability')}='bid'")
        if state == 'upcoming':
            add('substr(due_at,1,10)<=?', (self.now + timedelta(days=14)).date().isoformat())
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        count = self.db.connection.execute(self.cte + ' SELECT count(*) FROM records' + where, params).fetchone()[0]
        pages = max(1, (count + f['per_page'] - 1) // f['per_page'])
        page = min(f['page'], pages)
        columns = ('*' if complete else 'id,title,agency,source,notice_url,published_at,due_at,'
                   'due_precision,source_timezone,last_seen_at,review_state,notes,next_action,view')
        pagination = '' if complete else ' LIMIT ? OFFSET ?'
        arguments = params if complete else (*params, f['per_page'], (page-1)*f['per_page'])
        rows = [dict(r) for r in self.db.connection.execute(
            self.cte + f' SELECT {columns} FROM records' + where +
            f' ORDER BY {SORTS[f["sort"]]}' + pagination, arguments)]
        for row in rows:
            row.update(json.loads(row.pop('view')))
        return {'rows': rows, 'total': count, 'pages': pages, 'page': page}

    def metrics(self):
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
        row = self.db.connection.execute(self.cte + ' SELECT ' + sql + ' FROM records').fetchone()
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
