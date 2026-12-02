"""World Bank's public procurement notices API; bounded publication-window reads."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import re
import time
from urllib.parse import urlencode

from procurement_guru.connectors.base import ConnectorError, scope_dates
from procurement_guru.connectors.socrata import fetch_json
from procurement_guru.normalize import clean, normalize_record, parse_date

ENDPOINT = 'https://search.worldbank.org/api/procnotices'
DOCUMENTATION = 'https://datacatalog.worldbank.org/search/dataset/0037795/world-bank-procurement-notices'
VALIDATED_ON = '2026-11-25'
LIMITATIONS = ('Publication lookback/cap can miss older open notices and amendments; offset pages are not a snapshot. '
              'Deadline timezone, US-based contractor eligibility, local presence and remote delivery unverified. '
              'General notices are upcoming intelligence, awards are not open bids. API links are records, not bid packages.')


def classify(payload):
    kind = (clean(payload.get('notice_type')) or '').casefold()
    if kind == 'contract award':
        return 'award'
    if kind == 'general procurement notice':
        return 'presolicitation'
    return {'invitation for bids':'IFB', 'request for expression of interest':'solicitation',
            'invitation for prequalification':'RFQ'}.get(kind, 'unknown')


def availability(payload):
    state = (clean(payload.get('notice_status')) or '').casefold()
    if state in {'cancelled', 'canceled', 'closed', 'withdrawn', 'expired'}:
        return 'closed'
    if classify(payload) == 'presolicitation':
        return 'unknown'
    return None if state in {'published', 'revised'} else 'unknown'


def publication_date(value):
    value = clean(value)
    if value:
        try:
            return datetime.strptime(value, '%d-%b-%Y').date().isoformat()
        except ValueError:
            pass
    return value


class WorldBankConnector:
    name = 'world_bank'

    def __init__(self, settings, *, fetch=None, sleep=time.sleep, now=None):
        self.settings = settings
        self.fetch = fetch or (lambda url, settings: fetch_json(
            url, settings, label='World Bank', token_env=None))
        self.sleep = sleep
        today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
        start, end = scope_dates(settings, today)
        self.since, self.until = start.isoformat(), end.isoformat()
        self.metadata = dict(access_method='official public JSON API', endpoint=ENDPOINT,
            schema_validated_on=VALIDATED_ON, live_validation=f'successful {VALIDATED_ON}',
            query_start=self.since, query_end_inclusive=self.until,
            limit=settings.limit, page_size=min(settings.page_size, 100), next_offset=0,
            complete_window=False, limit_reached=False, coverage=LIMITATIONS)

    def records(self):
        offset = 0
        seen = set()
        while offset < self.settings.record_limit:
            size = min(self.settings.page_size, 100, self.settings.record_limit - offset)
            query = dict(format='json', rows=size, os=offset, srt='submission_date', order='desc',
                         submission_strdate=self.since, submission_enddate=self.until)
            payload = self.fetch(ENDPOINT + '?' + urlencode(query), self.settings)
            if not isinstance(payload, dict) or not isinstance(payload.get('procnotices'), list):
                raise ConnectorError('World Bank response must contain procnotices array')
            rows = payload['procnotices']
            try:
                total = int(payload['total'])
                response_offset = int(payload['os'])
            except (KeyError, ValueError, TypeError):
                raise ConnectorError('World Bank response has invalid pagination metadata') from None
            if total < 0 or response_offset != offset or len(rows) > size or (not rows and offset < total):
                raise ConnectorError('World Bank pagination inconsistent; earlier pages retained')
            self.metadata['total_available'] = total
            for row in rows:
                # Detect drifting/repeated pages instead of silently claiming coverage.
                if isinstance(row, dict) and isinstance(row.get('id'), str):
                    if row['id'] in seen:
                        raise ConnectorError('World Bank repeated notice ID across pages; retry later')
                    seen.add(row['id'])
                yield row
            offset += len(rows)
            self.metadata['next_offset'] = offset
            if offset >= total:
                self.metadata['complete_window'] = True
                return
            if len(rows) < size:
                raise ConnectorError('World Bank truncated page; earlier pages retained')
            if offset < self.settings.record_limit:
                self.sleep(self.settings.request_interval)
        self.metadata['limit_reached'] = True

    def normalize(self, record, retrieved_at):
        if not isinstance(record, dict):
            raise ValueError('record must be an object')
        record_id = clean(record.get('id'))
        if not record_id or not re.fullmatch(r'OP\d+', record_id):
            raise ValueError('missing or invalid World Bank notice ID')
        availability(record)  # Validate status/type scalars before persistence.
        published_text = clean(record.get('noticedate'))
        published = publication_date(published_text)
        due_text = clean(record.get('submission_deadline_date'))
        # Midnight Z dates plus a separate local time are date containers, not UTC cutoffs.
        due, precision, warning = parse_date(due_text, date_only=True)
        if warning:
            # Honor an explicit offset only when the API supplies an actual non-midnight instant.
            if due_text and re.search(r'(?:Z|[+-]\d{2}:\d{2})$', due_text):
                due, precision, warning = parse_date(due_text)
            else:
                due, precision = None, 'unknown'
        description = '\n'.join(v for key in ('bid_description', 'notice_text') if (v := clean(record.get(key))))
        result = normalize_record(dict(source_record_id=record_id,
            title=record.get('bid_description') or record.get('project_name'),
            agency=record.get('contact_organization'), notice_url=ENDPOINT + '?' + urlencode({'format':'json', 'id':record_id}),
            solicitation_id=record.get('bid_reference_no'), description=description,
            opportunity_type=classify(record), published_at=published,
            due_at=due, location=record.get('project_ctry_name')), self.name, retrieved_at)
        warnings = json.loads(result.warnings)
        if warning:
            warnings.append(warning)
        warnings.extend(['US-based contractor eligibility, local presence and remote delivery unverified; inspect notice-specific conditions',
                         'Deadline timezone unknown; separate submission_deadline_time retained in source payload; confirm local cutoff'])
        return replace(result, due_at=due, due_precision=precision, due_text=due_text,
            published_text=published_text, source_timezone='unknown',
            source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False), warnings=json.dumps(warnings))
