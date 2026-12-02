from __future__ import annotations
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from procurement_guru.models import Opportunity, utc_now

SUGGESTION_EXCLUDED_STATES = frozenset({'skip', 'submitted', 'won', 'lost'})
SCHEMA_VERSION = 3
REVIEW_STATES = {
    'new': 'New', 'investigating': 'Investigating', 'shortlisted': 'Shortlisted',
    'pursue': 'Pursue', 'seek_subcontracting': 'Seek subcontracting', 'skip': 'Skip',
    'reviewing': 'Reviewing (legacy)', 'submitted': 'Submitted', 'won': 'Won', 'lost': 'Lost',
}
SCHEMA = '''
CREATE TABLE opportunities (
 id INTEGER PRIMARY KEY,
 source TEXT NOT NULL, source_record_id TEXT NOT NULL,
 identity_key TEXT NOT NULL, title TEXT NOT NULL,
 agency TEXT, notice_url TEXT, solicitation_id TEXT, description TEXT NOT NULL,
 opportunity_type TEXT NOT NULL, published_at TEXT, due_at TEXT,
 due_precision TEXT NOT NULL, source_timezone TEXT NOT NULL,
 published_text TEXT, due_text TEXT, location TEXT,
 retrieved_at TEXT NOT NULL, source_payload TEXT NOT NULL, warnings TEXT NOT NULL,
 first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
 UNIQUE(source, identity_key)
);
CREATE UNIQUE INDEX source_identity ON opportunities(source, source_record_id)
 WHERE source_record_id != '';
CREATE INDEX publication ON opportunities(published_at);
CREATE TABLE observations (
 id INTEGER PRIMARY KEY, opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
 retrieved_at TEXT NOT NULL, source_payload TEXT NOT NULL
);
CREATE TABLE reviews (
 opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id),
 state TEXT NOT NULL DEFAULT 'new', notes TEXT NOT NULL DEFAULT '',
 next_action TEXT NOT NULL DEFAULT ''
);
CREATE TABLE source_runs (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, started_at TEXT NOT NULL,
 ended_at TEXT, status TEXT NOT NULL, fetched INTEGER NOT NULL DEFAULT 0,
 inserted INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0,
 unchanged INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0,
 errors TEXT NOT NULL DEFAULT '[]', metadata TEXT NOT NULL
);
'''


MIGRATION_2 = '''
CREATE TABLE assessments (
 opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id),
 assessed_at TEXT NOT NULL, engine_version TEXT NOT NULL,
 profile_fingerprint TEXT NOT NULL, content_fingerprint TEXT NOT NULL,
 technical_score INTEGER NOT NULL CHECK(technical_score BETWEEN 0 AND 100),
 relevance TEXT NOT NULL, eligibility TEXT NOT NULL, classification TEXT NOT NULL,
 assessment_json TEXT NOT NULL
);
CREATE INDEX assessment_score ON assessments(technical_score);
'''


MIGRATION_3 = """
CREATE TABLE operations (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
 started_at TEXT NOT NULL, ended_at TEXT,
 parameters TEXT NOT NULL, results TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX one_active_operation ON operations((1))
 WHERE status IN ('queued','running');
"""


class Database:
    def __init__(self, path: str):
        if path != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA foreign_keys = ON')
        self.connection.execute('PRAGMA busy_timeout = 5000')
        try:
            version = self.connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                self.connection.executescript('BEGIN;\n' + SCHEMA + '\nPRAGMA user_version = 1;\nCOMMIT;')
                version = 1
            if version == 1:
                self.connection.executescript('BEGIN;\n' + MIGRATION_2 + '\nPRAGMA user_version = 2;\nCOMMIT;')
                version = 2
            if version == 2:
                self.connection.executescript('BEGIN;\n' + MIGRATION_3 + '\nPRAGMA user_version = 3;\nCOMMIT;')
            elif version != SCHEMA_VERSION:
                raise ValueError(f'Unsupported database schema version {version}')
        except Exception:
            self.connection.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.connection.close()

    def upsert(self, opportunity: Opportunity) -> str:
        with self.connection:
            old = self.connection.execute(
                'SELECT * FROM opportunities WHERE source=? AND identity_key=?',
                (opportunity.source, opportunity.identity_key)).fetchone()
            observation = opportunity
            observed = False
            if old is not None and opportunity.source == 'checkbook':
                from procurement_guru.connectors.checkbook import normalize_contract, version
                history = [dict(row) for row in self.connection.execute(
                    'SELECT source_payload,retrieved_at FROM observations WHERE opportunity_id=? ORDER BY id',
                    (old['id'],))]
                # Include legacy normalized state if observation history is absent.
                if not history:
                    history = [dict(old)]
                observed = any(row['source_payload'] == opportunity.source_payload for row in history)
                candidates = history if observed else [*history, asdict(opportunity)]
                # Numeric amendment first, then latest observation within that version.
                _, winner = max(enumerate(candidates), key=lambda item: (
                    version(json.loads(item[1]['source_payload'])), item[1]['retrieved_at'], item[0]))
                opportunity = normalize_contract(json.loads(winner['source_payload']), winner['retrieved_at'])
            if old is not None and opportunity.source == 'nyscr':
                from datetime import datetime
                previous = json.loads(old['source_payload']).get('email_sent_at')
                incoming = json.loads(opportunity.source_payload).get('email_sent_at')
                if previous and (not incoming or datetime.fromisoformat(previous) > datetime.fromisoformat(incoming)):
                    # Retain the original incoming observation but preserve newer imported fields.
                    opportunity = Opportunity(**{key: old[key] for key in asdict(opportunity)})
            values = asdict(opportunity)
            if old is None:
                values.update(first_seen_at=opportunity.retrieved_at, last_seen_at=opportunity.retrieved_at)
                keys = ','.join(values)
                placeholders = ','.join('?' for _ in values)
                cursor = self.connection.execute(
                    f'INSERT INTO opportunities ({keys}) VALUES ({placeholders})', tuple(values.values()))
                row_id = cursor.lastrowid
                self.connection.execute('INSERT INTO reviews(opportunity_id) VALUES (?)', (row_id,))
                outcome = 'inserted'
            else:
                row_id = old['id']
                outcome = 'updated' if old['source_payload'] != opportunity.source_payload else 'unchanged'
                # Even an unchanged payload can gain corrected normalization on a later version.
                values['last_seen_at'] = max(old['last_seen_at'], observation.retrieved_at)
                if opportunity.source == 'checkbook':
                    outcome = 'unchanged' if observed else 'updated'
                assignments = ','.join(f'{key}=?' for key in values)
                self.connection.execute(f'UPDATE opportunities SET {assignments} WHERE id=?',
                                        (*values.values(), row_id))
            historical_email = (observation.source == 'nyscr' and observation.source_payload != opportunity.source_payload
                and not self.connection.execute('SELECT 1 FROM observations WHERE opportunity_id=? AND source_payload=?',
                                                (row_id, observation.source_payload)).fetchone())
            if outcome != 'unchanged' or historical_email:
                self.connection.execute(
                    'INSERT INTO observations(opportunity_id,retrieved_at,source_payload) VALUES (?,?,?)',
                    (row_id, observation.retrieved_at, observation.source_payload))
        return outcome

    def start_run(self, source: str, metadata: dict) -> int:
        with self.connection:
            return self.connection.execute(
                "INSERT INTO source_runs(source,started_at,status,metadata) VALUES (?,?,'running',?)",
                (source, utc_now(), json.dumps(metadata))).lastrowid

    def finish_run(self, run_id: int, result: dict, metadata: dict):
        with self.connection:
            self.connection.execute('''UPDATE source_runs SET ended_at=?,status=?,fetched=?,inserted=?,
                updated=?,unchanged=?,rejected=?,errors=?,metadata=? WHERE id=?''',
                (utc_now(), result['status'], result['fetched'], result['inserted'], result['updated'],
                 result['unchanged'], result['rejected'], json.dumps(result['errors']),
                 json.dumps(metadata), run_id))

    def list(self, limit: int = 20, search: str | None = None) -> list[dict]:
        where, args = ('', []) if not search else ('WHERE title LIKE ? OR description LIKE ?',
                                                  ['%' + search + '%'] * 2)
        return [dict(row) for row in self.connection.execute(
            f'SELECT * FROM opportunities {where} ORDER BY published_at DESC,id DESC LIMIT ?',
            (*args, limit))]

    def get(self, row_id: int) -> dict | None:
        row = self.connection.execute('''SELECT o.*,r.state AS review_state,r.notes,r.next_action
            FROM opportunities o LEFT JOIN reviews r ON o.id=r.opportunity_id WHERE o.id=?''',
            (row_id,)).fetchone()
        return dict(row) if row else None

    def stats(self) -> dict:
        return {
            'opportunities': self.connection.execute('SELECT count(*) FROM opportunities').fetchone()[0],
            'observations': self.connection.execute('SELECT count(*) FROM observations').fetchone()[0],
            'sources': [dict(row) for row in self.connection.execute(
                """SELECT names.source,
                (SELECT count(*) FROM opportunities o WHERE o.source=names.source) AS count,
                (SELECT max(last_seen_at) FROM opportunities o WHERE o.source=names.source) AS last_seen_at,
                (SELECT max(ended_at) FROM source_runs s WHERE s.source=names.source AND s.status='success') AS latest_success
                FROM (SELECT source FROM opportunities UNION SELECT source FROM source_runs) names
                ORDER BY names.source""")],
            'recent_runs': [dict(row) for row in self.connection.execute(
                'SELECT * FROM source_runs ORDER BY id DESC LIMIT 10')],
        }

    def all(self, source: str | None = None) -> list[dict]:
        query = "SELECT o.*,r.state AS review_state,r.notes,r.next_action FROM opportunities o LEFT JOIN reviews r ON o.id=r.opportunity_id"
        args = ()
        if source:
            query += ' WHERE o.source=?'
            args = (source,)
        return [dict(row) for row in self.connection.execute(query + ' ORDER BY o.id', args)]

    def save_assessment(self, opportunity_id: int, assessment: dict):
        keys = ('assessed_at', 'engine_version', 'profile_fingerprint', 'content_fingerprint',
                'technical_score', 'relevance', 'eligibility', 'classification')
        columns = ','.join(keys)
        updates = ','.join(f'{key}=excluded.{key}' for key in (*keys, 'assessment_json'))
        with self.connection:
            self.connection.execute(
                f'INSERT INTO assessments(opportunity_id,{columns},assessment_json) '
                f'VALUES ({",".join("?" for _ in range(len(keys)+2))}) '
                f'ON CONFLICT(opportunity_id) DO UPDATE SET {updates}',
                (opportunity_id, *(assessment[key] for key in keys), json.dumps(assessment)))

    def assessment(self, opportunity_id: int) -> dict | None:
        row = self.connection.execute('SELECT assessment_json FROM assessments WHERE opportunity_id=?',
                                      (opportunity_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_review(self, opportunity_id: int, state: str, notes: str, next_action: str):
        """Human decisions are independent of imported fields and assessments."""
        if state not in REVIEW_STATES:
            raise ValueError('Unknown review status')
        if len(notes) > 10000 or len(next_action) > 1000:
            raise ValueError('Notes must be <=10000 characters; next action <=1000')
        with self.connection:
            self.connection.execute('''INSERT INTO reviews(opportunity_id,state,notes,next_action)
                VALUES (?,?,?,?) ON CONFLICT(opportunity_id) DO UPDATE SET
                state=excluded.state,notes=excluded.notes,next_action=excluded.next_action''',
                (opportunity_id, state, notes, next_action))
