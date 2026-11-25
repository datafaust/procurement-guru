"""Offline assessment behavior and migration safety, using synthetic notices."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from importlib.resources import files
import json
import sqlite3

import pytest

from procurement_guru.assessment import (assess, classify, stale, content_fingerprint,
                                        ELIGIBLE, MANUAL, DISQUALIFIED)
from procurement_guru.cli import main
from procurement_guru.db import Database, SCHEMA
from procurement_guru.normalize import normalize_record
from procurement_guru.profile import Profile, load_profile
from procurement_guru.report import render_report

NOW = datetime(2026, 11, 25, 17, tzinfo=timezone.utc)


def notice(**changes):
    raw = dict(source_record_id='test', title='Python development and SQL dashboards',
               description='Build scoped data pipelines and API integration.',
               agency='Example agency', notice_url='https://example.org/notice',
               due_at='2026-12-28T17:00:00-05:00', opportunity_type='RFP')
    raw.update(changes)
    return asdict(normalize_record(raw, 'fixture', NOW.isoformat()))


def reviewed_profile(row, qualification='unknown', complete=True, timing='proposal', nonwaivable=True):
    p = load_profile()
    data = deepcopy(p.data)
    data['qualifications'] = {'certification': qualification}
    data['notice_reviews'] = {'fixture:test': {
        'complete': complete, 'content_fingerprint': content_fingerprint(row),
        'evidence': 'Human reviewed complete synthetic solicitation requirements',
        'requirements': [{'qualification': 'certification', 'timing': timing,
                          'nonwaivable': nonwaivable, 'evidence': 'Synthetic section 2: certification required'}]}}
    return Profile(data, 'test-profile')


def test_default_profile_and_fingerprint(tmp_path):
    p = load_profile()
    assert p.data['qualifications'] == {}
    assert p.data['business']['company_past_performance'] == []
    path = tmp_path / 'p.toml'
    text = files('procurement_guru').joinpath('default_profile.toml').read_text()
    path.write_text(text + '\n# comment\n')
    assert load_profile(str(path)).fingerprint == p.fingerprint
    path.write_text(text.replace('weight = 35', 'weight = 30'))
    assert load_profile(str(path)).fingerprint != p.fingerprint


@pytest.mark.parametrize('before,after', [('high = 65', 'high = 10'), ('weight = 35', 'weight = -1'),
                                        ('team_size = 1', 'team_size = "one"'),
                                        ('terms = ["workflow automation", "process automation", "robotic process automation"]', 'terms = [""]')])
def test_invalid_profile(tmp_path, before, after):
    path = tmp_path / 'p.toml'
    path.write_text(files('procurement_guru').joinpath('default_profile.toml').read_text().replace(before, after))
    with pytest.raises(ValueError):
        load_profile(str(path))


@pytest.mark.parametrize('text,score', [('repair mail road', 0), ('NoSQL and carpet', 0),
                                      ('PYTHON', 35), ('API-integration', 65), ('R Shiny', 35),
                                      ('R development', 35)])
def test_boundaries_phrases_case(text, score):
    a = assess(notice(title=text, description=''), load_profile(), NOW)
    assert a['technical_score'] == score


def test_weights_repetition_and_negative_components():
    p = load_profile()
    a = assess(notice(title='Python SQL', description=''), p, NOW)
    assert a['technical_score'] == 70
    assert assess(notice(title='Python ' * 100, description=''), p, NOW)['technical_score'] == 35
    mixed = assess(notice(title='Python SQL HVAC plumbing construction', description=''), p, NOW)
    assert mixed['technical_score'] == 50
    assert mixed['positive_matches'] and mixed['negative_matches']
    weak = assess(notice(title='Python HVAC plumbing construction', description=''), p, NOW)
    assert weak['technical_score'] == 18  # 35 minus a penalty capped at 17.5
    assert a['bid_no_bid_score'] is None
    assert all(v is None for k, v in a['criteria'].items() if k != 'technical')
    assert sum(a['future_weights'].values()) == pytest.approx(1)


@pytest.mark.parametrize('title,kind', [
    ('Request for Proposals for analytics', 'RFP'), ('Request for Quote', 'RFQ'),
    ('Request for Information', 'RFI'), ('Invitation for Bids', 'IFB'),
    ('Small purchase', 'small_purchase'), ('Sources sought', 'sources_sought'),
    ('Subcontracting opportunity', 'subcontract'), ('Amendment to RFP', 'amendment'),
    ('Correction: RFP', 'amendment'), ('Public hearing', 'administrative'), ('Unclear notice', 'unknown')])
def test_classification(title, kind):
    assert classify(notice(title=title, opportunity_type='unknown'))[0] == kind


def test_source_intent_overrides_title_and_method():
    row = notice(title='RFP software development')
    row['source_payload'] = json.dumps({'type_of_notice_description': 'Intent to Award',
                                        'selection_method_description': 'Request for Proposals'})
    assert classify(row)[0] == 'administrative'
    row['source_payload'] = json.dumps({'type_of_notice_description': 'Award'})
    assert classify(row)[0] == 'award'


@pytest.mark.parametrize('kind', ['award', 'amendment', 'administrative', 'RFI', 'sources_sought'])
def test_nonbiddable_never_bid(kind):
    a = assess(notice(opportunity_type=kind), load_profile(), NOW)
    assert a['actionability'] != 'bid'
    assert a['eligibility'] != ELIGIBLE


def test_missing_and_boilerplate():
    row = notice(title='Unclear', description='', due_at=None)
    a = assess(row, load_profile(), NOW)
    assert a['status'] == 'unknown'
    assert a['relevance'] == 'INSUFFICIENT INFORMATION'
    assert a['eligibility'] == MANUAL
    assert assess(notice(title='Flood forecasting', description='This Request for Proposal is released through PASSPort.'),
                  load_profile(), NOW)['evidence_completeness'] == 'sparse'


def test_unknown_no_detected_requirements_not_eligible():
    assert assess(notice(), load_profile(), NOW)['eligibility'] == MANUAL
    row = notice(description='No certification required. Clearance may be obtained before award.')
    a = assess(row, load_profile(), NOW)
    assert a['eligibility'] == MANUAL and not a['disqualifiers']
    assert a['eligibility_evidence'][0]['evidence']


@pytest.mark.parametrize('fact,timing,nonwaivable,expected', [
    ('unknown', 'proposal', True, MANUAL), ('not_met', 'proposal', True, DISQUALIFIED),
    ('not_met', 'award', True, MANUAL), ('not_met', 'proposal', False, MANUAL),
    ('met', 'proposal', True, ELIGIBLE)])
def test_verified_requirements(fact, timing, nonwaivable, expected):
    row = notice()
    a = assess(row, reviewed_profile(row, fact, timing=timing, nonwaivable=nonwaivable), NOW)
    assert a['eligibility'] == expected
    assert a['technical_score'] >= 65


def test_review_cannot_survive_changed_content():
    row = notice()
    p = reviewed_profile(row, 'met')
    assert assess(row, p, NOW)['eligibility'] == ELIGIBLE
    row['description'] += ' Amended requirements'
    assert assess(row, p, NOW)['eligibility'] == MANUAL


def test_expired_and_date_only():
    row = notice(due_at='2026-11-24')
    a = assess(row, load_profile(), NOW)
    assert a['eligibility'] == DISQUALIFIED and a['expired']
    a = assess(notice(due_at='2026-11-25'), load_profile(), NOW)
    assert a['status'] == 'unknown' and a['eligibility'] == MANUAL


def test_assessment_persistence_and_staleness():
    row, p = notice(), load_profile()
    with Database(':memory:') as db:
        from procurement_guru.models import Opportunity
        db.upsert(Opportunity(**row))
        a = assess(row, p, NOW)
        db.save_assessment(1, a)
        db.save_assessment(1, a)
        assert db.connection.execute('SELECT count(*) FROM assessments').fetchone()[0] == 1
        assert db.assessment(1) == a
        assert not stale(a, row, p, NOW)
        assert not stale(a, {**row, 'retrieved_at': 'later'}, p, NOW)
        assert stale(a, {**row, 'description': 'changed'}, p, NOW)
        assert stale(a, row, Profile(p.data, 'changed'), NOW)
        assert stale(a, row, p, NOW + timedelta(days=1))
        deadline = datetime.fromisoformat(row['due_at'])
        a = assess(row, p, deadline - timedelta(seconds=1))
        assert stale(a, row, p, deadline)


def test_migration_preserves_existing_evidence_and_reviews(tmp_path):
    path = str(tmp_path / 'v1.sqlite3')
    c = sqlite3.connect(path)
    c.executescript(SCHEMA + '\nPRAGMA user_version=1;')
    c.close()
    # Insert actual v1 rows before migration using direct SQL.
    row = notice()
    c = sqlite3.connect(path)
    values = {**row, 'first_seen_at': NOW.isoformat(), 'last_seen_at': NOW.isoformat()}
    c.execute(f'INSERT INTO opportunities({",".join(values)}) VALUES({",".join("?" for _ in values)})', tuple(values.values()))
    c.execute("INSERT INTO reviews VALUES(1,'pursue','keep human notes','inspect')")
    c.execute('INSERT INTO observations(opportunity_id,retrieved_at,source_payload) VALUES(1,?,?)',
              (row['retrieved_at'], row['source_payload']))
    c.commit(); c.close()
    with Database(path) as db:
        assert db.connection.execute('PRAGMA user_version').fetchone()[0] == 3
        assert db.get(1)['notes'] == 'keep human notes'
        assert db.stats()['observations'] == 1
        assert db.get(1)['source_payload'] == row['source_payload']
        db.save_assessment(1, assess(db.get(1), load_profile(), NOW))
    with Database(path) as db:
        assert db.assessment(1)


def test_report_sections_provenance_and_stale_omission():
    from procurement_guru.models import Opportunity
    p = load_profile()
    with Database(':memory:') as db:
        for i, changes in enumerate([{}, {'opportunity_type': 'award'}, {'due_at': '2020-01-01'}, {'due_at': None}], 1):
            row = notice(source_record_id=str(i), title=f'Python SQL {i}', **changes)
            db.upsert(Opportunity(**row))
            db.save_assessment(i, assess(row, p, NOW))
        report = render_report(db, p, now=NOW)
        active = report.split('## Potentially actionable solicitation leads')[1].split('## Needs review')[0]
        assert 'Python SQL 1' in active and 'Python SQL 2' not in active and 'Python SQL 3' not in active
        assert 'Python SQL 4' in report.split('## Needs review')[1].split('## Market')[0]
        assert 'Original source' in report and 'https://example.org/notice' in report
        assert 'REQUIRES MANUAL REVIEW' in report and 'budget not stated/validated' in report
        assert 'current assessed: 4' in report
        assert 'current assessed: 0' in render_report(db, p, now=NOW + timedelta(days=1))
        db.connection.execute("UPDATE reviews SET state='skip' WHERE opportunity_id=1")
        assert 'Python SQL 1' not in render_report(db, p, now=NOW)


def test_cli_assess_filter_explain_report(tmp_path, capsys):
    fixture = tmp_path / 'fixture.json'
    fixture.write_text(json.dumps([{'source_record_id': 'one', 'title': 'Python SQL dashboard',
                                  'agency': 'Example Agency', 'opportunity_type': 'RFP',
                                  'description': 'Scoped implementation', 'due_at': '2099-12-28',
                                  'notice_url': 'https://example.org/notice'}]))
    prefix = ['--db', str(tmp_path / 'db')]
    assert main(prefix + ['ingest', '--fixture', str(fixture)]) == 0
    capsys.readouterr()
    assert main(prefix + ['assess', '--source', 'fixture']) == 0
    assert json.loads(capsys.readouterr().out)['assessed'] == 1
    assert main(prefix + ['assess']) == 0
    assert json.loads(capsys.readouterr().out)['unchanged'] == 1
    assert main(prefix + ['list', '--min-score', '60', '--relevance', 'high', '--eligibility', 'review',
                          '--type', 'rfp', '--agency', 'example', '--deadline-after', '2099-01-01', '--sort', 'score']) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(prefix + ['list', '--deadline-before', '2020-01-01']) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(prefix + ['show', '1']) == 0
    assert json.loads(capsys.readouterr().out)['assessment']['positive_matches']
    assert main(prefix + ['report', '--output-dir', str(tmp_path / 'reports')]) == 0
    from pathlib import Path
    assert 'Technical relevance' in Path(json.loads(capsys.readouterr().out)['report']).read_text()
    with pytest.raises(SystemExit):
        main(prefix + ['list', '--min-score', '101'])


@pytest.mark.parametrize('qualification', ['mandatory_certification', 'security_clearance', 'geographic_restriction',
                                         'staffing_capacity', 'contract_vehicle', 'insurance'])
def test_requirement_families_require_verified_evidence(qualification):
    row = notice()
    p = reviewed_profile(row, 'not_met')
    review = p.data['notice_reviews']['fixture:test']
    review['requirements'][0]['qualification'] = qualification
    p.data['qualifications'][qualification] = 'not_met'
    assert assess(row, p, NOW)['eligibility'] == DISQUALIFIED
    del p.data['qualifications'][qualification]
    assert assess(row, p, NOW)['eligibility'] == MANUAL


def test_report_surfaces_failure_and_no_candidates():
    with Database(':memory:') as db:
        run = db.start_run('nyc', {'query_start': '2026-11-01', 'limit_reached': False})
        db.finish_run(run, dict(status='failed', fetched=0, inserted=0, updated=0, unchanged=0,
                               rejected=0, errors=['Transport failure']), {})
        report = render_report(db, load_profile(), now=NOW)
        assert 'failed' in report and 'Transport failure' in report
        assert 'No viable open solicitation candidates' in report


def test_stale_assessments_excluded_from_cli_ranking(tmp_path, capsys):
    from procurement_guru.models import Opportunity
    path = str(tmp_path / 'db')
    p, row = load_profile(), notice()
    with Database(path) as db:
        db.upsert(Opportunity(**row))
        db.save_assessment(1, assess(row, p, NOW))
        row['description'] = 'changed source scope'
        row['source_payload'] = '{"new": "payload"}'
        db.upsert(Opportunity(**row))
    assert main(['--db', path, 'list', '--min-score', '0', '--sort', 'score']) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(['--db', path, 'show', '1']) == 0
    assert json.loads(capsys.readouterr().out)['assessment_stale'] is True
    assert main(['--db', path, 'assess', '--force']) == 0
    assert json.loads(capsys.readouterr().out)['assessed'] == 1


def test_report_escapes_untrusted_markdown():
    from procurement_guru.models import Opportunity
    row = notice(title='<script>bad</script> Python [click](javascript:bad)')
    with Database(':memory:') as db:
        db.upsert(Opportunity(**row))
        db.save_assessment(1, assess(row, load_profile(), NOW))
        report = render_report(db, load_profile(), now=NOW)
        assert '<script>' not in report
        assert '[click](javascript:bad)' not in report


@pytest.mark.parametrize('extra', ['groups = [1]', 'qualifications = []', 'notice_reviews = [1]'])
def test_profile_invalid_table_shapes(tmp_path, extra):
    text = files('procurement_guru').joinpath('default_profile.toml').read_text()
    # A root-level declaration avoids TOML accidentally nesting it in a later table.
    path = tmp_path / 'invalid.toml'
    path.write_text(extra + '\n' + text)
    with pytest.raises(ValueError):
        load_profile(str(path))


def test_short_r_boundary_in_custom_rules():
    from procurement_guru.assessment import matches
    assert matches('R', 'R development')
    assert not matches('R', 'repair server')
    assert not matches('AI', 'mail')
