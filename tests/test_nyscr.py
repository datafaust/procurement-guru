"""Offline email contract tests. Synthetic layouts do not validate NYSCR delivery."""
from dataclasses import asdict
from datetime import datetime, timezone
from email.message import EmailMessage
import json
from pathlib import Path
import re

import pytest

from procurement_guru.assessment import assess, MANUAL, DISQUALIFIED
from procurement_guru.cli import main
from procurement_guru.config import NYSCRSettings, load_settings
from procurement_guru.connectors.local_email import decode_email, MAX_EMAIL_BYTES
from procurement_guru.connectors.nyscr import NYSCRConnector, parse_alert, official_url
from procurement_guru.db import Database, SCHEMA_VERSION
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.profile import load_profile
from procurement_guru.report import render_report

FIXTURE = Path(__file__).parent / 'fixtures/nyscr_sample.eml'
NOW = datetime(2026, 11, 25, 18, tzinfo=timezone.utc)


def connector(path=FIXTURE, **kwargs):
    return NYSCRConnector(NYSCRSettings(**kwargs), path)


def rows():
    return parse_alert(decode_email(FIXTURE))


def test_metadata_mapping_dates_and_conservative_status():
    c = connector()
    first = c.normalize(rows()[0], NOW.isoformat())
    assert first.source_record_id == '9000001' and first.identity_key == 'id:9000001'
    assert first.agency == 'Synthetic NY Agency' and first.solicitation_id == 'DEMO-1'
    assert first.published_at == '2026-11-25' and first.published_text == '11/25/2026'
    assert first.due_at == '2099-01-10' and first.due_text == '01/10/2099'
    assert first.due_precision == 'date' and first.source_timezone == 'America/New_York'
    assert 'Insurance required' in first.description
    payload = json.loads(first.source_payload)
    assert payload['category'] == 'Information Technology' and payload['email_sha256']
    assert 'fixture@example.invalid' not in first.source_payload
    assert status(asdict(first), NOW) == ('unknown', 'unknown')
    assert c.metadata['live_validation'].startswith('unverified')


def test_repeated_import_changed_payload_preserves_human_and_assessment(tmp_path):
    with Database(':memory:') as db:
        assert ingest(db, connector())['inserted'] == 3
        db.save_review(1, 'shortlisted', 'human decision', 'Read primary notice')
        db.save_assessment(1, assess(db.get(1), load_profile(), NOW))
        old = db.assessment(1)
        assert ingest(db, connector())['unchanged'] == 3
        changed = tmp_path / 'changed.eml'
        changed.write_text(FIXTURE.read_text().replace('01/10/2099', '01/11/2099'))
        assert ingest(db, connector(changed))['updated'] == 3  # envelope hash changes
        assert db.stats()['opportunities'] == 3
        assert db.get(1)['notes'] == 'human decision'
        assert db.get(1)['review_state'] == 'shortlisted' and db.assessment(1) == old
        assert db.connection.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION == 3


@pytest.mark.parametrize('due', [None, '02/30/2026', 'tomorrow', '12/01/26', 'TBD'])
def test_missing_or_invalid_dates_unknown(due):
    record = {**rows()[0], 'due_at':due}
    row = connector().normalize(record, NOW.isoformat())
    assert row.due_at is None
    assert status(asdict(row), NOW)[0] == 'unknown'


@pytest.mark.parametrize('due,expected,precision', [
    ('2099-01-10T15:00:00-05:00','2099-01-10T15:00:00-05:00','datetime'),
    ('2099-07-10T15:00:00','2099-07-10T15:00:00-04:00','datetime'),
    ('2026-11-01T01:30:00',None,'unknown'),
    ('2026-03-08T02:30:00',None,'unknown'),
    ('11/25/2026','2026-11-25','date'),
])
def test_date_precision_and_dst(due,expected,precision):
    row=connector().normalize({**rows()[0],'due_at':due},NOW.isoformat())
    assert row.due_at==expected and row.due_precision==precision
    if precision=='date': assert status(asdict(row),NOW)[0]=='unknown'


def test_award_admin_closed_and_eligibility_evidence():
    c = connector()
    for raw, kind in zip(rows()[1:], ['administrative','award']):
        row = asdict(c.normalize(raw, NOW.isoformat()))
        a = assess(row, load_profile(), NOW)
        assert a['classification'] == kind and a['actionability'] != 'bid'
    raw = {**rows()[0], 'status':'Cancelled'}
    a = assess(asdict(c.normalize(raw, NOW.isoformat())), load_profile(), NOW)
    assert a['status'] == 'closed' and a['eligibility'] == DISQUALIFIED
    a = assess(asdict(c.normalize(rows()[0], NOW.isoformat())), load_profile(), NOW)
    assert a['eligibility'] == MANUAL and a['technical_score'] > 0
    assert any('Insurance required' in e['evidence'] for e in a['eligibility_evidence'])
    expired = asdict(c.normalize({**rows()[0], 'due_at':'01/01/2020'}, NOW.isoformat()))
    assert status(expired, NOW)[0] == 'closed'


@pytest.mark.parametrize('url', ['https://evil.example/Ads/Details?id=1', 'javascript:alert(1)',
    'https://nyscr.ny.gov.evil.example/Ads/Details?id=1', 'https://www.nyscr.ny.gov/Ads/Search',
    'https://user@www.nyscr.ny.gov/Ads/Details?id=1', 'https://www.nyscr.ny.gov/Ads/Details?token=secret'])
def test_only_supplied_official_notice_links(url):
    assert official_url(url) is None
    with pytest.raises(ValueError):
        connector().normalize({**rows()[0], 'notice_url':url}, NOW.isoformat())


@pytest.mark.parametrize('change', [{'source_record_id':'wrong'}, {'title':''}, {'notice_url':None}, {'_invalid':True}])
def test_invalid_records_rejected(change):
    with pytest.raises(ValueError):
        connector().normalize({**rows()[0], **change}, NOW.isoformat())


def test_mime_html_encoding_and_attachments(tmp_path):
    message = EmailMessage()
    message['Subject'] = 'Not used as an opportunity title'
    html = '<html><head><style>hidden</style></head><body><script>bad()</script>'
    for key,value in rows()[0].items():
        if key.startswith('email_'):
            continue
        labels = {'source_record_id':'CR#', 'published_at':'Issue date', 'due_at':'Due date',
                  'notice_url':'URL', 'solicitation_id':'Contract #', 'procurement_type':'Procurement type',
                  'ad_type':'Ad type', 'eligibility_requirements':'Eligibility requirements'}
        label = labels.get(key,key.title())
        content = f'<a href="{value}">View ad</a>' if key == 'notice_url' else value
        html += f'<tr><td>{label}:</td><td>{content}</td></tr>'
    message.set_content(html+'</body></html>', subtype='html', cte='quoted-printable')
    message.add_attachment(b'private attachment', maintype='application',subtype='octet-stream',filename='ignored.bin')
    path=tmp_path/'html.eml'; path.write_bytes(message.as_bytes())
    decoded=decode_email(path)
    assert 'bad()' not in decoded['text'] and 'private attachment' not in decoded['text']
    # Link captions are not field values: explicit URL field may contain an anchor caption.
    parsed = parse_alert(decoded)
    assert parsed[0]['title'] == rows()[0]['title']
    assert 'https://www.nyscr.ny.gov' in parsed[0]['notice_url']
    result=ingest(None,connector(path),dry_run=True)
    assert result['status']=='success' and result['rejected']==0


def test_plain_preferred_and_email_date_not_publication(tmp_path):
    message=EmailMessage(); message['Date']='Wed, 25 Nov 2026 09:00:00 -0500'
    message.set_content('CR#: 9000001\nTitle: Synthetic Python\nURL: https://www.nyscr.ny.gov/Ads/Details?id=9000001')
    message.add_alternative('<p>Not parsed</p>',subtype='html')
    path=tmp_path/'plain.eml';path.write_bytes(message.as_bytes())
    row=connector(path).normalize(list(connector(path).records())[0],NOW.isoformat())
    assert row.published_at is None and row.due_at is None
    assert json.loads(row.source_payload)['email_sent_at'].startswith('2026-11-25')


def test_unsupported_message_partial_continues_and_limits(tmp_path):
    (tmp_path/'a.eml').write_text('Subject: Unsupported\n\nNo recognized solicitation fields')
    (tmp_path/'b.eml').write_bytes(FIXTURE.read_bytes())
    with Database(':memory:') as db:
        result=ingest(db,connector(tmp_path))
        assert result['status']=='partial' and result['inserted']==3 and result['rejected']==1
        before=db.stats()
        assert ingest(None,connector(tmp_path),dry_run=True)['inserted']==0
        assert db.stats()==before
    c=connector(limit=1)
    assert len(list(c.records()))==1 and c.metadata['limit_reached']
    assert not c.metadata['complete_window'] and not c.metadata.get('local_batch_complete')


def test_duplicate_emails_and_newest_snapshot_selected(tmp_path):
    (tmp_path/'a.eml').write_bytes(FIXTURE.read_bytes())
    (tmp_path/'b.eml').write_bytes(FIXTURE.read_bytes())
    (tmp_path/'c.eml').write_text(FIXTURE.read_text().replace('25 Nov 2026','26 Nov 2026').replace('01/10/2099','01/11/2099'))
    with Database(':memory:') as db:
        c=connector(tmp_path)
        assert ingest(db,c)['inserted']==3 and c.metadata['duplicates_skipped']==6
        assert db.get(1)['due_at']=='2099-01-11'
        assert ingest(db,connector(tmp_path))['unchanged']==3
        assert db.stats()['observations']==3


def test_conflicting_equal_date_rejected(tmp_path):
    (tmp_path/'a.eml').write_bytes(FIXTURE.read_bytes())
    (tmp_path/'b.eml').write_text(FIXTURE.read_text().replace('01/10/2099','01/11/2099'))
    result=ingest(None,connector(tmp_path),dry_run=True)
    assert result['rejected']==3 and result['status']=='partial'


def test_repeated_fields_and_split_line_values(tmp_path):
    path=tmp_path/'split.eml'
    path.write_text(FIXTURE.read_text().replace('CR#: 9000001','CR#:\n9000001').replace('Due date: 01/10/2099','Due date:\n01/10/2099'))
    assert ingest(None,connector(path),dry_run=True)['rejected']==0
    path.write_text(FIXTURE.read_text().replace('CR#: 9000001','CR#: 9000001\nDue date: 12/31/2099'))
    result=ingest(None,connector(path),dry_run=True)
    assert result['rejected']==1 and result['fetched']==3


def test_file_bounds_symlinks_and_empty_inbox(tmp_path):
    assert ingest(None,connector(tmp_path),dry_run=True)['status']=='failed'
    link=tmp_path/'linked.eml';link.symlink_to(FIXTURE.resolve())
    assert ingest(None,connector(link),dry_run=True)['status']=='failed'
    link.unlink()
    oversized=tmp_path/'oversized.eml';oversized.write_bytes(b'x'*(MAX_EMAIL_BYTES+1))
    assert ingest(None,connector(oversized),dry_run=True)['rejected']==1
    oversized.unlink()
    for i in range(201): (tmp_path/f'{i}.eml').touch()
    assert ingest(None,connector(tmp_path),dry_run=True)['status']=='failed'


def test_reports_and_cli(tmp_path,capsys):
    database=tmp_path/'cli.sqlite3'
    args=['--db',str(database),'ingest','--source','nyscr','--eml',str(FIXTURE)]
    assert main(args)==0
    assert json.loads(capsys.readouterr().out)['inserted']==3
    assert main(args)==0
    assert json.loads(capsys.readouterr().out)['unchanged']==3
    assert main(['--db',str(database),'assess','--source','nyscr'])==0
    capsys.readouterr()
    with Database(str(database)) as db:
        for source in (None,'nyscr'):
            report=render_report(db,load_profile(),source=source)
            assert 'NYSCR coverage: local email snapshots only' in report
            assert 'https://www.nyscr.ny.gov/Ads/Details?id=9000001' in report
    assert main(['ingest','--source','nyc','--eml',str(FIXTURE),'--dry-run'])==1
    assert main(['ingest','--source','nyscr','--eml',str(FIXTURE),'--days','1','--dry-run'])==1


def test_settings_and_missing_prerequisite(tmp_path):
    assert not load_settings(source='nyscr').enabled
    with pytest.raises(ValueError): NYSCRSettings(inbox_dir=True)
    c=NYSCRConnector(NYSCRSettings())
    assert ingest(None,c,dry_run=True)['status']=='failed'


def test_browser_ingest_assess_review_filters_refresh_and_reports(tmp_path):
    pytest.importorskip('flask')
    from procurement_guru.web import create_app
    from procurement_guru.config import Settings
    from procurement_guru.operations import Operations
    database=tmp_path/'browser.sqlite3'
    with Database(str(database)): pass
    config=tmp_path/'browser.toml'
    config.write_text(f'[nyc]\nenabled=false\n[sam]\nenabled=false\n[nyscr]\nenabled=true\ninbox_dir="{FIXTURE.resolve()}"\n[assessment]\nreport_dir="{tmp_path}/reports"\n')
    from dataclasses import replace
    app=create_app(replace(load_settings(str(config)),db=str(database)),config_path=str(config));app.testing=True
    client=app.test_client()
    def post(**values):
        response=client.get('/sources')
        token=re.search(rb'name="csrf" value="([^"]+)"',response.data)[1].decode()
        response=client.post('/operations',data=dict(csrf=token,**values))
        assert response.status_code==303
        app.extensions['operations'].thread.join(10)
        assert not app.extensions['operations'].thread.is_alive()
        with Database(str(database)) as db: return Operations.history(db)[0]
    sources=client.get('/sources').data
    assert b'Local emails available' in sources and b'live email format unverified' in sources
    job=post(kind='refresh',source='nyscr')
    assert job['status']=='completed' and job['results']['sources']['nyscr']['inserted']==3
    assert job['results']['assessment']['assessed']==3
    assert b'3 results' in client.get('/opportunities?source=nyscr').data
    assert client.get('/?source=nyscr').status_code==200
    response=client.get('/opportunities/1');assert b'Synthetic Python SQL' in response.data
    assert b'NYSCR email metadata' in response.data and b'Information Technology' in response.data
    assert b'Original email SHA-256' in response.data
    csrf=re.search(rb'name="csrf" value="([^"]+)"',response.data)[1].decode()
    assert client.post('/opportunities/1',data=dict(csrf=csrf,state='shortlisted',notes='Keep me',next_action='Read notice')).status_code==303
    job=post(kind='refresh',source='all')
    assert job['results']['sources']['nyscr']['unchanged']==3
    assert job['results']['sources']['nyc']['status']=='skipped'
    assert b'Keep me' in client.get('/shortlist').data
    for source in ('all','nyscr'):
        job=post(kind='report',source=source)
        filename=job['results']['report']
        assert client.get('/reports/'+filename).status_code==200
        assert client.get('/reports/'+filename+'?download=1').status_code==200
    with Database(str(database)) as db:
        assert db.get(1)['notes']=='Keep me' and db.stats()['opportunities']==3
