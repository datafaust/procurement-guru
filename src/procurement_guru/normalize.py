"""Shared normalization primitives. No guessing ambiguous date formats."""
from datetime import datetime
import hashlib
import json
from html import unescape
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from procurement_guru.models import Opportunity


def clean(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError('expected scalar text field')
    value = re.sub(r'<[^>]*>', ' ', unescape(str(value)))
    value = re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', value)
    return ' '.join(value.split()) or None


def safe_url(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get('url')
    value = clean(value)
    if not value:
        return None
    parsed = urlsplit(value)
    return value if parsed.scheme in {'https', 'http'} and parsed.netloc and not parsed.username else None


def identity(source: str, record_id: str | None, title: str, agency: str | None,
             url: str | None, solicitation: str | None) -> str:
    if record_id:
        return 'id:' + record_id
    # Include solicitation and URL to avoid merging similar but distinct notices.
    parts = [source, title.casefold(), (agency or '').casefold(), url or '', solicitation or '']
    return 'sha256:' + hashlib.sha256('\x1f'.join(parts).encode()).hexdigest()


def parse_date(value: str | None, *, timezone: str = 'America/New_York',
               date_only: bool = False) -> tuple[str | None, str, str | None]:
    if not value:
        return None, 'unknown', None
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            return datetime.strptime(value, '%Y-%m-%d').date().isoformat(), 'date', None
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?', value):
            raise ValueError('unsupported date format')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if date_only:
            if parsed.time().isoformat() != '00:00:00':
                raise ValueError('unexpected non-midnight publication date')
            return parsed.date().isoformat(), 'date', None
        if parsed.tzinfo is None:
            zone = ZoneInfo(timezone)
            first = parsed.replace(tzinfo=zone, fold=0)
            second = parsed.replace(tzinfo=zone, fold=1)
            # Reject both ambiguous and nonexistent DST wall times.
            if first.utcoffset() != second.utcoffset():
                raise ValueError('ambiguous or nonexistent local time')
            parsed = first
        return parsed.isoformat(), 'datetime', None
    except (ValueError, OverflowError):
        return None, 'unknown', f'unparseable date: {value}'


def normalize_record(record: object, source: str, retrieved_at: str) -> Opportunity:
    """Normalize a canonical record; source adapters map their own fields first."""
    if not isinstance(record, dict):
        raise ValueError('record must be an object')
    title = clean(record.get('title'))
    if not title:
        raise ValueError('missing title')
    record_id = clean(record.get('source_record_id')) or ''
    agency = clean(record.get('agency'))
    url = safe_url(record.get('notice_url'))
    solicitation = clean(record.get('solicitation_id'))
    published_text = clean(record.get('published_at'))
    due_text = clean(record.get('due_at'))
    published, _, pub_warning = parse_date(published_text)
    due, precision, due_warning = parse_date(due_text)
    kind = clean(record.get('opportunity_type')) or 'unknown'
    allowed = {'RFP', 'RFQ', 'small_purchase', 'subcontract', 'RFI', 'sources_sought', 'award', 'bid', 'other', 'unknown', 'IFB', 'amendment', 'administrative', 'solicitation', 'combined_synopsis', 'presolicitation', 'special_notice', 'intent_to_award', 'cancelled'}
    if kind not in allowed:
        kind = 'unknown'
    warnings = [warning for warning in (pub_warning, due_warning) if warning]
    if not url:
        warnings.append('notice URL not stated or invalid')
    return Opportunity(source, record_id, identity(source, record_id, title, agency, url, solicitation),
                       title, agency, url, solicitation, clean(record.get('description')) or '', kind,
                       published, due, precision, 'America/New_York', published_text, due_text,
                       clean(record.get('location')), retrieved_at,
                       json.dumps(record, sort_keys=True, ensure_ascii=False), json.dumps(warnings))
