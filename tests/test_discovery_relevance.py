"""Milestone 7.1: service evidence, uncertainty and independent eligibility."""
from datetime import timedelta
import json

import pytest

from procurement_guru.assessment import assess, stale, MANUAL, DISQUALIFIED
from procurement_guru.db import Database
from procurement_guru.explorer import Explorer, parse_filters
from procurement_guru.models import Opportunity
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report
from test_assessment import NOW, notice, reviewed_profile


@pytest.mark.parametrize('title', ['Data analytics and services', 'Statistical modeling',
    'Systems integration', 'Application support', 'Software development', 'Database administration',
    'Workflow automation', 'Application modernization'])
def test_single_explicit_service_is_high_relevance(title):
    a = assess(notice(title=title, description=''), load_profile(), NOW)
    assert a['technical_score'] == 65
    assert a['relevance'] == 'HIGH RELEVANCE'
    assert a['evidence_completeness'] == 'sparse'
    assert a['investigation_priority'] == 'scope_check'
    assert a['eligibility'] == MANUAL and a['bid_no_bid_score'] is None


def test_nested_synonyms_do_not_inflate_service_score():
    a = assess(notice(title='Data analytics ' * 10, description=''), load_profile(), NOW)
    assert a['technical_score'] == 65
    assert a['positive_matches'][0]['terms'] == ['data analytics']


def federal(title, naics='541512', psc='DA01'):
    row = notice(title=title, description='')
    row['source'] = 'sam'
    row['source_payload'] = json.dumps({'type': 'Solicitation', 'active': 'Yes',
                                      'naicsCode': naics, 'classificationCode': psc})
    return row


def test_codes_support_service_but_never_establish_alignment():
    p = load_profile()
    vague = assess(federal('Unspecified services'), p, NOW)
    assert vague['technical_score'] == vague['code_support'] == 0
    assert vague['relevance'] == 'INSUFFICIENT INFORMATION'
    assert len(vague['code_evidence']) == 2
    assert vague['investigation_priority'] == 'metadata_check'
    explicit = assess(federal('Data analytics'), p, NOW)
    assert explicit['technical_score'] == 75 and explicit['code_support'] == 10
    assert explicit['eligibility'] == MANUAL
    unrelated = assess(federal('Data analytics', '999999', 'ZZZZ'), p, NOW)
    assert unrelated['technical_score'] == 65 and unrelated['code_support'] == 0


def test_codes_are_structured_evidence_only():
    row = notice(title='541512 DA01 software', description='')
    row['source_payload'] = json.dumps({'naicsCode': '541512', 'classificationCode': 'DA01'})
    a = assess(row, load_profile(), NOW)
    assert a['technical_score'] == 0 and not a['code_evidence']
    assert a['investigation_priority'] == 'metadata_check'


def test_forecasting_is_investigable_without_proving_analytics():
    a = assess(notice(title='BCR Flood Forecasting', description='This Request for Proposal is in PASSPort.'), load_profile(), NOW)
    assert a['technical_score'] == 35
    assert a['evidence_completeness'] == 'sparse'
    assert a['investigation_priority'] == 'scope_check'
    assert a['eligibility'] == MANUAL
    assert assess(notice(title='Catch Basins Modernization', description='Install catch basins'), load_profile(), NOW)['technical_score'] == 0


@pytest.mark.parametrize('title', ['Adobe Enterprise License Renewal',
    'Siemens NX Software Maintenance Renewal', 'Power BI licenses',
    'Data analytics software subscription', 'SQL server hardware procurement',
    'Brand Name NetApp Storage Hardware and Software Maintenance Award Notice'])
def test_commercial_products_remain_low_priority(title):
    a = assess(federal(title), load_profile(), NOW)
    assert a['technical_score'] <= 25
    assert a['investigation_priority'] == 'routine'
    assert a['commercial_matches']
    assert a['eligibility'] == MANUAL  # commercial context is not a legal disqualification


def test_mixed_license_and_custom_services_keep_visible_service_evidence():
    a = assess(federal('Power BI licenses and data integration implementation services'), load_profile(), NOW)
    assert a['technical_score'] >= 60
    assert a['commercial_matches'] and a['negative_penalty'] > 0
    assert a['commercial_score_reduction'] == 0
    assert a['eligibility'] == MANUAL


def test_sparse_ambiguous_is_not_demonstrated_irrelevance():
    p = load_profile()
    vague = assess(notice(title='Technology consulting', description=''), p, NOW)
    assert vague['technical_score'] == 0
    assert vague['relevance'] == 'INSUFFICIENT INFORMATION'
    assert vague['investigation_priority'] == 'metadata_check'
    detailed = assess(notice(title='Office furniture', description='Supply desks and chairs.'), p, NOW)
    assert detailed['relevance'] == 'IRRELEVANT'
    assert detailed['evidence_completeness'] == 'scope_text_present'
    hardware = assess(notice(title='Hardware-only procurement', description=''), p, NOW)
    assert hardware['relevance'] == 'IRRELEVANT'


def test_strong_service_does_not_override_verified_eligibility():
    row = notice(title='Data analytics', description='')
    a = assess(row, reviewed_profile(row, 'not_met'), NOW)
    assert a['technical_score'] >= 65 and a['eligibility'] == DISQUALIFIED


def test_sparse_explorer_filters_and_report_do_not_promote_awards_or_stale():
    p = load_profile()
    with Database(':memory:') as db:
        for i, changes in enumerate([{}, {'opportunity_type': 'award'},
                                    {'due_at': '2020-01-01T00:00:00+00:00'}, {'title': 'Data analytics'}], 1):
            row = federal('Mission planning software tool')
            row.update(source_record_id=str(i), identity_key=str(i), **changes)
            payload = json.loads(row['source_payload'])
            payload['type'] = 'Award Notice' if i == 2 else 'Solicitation'
            row['source_payload'] = json.dumps(payload)
            db.upsert(Opportunity(**row))
            db.save_assessment(i, assess(db.get(i), p, NOW))
        explorer = Explorer(db, p, NOW)
        f = parse_filters({'evidence': 'sparse', 'investigation': 'scope_check', 'status': 'active'})
        assert {r['id'] for r in explorer.query(f)['rows']} == {1, 4}
        report = render_report(db, p, now=NOW)
        queue = report.split('## Sparse evidence: investigate scope')[1].split('## Upcoming deadlines')[0]
        assert '(ID 1)' in queue and '(ID 2)' not in queue and '(ID 3)' not in queue
        assert 'classificationCode=DA01' in queue and 'not qualified leads' in report
        assert not Explorer(db, p, NOW + timedelta(days=1)).query(f)['rows']
        assert '(ID 1)' not in render_report(db, p, now=NOW + timedelta(days=1))


@pytest.mark.parametrize('filters', [{'evidence': 'complete'}, {'investigation': 'qualified'}])
def test_discovery_filter_validation(filters):
    with pytest.raises(ValueError):
        parse_filters(filters)


def test_engine_upgrade_refreshes_once_and_preserves_reviews(tmp_path):
    from procurement_guru.operations import assess_pending
    row, p = notice(), load_profile()
    with Database(str(tmp_path / 'evaluation.sqlite3')) as db:
        db.upsert(Opportunity(**row))
        db.save_review(1, 'pursue', 'Keep my evidence', 'Manual check')
        old = assess(row, p)
        old['engine_version'] = '3.1'
        db.save_assessment(1, old)
        assert stale(old, db.get(1), p)
        assert assess_pending(db, p)['reassessed'] == 1
        refreshed = db.assessment(1)
        assert assess_pending(db, p)['unchanged'] == 1
        assert db.assessment(1) == refreshed
        assert db.get(1)['notes'] == 'Keep my evidence'
        assert db.get(1)['review_state'] == 'pursue'


@pytest.mark.parametrize('change', ['code_cap = 11', 'code_weight = 6', 'commercial_cap = 60'])
def test_support_configuration_bounds(tmp_path, change):
    from importlib.resources import files
    path = tmp_path / 'profile.toml'
    key = change.split(' = ')[0]
    text = files('procurement_guru').joinpath('default_profile.toml').read_text()
    import re
    path.write_text(re.sub(r'^' + key + r' = .*$', change, text, flags=re.MULTILINE))
    with pytest.raises(ValueError):
        load_profile(str(path))


def test_cli_scope_discovery_and_limits(tmp_path, capsys):
    from procurement_guru.cli import main
    path = str(tmp_path / 'discovery.sqlite3')
    with Database(path) as db:
        row = federal('Mission planning software tool')
        row['due_at'] = '2099-12-28T17:00:00+00:00'
        db.upsert(Opportunity(**row))
    assert main(['--db', path, 'assess']) == 0
    capsys.readouterr()
    assert main(['--db', path, 'list', '--evidence', 'sparse', '--investigation', 'scope_check', '--limit', '1']) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]['technical_score'] == 0
    assert rows[0]['investigation_priority'] == 'scope_check'
    assert main(['--db', path, 'list', '--min-score', '40']) == 0
    assert json.loads(capsys.readouterr().out) == []
