"""PASSPort Public's official solicitation snapshot, independent of vendor access."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import re

from procurement_guru.connectors.base import ConnectorError, scope_dates
from procurement_guru.connectors.bulk import assigned_json, read_bulk
from procurement_guru.normalize import clean, normalize_record

ENDPOINT = 'https://a0333-passportpublic.nyc.gov/dataJs/rfxData.js'
FIELDS = ('rfp_id', 'bpm_id', 'program', 'industry', 'epin', 'title', 'agency',
          'status', 'release_date', 'due_date', 'main_commodity', 'procurement_method')


def source_date(value):
    value = clean(value)
    if not value:
        return None
    for fmt in ('%m/%d/%Y %I:%M:%S %p', '%m/%d/%Y'):
        try:
            parsed = datetime.strptime(value, fmt)
            # Midnight bulk values are not proof of a precise deadline hour.
            return parsed.date().isoformat() if parsed.time().isoformat() == '00:00:00' else parsed.isoformat()
        except ValueError:
            pass
    return value  # Common parser retains uncertainty/warning.


def availability(payload):
    state = str(payload.get('status', '')).casefold().strip()
    if state in {'closed', 'cancelled', 'canceled', 'responses received', 'selections made', 'awarded'}:
        return 'closed'
    return None if state == 'released' else 'unknown'


def classify(payload):
    state = str(payload.get('status', '')).casefold().strip()
    if state in {'cancelled', 'canceled'}:
        return 'cancelled'
    if state == 'awarded':
        return 'award'
    if state == 'planned':
        return 'presolicitation'
    method = str(payload.get('procurement_method', '')).casefold()
    # City's data index distinguishes AM72 RFIs from non-procurement research.
    return {'competitive sealed proposal':'RFP', 'competitive sealed bid':'IFB',
            'rfi (m/wbe)':'small_purchase', 'request for information':'RFI',
            'rfi':'RFI'}.get(method, 'unknown')


class PASSPortConnector:
    name = 'passport'

    def __init__(self, settings, path=None, *, reader=read_bulk, now=None):
        self.settings = settings
        self.path = path or settings.bulk_file
        self.reader = reader
        self.now = now or datetime.now(timezone.utc)
        self.metadata = dict(access_method='local_bulk_file' if self.path else 'official_public_bulk_file',
            endpoint=ENDPOINT, schema_validated_on='2026-11-25', limit=settings.limit,
            live_validation=('local snapshot; upstream freshness unverified' if self.path else 'official file successfully retrieved 2026-11-25'), complete_window=False,
            coverage='Public solicitation snapshot only; publication lookback/cap can omit older open notices and amendments. No contract/vendor or detail requests.',
            timezone='America/New_York assumed for NYC floating dates; verify official notice')

    def records(self):
        payload, metadata = self.reader(self.settings, ENDPOINT, self.path)
        self.metadata.update(metadata)
        rows = assigned_json(payload, 'public_rfx_data')
        # Positional source schema: reject the batch before any writes if it drifts.
        if any(not isinstance(row, list) or len(row) != len(FIELDS) or
               any(not isinstance(v, str) for v in row) for row in rows):
            raise ConnectorError('PASSPort solicitation schema changed; expected 12 text columns')
        records = [dict(zip(FIELDS, row)) for row in rows]
        ids = [r['rfp_id'].lstrip('\ufeff').strip() for r in records]
        if len(set(ids)) != len(ids):
            raise ConnectorError('PASSPort bulk file has duplicate solicitation IDs; inspect snapshot')
        from zoneinfo import ZoneInfo
        today = self.now.astimezone(ZoneInfo('America/New_York')).date()
        start, end = scope_dates(self.settings, today)
        end += timedelta(days=1)
        selected = []
        for row in records:
            date = source_date(row['release_date'])
            try:
                day = datetime.fromisoformat(date).date() if date else None
            except ValueError:
                day = None
            # Keep undated planned/uncertain notices for review, never assume open.
            if day is None or start <= day < end:
                selected.append(row)
        selected.sort(key=lambda r: (source_date(r['release_date']) or '', r['rfp_id']), reverse=True)
        self.metadata.update(snapshot_records=len(rows), matching_records=len(selected),
            query_start=start.isoformat(), query_end_exclusive=end.isoformat(),
            limit_reached=len(selected) > self.settings.record_limit,
            complete_window=len(selected) <= self.settings.record_limit,
            freshness='HTTP Last-Modified is file freshness, not per-notice verification; local files have unknown upstream freshness')
        yield from selected[:self.settings.record_limit]

    def normalize(self, record, retrieved_at):
        if not isinstance(record, dict):
            raise ValueError('expected object')
        record = dict(record)
        record['rfp_id'] = str(record['rfp_id']).lstrip('\ufeff').strip()
        if not re.fullmatch(r'\d+', record['rfp_id']):
            raise ValueError('invalid RFP-ID')
        # This URL pattern is emitted by the City's rfx.js; not guessed from EPIN.
        url = 'https://passport.cityofnewyork.us/page.aspx/en/bpm/process_manage_extranet/' + record['rfp_id']
        canonical = dict(source_record_id=record['rfp_id'], solicitation_id=record.get('epin'),
            title=record.get('title'), agency=record.get('agency'), notice_url=url,
            published_at=source_date(record.get('release_date')), due_at=source_date(record.get('due_date')),
            opportunity_type=classify(record))
        opportunity = normalize_record(canonical, self.name, retrieved_at)
        warnings = json.loads(opportunity.warnings)
        warnings += ['NYC timezone assumed for floating bulk dates; verify notice',
                     'Bulk listing lacks description, budget, subcontracting and full eligibility requirements',
                     'City-provided detail links may require login; use anonymous Browse Public RFx and search EPIN']
        return replace(opportunity, published_text=clean(record.get('release_date')),
            due_text=clean(record.get('due_date')), source_payload=json.dumps(record, sort_keys=True),
            warnings=json.dumps(warnings))
