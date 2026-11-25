from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest
from procurement_guru.connectors.fixture import FixtureConnector
from procurement_guru.db import Database
from procurement_guru.models import status
from procurement_guru.normalize import parse_date
from procurement_guru.pipeline import ingest

FIXTURE = Path(__file__).parent / 'fixtures' / 'sample.json'
NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def notice(**changes):
    row = json.loads(FIXTURE.read_text())[0]
    row.update(changes)
    return FixtureConnector(str(FIXTURE)).normalize(row, NOW.isoformat())


def test_init_and_idempotency(tmp_path):
    with Database(str(tmp_path / 'test.sqlite3')) as db:
        assert db.stats()['opportunities'] == 0
        assert ingest(db, FixtureConnector(str(FIXTURE)))['inserted'] == 4
        assert ingest(db, FixtureConnector(str(FIXTURE)))['unchanged'] == 4
        assert db.stats()['opportunities'] == 4
        assert db.stats()['observations'] == 4
        assert len(db.stats()['recent_runs']) == 2


def test_update_preserves_review_and_history():
    with Database(':memory:') as db:
        first = notice()
        db.upsert(first)
        with db.connection:
            db.connection.execute("UPDATE reviews SET state='pursue',notes='human decision' WHERE opportunity_id=1")
        changed = replace(first, title='Amended title', source_payload='{"amended":true}')
        assert db.upsert(changed) == 'updated'
        row = db.get(1)
        assert row['title'] == 'Amended title'
        assert row['review_state'] == 'pursue'
        assert row['notes'] == 'human decision'
        assert db.stats()['observations'] == 2


@pytest.mark.parametrize(('due', 'expected'), [
    (None, 'unknown'), ('11/25/26', 'unknown'), ('nonsense', 'unknown'),
    ('2026-11-25', 'unknown'), ('2026-11-24', 'closed'), ('2026-11-26', 'open'),
    ('2026-11-25T11:00:00-05:00', 'closed'), ('2026-11-25T13:00:00-05:00', 'open'),
    ('20261125', 'unknown'), ('2026-W48-3', 'unknown'),
    ('2026-11-01T01:30:00', 'unknown'), ('2026-03-08T02:30:00', 'unknown'),
])
def test_dates(due, expected):
    assert status(asdict(notice(due_at=due)), NOW)[0] == expected


def test_date_precision_and_intelligence():
    assert parse_date('2026-11-26')[:2] == ('2026-11-26', 'date')
    assert status(asdict(notice(opportunity_type='award')), NOW) == ('closed', 'partner_intel')
    assert status(asdict(notice(opportunity_type='RFI')), NOW)[1] == 'monitor'
    assert status(asdict(notice(opportunity_type='unknown')), NOW)[1] == 'unknown'


def test_missing_and_bad_fields():
    minimal = FixtureConnector(str(FIXTURE)).normalize({'title': ' title '}, NOW.isoformat())
    assert minimal.title == 'title'
    assert minimal.source_record_id == ''
    assert status(asdict(minimal), NOW) == ('unknown', 'unknown')
    assert notice(notice_url='javascript:alert(1)').notice_url is None
    with pytest.raises(ValueError):
        notice(title=[])


def test_fallback_identity():
    first = notice(source_record_id=None)
    assert first.identity_key == notice(source_record_id=None).identity_key
    assert first.identity_key != notice(source_record_id=None, solicitation_id='different').identity_key


def test_malformed_record_isolation_and_dry_run(tmp_path):
    path = tmp_path / 'mixed.json'
    path.write_text(json.dumps([{}, None, {'title': 'valid'}]))
    with Database(':memory:') as db:
        result = ingest(db, FixtureConnector(str(path)))
        assert result['status'] == 'partial'
        assert result['rejected'] == 2
        assert result['inserted'] == 1
        assert db.stats()['recent_runs'][0]['rejected'] == 2
    assert ingest(None, FixtureConnector(str(FIXTURE)), dry_run=True)['fetched'] == 4


def test_bad_fixture_and_future_schema(tmp_path):
    with Database(':memory:') as db:
        result = ingest(db, FixtureConnector(str(tmp_path / 'missing')))
        assert result['status'] == 'failed'
        assert db.stats()['opportunities'] == 0
