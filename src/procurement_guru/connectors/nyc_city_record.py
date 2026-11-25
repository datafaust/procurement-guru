"""Verified NYC Open Data SODA 2 endpoint; bounded reads, no portal scraping."""
from dataclasses import asdict
from datetime import datetime
import json
import re
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from procurement_guru.connectors.socrata import SocrataConnector, SocrataDataset, fetch_json as socrata_fetch_json
from procurement_guru.config import Settings
from procurement_guru.models import Opportunity
from procurement_guru.normalize import clean, normalize_record, parse_date, safe_url

ENDPOINT = 'https://data.cityofnewyork.us/resource/dg92-zbpx.json'
DATASET_URL = 'https://data.cityofnewyork.us/City-Government/City-Record-Online/dg92-zbpx'


def fetch_json(url: str, settings: Settings, *, opener=urlopen, sleep=time.sleep):
    # Backward-compatible import/injection point; transport is shared.
    return socrata_fetch_json(url, settings, opener=opener, sleep=sleep, label='NYC')


def record_url(record_id: str) -> str:
    # request_id is numeric per the verified schema; no portal URL pattern assumed.
    return ENDPOINT + '?' + urlencode({'$where': f'request_id={record_id}'})


def classify(notice: str | None, selection: str | None) -> str:
    notice = (notice or '').casefold()
    selection = (selection or '').casefold()
    if notice == 'award':
        return 'award'
    # Selection methods alone do not make vendor lists/negotiation notices biddable.
    if notice != 'solicitation':
        return 'unknown'
    if 'request for information' in selection:
        return 'RFI'
    if 'sources sought' in selection:
        return 'sources_sought'
    if 'request for qualifications' in selection:
        return 'RFQ'
    if 'small purchase' in selection:
        return 'small_purchase'
    if 'proposal' in selection:
        return 'RFP'
    if 'bid' in selection:
        return 'bid'
    return 'unknown'


NYC_DATASET = SocrataDataset(
    name='nyc', domain='data.cityofnewyork.us', dataset_id='dg92-zbpx',
    id_field='request_id', published_field='start_date', query_filter="section_name='Procurement'",
    order='start_date DESC,request_id DESC,:id DESC', enabled_by_default=True, validated_on='2026-11-25',
    limitations='Publication lookbacks can miss amendments; capped imports are incomplete. Floating times assume NYC timezone; record links may lack packages.')


class NYCConnector(SocrataConnector):
    name = 'nyc'

    def __init__(self, settings: Settings, *, fetch=fetch_json, sleep=time.sleep, now=None):
        super().__init__(settings, NYC_DATASET, fetch=fetch, sleep=sleep, now=now)

    def normalize(self, record: object, retrieved_at: str) -> Opportunity:
        if not isinstance(record, dict):
            raise ValueError('record must be an object')
        if clean(record.get('section_name')) != 'Procurement':
            raise ValueError('not a Procurement notice')
        record_id = clean(record.get('request_id')) or ''
        if record_id and not re.fullmatch(r'\d+', record_id):
            raise ValueError('invalid numeric request_id')
        original_url = safe_url(record.get('document_links'))
        url = original_url or (record_url(record_id) if record_id else None)
        description = '\n'.join(value for field in (
            'additional_description_1', 'additional_description_2', 'additional_description_3',
            'other_info_1', 'other_info_2', 'other_info_3') if (value := clean(record.get(field))))
        # Reuse canonical primitives, retaining NYC's original payload below.
        canonical = {
            'source_record_id': record_id,
            'title': record.get('short_title'), 'agency': record.get('agency_name'),
            'notice_url': url, 'solicitation_id': record.get('pin'),
            'description': description,
            'opportunity_type': classify(clean(record.get('type_of_notice_description')),
                                         clean(record.get('selection_method_description'))),
            'published_at': record.get('start_date'), 'due_at': record.get('due_date'),
        }
        result = normalize_record(canonical, self.name, retrieved_at)
        values = asdict(result)
        published, _, pub_warning = parse_date(result.published_text, date_only=True)
        due_text = result.due_text
        # A floating midnight may be a date placeholder; never invent a midnight cutoff.
        midnight = bool(due_text and re.fullmatch(r'\d{4}-\d{2}-\d{2}T00:00:00(?:\.0+)?', due_text))
        due, precision, due_warning = parse_date(due_text, date_only=midnight)
        warnings = json.loads(result.warnings)
        if pub_warning and pub_warning not in warnings:
            warnings.append(pub_warning)
        if due_warning and due_warning not in warnings:
            warnings.append(due_warning)
        if not original_url:
            warnings.append('CROL document URL not stated; notice_url is official API record when ID available')
        if midnight:
            warnings.append('midnight deadline treated as date-only; confirm exact time in notice')
        if due_text and due and precision == 'datetime' and datetime.fromisoformat(due_text).tzinfo is None:
            warnings.append('deadline timezone assumed America/New_York; confirm in notice')
        values.update(published_at=published, due_at=due, due_precision=precision,
                      source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False),
                      warnings=json.dumps(warnings))
        return Opportunity(**values)
