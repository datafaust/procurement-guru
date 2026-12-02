"""Bounded Checkbook NYC registered expense contracts, never active bid leads."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import logging
import time
import xml.etree.ElementTree as ET
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from procurement_guru.connectors.base import ConnectorError, QuotaExhausted, UpstreamUnavailable, scope_dates
from procurement_guru.normalize import clean, normalize_record

logger = logging.getLogger(__name__)

ENDPOINT = 'https://www.checkbooknyc.com/api'
DOCUMENTATION = 'https://www.checkbooknyc.com/contract-api'
LIMITATIONS = ('Registered expense contracts only; bounded registration-date window can miss older ongoing work. '
    'Offset pages can drift. API vendor codes are filters, not documented response columns; exact-name groups '
    'are provisional identities. Contract ceilings and spending are distinct, not available subcontract budgets. '
    'Subcontract fields describe recorded arrangements, not invitations. Parent/child values are not additive.')


def text(value):
    value = clean(value)
    return None if value in {None, '', '-', 'N/A'} else value


def version(row):
    """Unknown amendment versions rank below published numeric versions."""
    try:
        return int(row.get('prime_contract_version', ''))
    except (ValueError, TypeError):
        return -1


def parse_response(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ConnectorError('Checkbook XML entities/DTD are not supported')
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ConnectorError('Checkbook returned invalid XML or access challenge') from exc
    if root.findtext('status/result') != 'success':
        raise ConnectorError('Checkbook API failure: ' + '; '.join(
            n.text or '' for n in root.findall('status/messages/message/description'))[:600])
    try:
        total = int(root.findtext('result_records/record_count'))
    except (TypeError, ValueError) as exc:
        raise ConnectorError('Checkbook missing record count') from exc
    rows = [{n.tag: n.text or '' for n in row} for row in root.findall('result_records/contract_transactions/transaction')]
    if total < 0 or (total and not rows):
        raise ConnectorError('Checkbook empty/inconsistent result; coverage unconfirmed')
    return total, rows


def fetch_xml(body, settings, *, opener=urlopen, sleep=time.sleep):
    for attempt in range(settings.retries + 1):
        delay = 2 ** attempt
        try:
            request = Request(ENDPOINT, data=body, headers={
                'Content-Type': 'application/xml', 'Accept': 'application/xml',
                'User-Agent': 'procurement-guru/0.1 (local discovery)'})
            with opener(request, timeout=settings.timeout) as response:
                data = response.read(20_000_001)
                if len(data) > 20_000_000:
                    raise ConnectorError('Checkbook response exceeds 20 MB; reduce page size')
                return parse_response(data)
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise UpstreamUnavailable(f'checkbook HTTP {exc.code} access denied; no bypass attempted') from None
            if exc.code == 429 and attempt == settings.retries:
                raise QuotaExhausted('Checkbook HTTP 429; retry allowance exhausted') from None
            if exc.code not in {429, 500, 502, 503, 504} or attempt == settings.retries:
                raise ConnectorError(f'Checkbook HTTP {exc.code}; earlier pages retained') from None
            limit_error = QuotaExhausted if exc.code == 429 else ConnectorError
            retry = exc.headers.get('Retry-After') if exc.headers else None
            if retry:
                from email.utils import parsedate_to_datetime
                try:
                    delay = max(delay, float(retry))
                except ValueError:
                    try:
                        delay = max(delay, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                    except (ValueError, TypeError, OverflowError):
                        raise limit_error('Checkbook invalid Retry-After; retry later') from None
                import math
                if not math.isfinite(delay) or delay > 60:
                    raise limit_error('Checkbook requests a long retry delay; retry later')
        except (URLError, TimeoutError, OSError) as exc:
            if attempt == settings.retries:
                raise ConnectorError(f'Checkbook transport failure ({type(exc).__name__})') from None
        logger.warning('Checkbook retry attempt=%s delay=%s', attempt + 1, delay)
        sleep(delay)


class CheckbookConnector:
    name = 'checkbook'

    def __init__(self, settings, *, fetch=fetch_xml, sleep=time.sleep, now=None):
        self.settings, self.fetch, self.sleep = settings, fetch, sleep
        today = (now or datetime.now(timezone.utc)).date()
        start, end = scope_dates(settings, today)
        self.since = settings.registration_after or start.isoformat()
        self.until = settings.registration_before or end.isoformat()
        if self.since > self.until:
            raise ValueError('Checkbook registration range is reversed')
        self.metadata = dict(access_method='official anonymous XML POST API', endpoint=ENDPOINT,
            documentation=DOCUMENTATION, schema_validated_on='2026-11-25',
            live_validation='successful 2026-11-25', query_start=self.since,
            query_end_inclusive=self.until, limit=settings.limit, next_offset=1,
            complete_window=False, limit_reached=False, coverage=LIMITATIONS,
            filters={k:getattr(settings,k) for k in ('agency_code','purpose','industry','expense_category','vendor_code','vendor_name','min_value','max_value')})

    def request(self, offset, size):
        root = ET.Element('request')
        for key, value in [('type_of_data','Contracts'),('records_from',offset),('max_records',size)]:
            ET.SubElement(root,key).text = str(value)
        criteria = ET.SubElement(root, 'search_criteria')
        values = {'status':'registered', 'category':'expense'}
        values.update({k:getattr(self.settings,k) for k in ('agency_code','purpose','industry','expense_category','vendor_code') if getattr(self.settings,k)})
        ranges = {'registration_date':(self.since,self.until)}
        if self.settings.min_value is not None or self.settings.max_value is not None:
            ranges['current_amount'] = (self.settings.min_value if self.settings.min_value is not None else '0',
                                       self.settings.max_value if self.settings.max_value is not None else '999999999999999.99')
        for key, value in values.items():
            c = ET.SubElement(criteria,'criteria')
            for k,v in [('name',key),('type','value'),('value',value)]: ET.SubElement(c,k).text = str(v)
        for key, (start,end) in ranges.items():
            c = ET.SubElement(criteria,'criteria')
            for k,v in [('name',key),('type','range'),('start',start),('end',end)]: ET.SubElement(c,k).text = str(v)
        return ET.tostring(root, encoding='utf-8')

    def records(self):
        grouped = {}
        for row in self._rows():
            contract_id = text(row.get('prime_contract_id'))
            # Malformed rows are rejected by the normal pipeline validator.
            grouped.setdefault(contract_id, []).append(row)
        for rows in grouped.values():
            # Deterministic ties and transaction ordering make repeated imports unchanged.
            rows.sort(key=lambda r:(version(r),json.dumps(r,sort_keys=True)))
            yield {**rows[-1], '_transactions':rows}

    def _rows(self):
        offset, scanned = 1, 0
        seen = set()
        while scanned < self.settings.record_limit:
            size = min(self.settings.page_size, self.settings.record_limit-scanned)
            total, rows = self.fetch(self.request(offset,size), self.settings)
            if len(rows) > size or scanned + len(rows) > total or (not rows and scanned < total):
                raise ConnectorError('Checkbook inconsistent page')
            signature = json.dumps(rows, sort_keys=True)
            if signature in seen and rows:
                raise ConnectorError('Checkbook repeated page; retry later')
            seen.add(signature)
            self.metadata['total_available'] = total
            for row in rows:
                # Keep every row, including sub-vendor/amendment evidence. Never sum transactions.
                if not self.settings.vendor_name or self.settings.vendor_name.casefold() in (text(row.get('prime_vendor')) or '').casefold():
                    yield {**row, '_query_status':'registered'}
            scanned += len(rows)
            offset += len(rows)
            self.metadata.update(next_offset=offset, scanned=scanned)
            if scanned >= total:
                self.metadata['complete_window'] = True
                return
            if len(rows) < size:
                raise ConnectorError('Checkbook truncated page; earlier rows retained')
            if scanned < self.settings.record_limit:
                self.sleep(self.settings.request_interval)
        self.metadata['limit_reached'] = True

    def normalize(self, record, retrieved_at):
        return normalize_contract(record, retrieved_at)


def normalize_contract(record, retrieved_at):
    if not isinstance(record,dict):
        raise ValueError('contract must be an object')
    contract_id = text(record.get('prime_contract_id'))
    if not contract_id:
        raise ValueError('missing prime contract ID')
    purpose = text(record.get('prime_contract_purpose'))
    # Raw rows stay in observation history; persistence resolves versions without adding values.
    result = normalize_record(dict(source_record_id=contract_id, solicitation_id=contract_id,
        title=purpose or contract_id, description=purpose or '',
        agency=record.get('prime_contracting_agency'), opportunity_type='award',
        published_at=text(record.get('prime_contract_registration_date')), location='NYC',
        notice_url='https://www.checkbooknyc.com/smart_search/citywide?' + urlencode({'search_term':contract_id})),
        'checkbook',retrieved_at)
    return replace(result, source_payload=json.dumps(record,sort_keys=True,ensure_ascii=False),
                   warnings=json.dumps([LIMITATIONS]))
