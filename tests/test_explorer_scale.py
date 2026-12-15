"""Compare query semantics with the pre-optimization implementation."""
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from procurement_guru.db import Database
from procurement_guru.explorer import Explorer, parse_filters, SORTS, STATUS, RELEVANCE, ELIGIBILITY
from procurement_guru.profile import load_profile


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


ROOT = Path(__file__).resolve().parents[1]
BASELINE = module('baseline_explorer', ROOT / 'tests/fixtures/explorer_baseline.py')
WORKLOAD = module('synthetic_workload', ROOT / 'scripts/representative-workload.py')


@pytest.fixture(scope='module')
def population(tmp_path_factory):
    path = tmp_path_factory.mktemp('explorer') / 'synthetic.sqlite3'
    WORKLOAD.seed(path, 140)
    return path


def test_reference_semantics(population):
    now, profile = datetime.now(timezone.utc), load_profile()
    cases = [{}, {'page': '999', 'per_page': '13'}, {'source': 'absent'},
             {'source': 'fixture', 'agency': 'Agency 01', 'search': 'Python'},
             {'search': "%_' OR 1=1"}, {'review': 'new'}, {'min_score': '0'},
             {'type': 'award'}, {'type': 'RFI'}, {'evidence': 'sparse'},
             {'investigation': 'scope_check'}, {'service': 'data_engineering'},
             {'freshness': 'stale'}, {'freshness': 'current'}, {'freshness': 'unassessed'},
             {'published_after': now.date().isoformat()},
             {'published_before': now.date().isoformat()},
             {'imported_after': now.date().isoformat()},
             {'deadline_after': now.date().isoformat()},
             {'deadline_before': now.date().isoformat()}, {'actionability': 'bid'}]
    cases += [{'sort': value, 'page': '2', 'per_page': '7'} for value in SORTS]
    cases += [{'status': value, 'sort': 'deadline'} for value in STATUS]
    cases += [{'relevance': value} for value in RELEVANCE]
    cases += [{'eligibility': value} for value in ELIGIBILITY]
    with Database(str(population)) as old_db, Database(str(population)) as new_db:
        for shortlist in (False, True):
            for case in cases + [{'selection': 'partner'}]:
                for complete in (False, True):
                    f = parse_filters(case)
                    before = BASELINE.Explorer(old_db, profile, now).query(f, shortlist=shortlist, complete=complete)
                    after = Explorer(new_db, profile, now).query(f, shortlist=shortlist, complete=complete)
                    assert after == before, (case, shortlist, complete)
        assert Explorer(new_db, profile, now).metrics() == BASELINE.Explorer(old_db, profile, now).metrics()
        assert new_db.connection.total_changes == 0
        assert new_db.connection.execute('PRAGMA user_version').fetchone()[0] == 3


def test_request_reuse_and_stored_predicates(population):
    with Database(str(population)) as db:
        explorer = Explorer(db, load_profile())
        original, seen = explorer.describe, []
        def describe(row, a):
            seen.append(row['id'])
            return original(row, a)
        explorer.describe = describe
        explorer.query(parse_filters({'source': 'fixture', 'agency': 'Agency 01'}))
        assert len(seen) == 7
        assert len(set(seen)) == len(seen)
        explorer.metrics()
        assert len(seen) == 140
        explorer.query(parse_filters({'status': 'upcoming'}))
        explorer.query(parse_filters({}), shortlist=True)
        assert len(seen) == 140
        assert db.connection.total_changes == 0
        assert len(''.join(explorer._views.values())) < 140 * 1000


def test_request_cache_invalidates_on_local_and_external_change(population):
    now, profile = datetime.now(timezone.utc), load_profile()
    with Database(str(population)) as db:
        e = Explorer(db, profile, now)
        e.metrics()
        db.save_review(1, 'pursue', 'updated', 'inspect')
        result = e.query(parse_filters({'review': 'pursue'}))
        assert result['rows'][0]['notes'] == 'updated'
        with sqlite3.connect(population) as other:
            other.execute("UPDATE assessments SET engine_version='old', assessment_json=json_set(assessment_json,'$.engine_version','old') WHERE opportunity_id=2")
        result = e.query(parse_filters({'freshness': 'stale'}), complete=True)
        assert 2 in {r['id'] for r in result['rows']}
        tomorrow = Explorer(db, profile, now + timedelta(days=1))
        assert tomorrow.query(parse_filters({'freshness': 'current'}))['total'] == 0


def test_readonly_database(population):
    connection = sqlite3.connect(population.as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    try:
        assert Explorer(SimpleNamespace(connection=connection), load_profile()).query(parse_filters({}))['total'] == 140
        assert connection.total_changes == 0
    finally:
        connection.close()


@pytest.mark.parametrize('fail', [False, True])
def test_savepoint_preserves_caller_transaction(population, fail, monkeypatch):
    with Database(str(population)) as db:
        db.connection.execute('BEGIN')
        db.connection.execute("UPDATE reviews SET notes='uncommitted owner edit' WHERE opportunity_id=1")
        explorer = Explorer(db, load_profile())
        if fail:
            def broken(*args):
                raise ValueError('malformed imported field')
            monkeypatch.setattr(explorer, 'describe', broken)
            with pytest.raises(sqlite3.OperationalError):
                explorer.query(parse_filters({}))
        else:
            explorer.query(parse_filters({}))
        assert db.connection.in_transaction
        assert db.connection.execute('SELECT notes FROM reviews WHERE opportunity_id=1').fetchone()[0] == 'uncommitted owner edit'
        db.connection.rollback()
        assert db.connection.execute('SELECT notes FROM reviews WHERE opportunity_id=1').fetchone()[0] != 'uncommitted owner edit'
        assert not db.connection.in_transaction


def test_concurrent_commit_cannot_split_derivation_and_page(tmp_path, monkeypatch):
    from procurement_guru.normalize import normalize_record
    path = tmp_path / 'concurrent.sqlite3'
    WORKLOAD.seed(path, 20)
    with Database(str(path)) as db:
        db.connection.execute('PRAGMA journal_mode=WAL')
        explorer = Explorer(db, load_profile())
        original = explorer._ensure_views
        inserted = []
        def concurrent_commit(*args, **kwargs):
            original(*args, **kwargs)
            if not inserted:
                with Database(str(path)) as writer:
                    writer.upsert(normalize_record(dict(source_record_id='extra', title='New concurrent RFP'),
                                                   'fixture', datetime.now(timezone.utc).isoformat()))
                inserted.append(True)
        monkeypatch.setattr(explorer, '_ensure_views', concurrent_commit)
        assert explorer.query(parse_filters({}))['total'] == 20
        assert explorer.query(parse_filters({}))['total'] == 21
