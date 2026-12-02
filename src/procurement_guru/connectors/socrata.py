"""Small code-configured Socrata adapter: bounded transport, pages and field maps.

Dataset definitions are trusted application code, never browser-provided SQL/URLs.
Override canonical_record/normalize for datasets that need more than field mapping.
"""
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from procurement_guru.config import Settings
from procurement_guru.connectors.base import ConnectorError, QuotaExhausted, UpstreamUnavailable, scope_dates
from procurement_guru.normalize import clean, normalize_record, parse_date, safe_url

logger = logging.getLogger(__name__)


def fetch_json(url: str, settings: Settings, *, opener=urlopen, sleep=time.sleep, label="Socrata", token_env="SOCRATA_APP_TOKEN"):
    headers = {'Accept': 'application/json', 'User-Agent': 'procurement-guru/0.1 (local discovery)'}
    token = (os.environ.get(token_env) or os.environ.get('SOCRATA_APP_TOKEN')) if token_env else None
    if token:
        headers['X-App-Token'] = token
    for attempt in range(settings.retries + 1):
        delay = 2 ** attempt
        try:
            with opener(Request(url, headers=headers), timeout=settings.timeout) as response:
                payload = response.read(20_000_001)
                if len(payload) > 20_000_000:
                    raise ConnectorError(f'{label} response exceeds 20 MB; reduce page size')
                return json.loads(payload)
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise UpstreamUnavailable(f'socrata HTTP {exc.code} access denied; no bypass attempted') from None
            if exc.code == 429 and attempt == settings.retries:
                raise QuotaExhausted(f'{label} HTTP 429; retry allowance exhausted') from None
            if exc.code not in {429, 500, 502, 503, 504} or attempt == settings.retries:
                raise ConnectorError(f'{label} HTTP {exc.code}; earlier pages, if any, retained') from exc
            limit_error = QuotaExhausted if exc.code == 429 else ConnectorError
            retry_after = exc.headers.get('Retry-After') if exc.headers else None
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    try:
                        delay = max(delay, (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                    except (ValueError, TypeError, OverflowError):
                        raise limit_error(f'{label} invalid Retry-After header; retry later') from exc
                import math
                if not math.isfinite(delay) or delay > 60:
                    raise limit_error(f'{label} requested a long retry delay; retry later') from exc
            logger.warning('%s retry attempt=%s http_status=%s delay=%s', label, attempt + 1, exc.code, delay)
        except (URLError, TimeoutError, OSError) as exc:
            if attempt == settings.retries:
                # Avoid URLs and headers in error strings (credentials are headers only).
                raise ConnectorError(f'{label} transport failure ({type(exc).__name__})') from exc
            logger.warning('%s transport retry attempt=%s delay=%s', label, attempt + 1, delay)
        except (ValueError, UnicodeError) as exc:
            raise ConnectorError(f'{label} returned invalid JSON') from exc
        sleep(delay)
    raise AssertionError('unreachable')


@dataclass(frozen=True)
class SocrataDataset:
    name: str
    domain: str
    dataset_id: str
    id_field: str
    published_field: str
    fields: dict[str, str] = field(default_factory=dict)
    query_filter: str = ''
    order: str = ''
    timezone: str = 'America/New_York'
    kind: str = 'solicitation'  # Explicitly set award for award-only datasets.
    type_field: str = ''
    types: dict[str, str] = field(default_factory=dict)
    status_field: str = ''
    open_values: tuple[str, ...] = ()
    closed_values: tuple[str, ...] = ()
    cancellation_field: str = ''
    not_cancelled_values: tuple[str, ...] = ('', 'n', 'no')
    token_env: str = 'SOCRATA_APP_TOKEN'
    enabled_by_default: bool = False
    validated_on: str = 'unverified'
    limitations: str = ''
    attribution: str = ''

    @property
    def endpoint(self):
        return f'https://{self.domain}/resource/{self.dataset_id}.json'

    @property
    def dataset_url(self):
        return f'https://{self.domain}/d/{self.dataset_id}'

    def availability(self, payload):
        """Closure wins; unfamiliar/missing status cannot establish availability."""
        value = (clean(payload.get(self.status_field)) or '').casefold() if self.status_field else ''
        if self.status_field and value in self.closed_values:
            return 'closed'
        if self.cancellation_field:
            flag = (clean(payload.get(self.cancellation_field)) or '').casefold()
            if flag not in self.not_cancelled_values:
                return 'closed' if flag in {'y', 'yes', 'cancelled', 'canceled', 'postponed', 'indefinitely postponed', 'cancelled or indefinitely postponed'} else 'unknown'
        if self.status_field and value not in self.open_values:
            return 'unknown'
        return None  # Date rules still apply, including missing/date-only deadlines.


class SocrataConnector:
    def __init__(self, settings: Settings, dataset: SocrataDataset, *, fetch=None,
                 sleep=time.sleep, now: datetime | None = None):
        self.settings, self.dataset, self.name = settings, dataset, dataset.name
        self.fetch = fetch or (lambda url, settings: fetch_json(
            url, settings, label=dataset.name, token_env=dataset.token_env))
        self.sleep = sleep
        today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(dataset.timezone)).date()
        start, end = scope_dates(settings, today)
        self.since = start.isoformat()
        self.until = (end + timedelta(days=1)).isoformat()
        self.metadata = {
            'access_method': 'SODA 2 JSON API', 'dataset': dataset.dataset_id,
            'filters': {'source_filter': dataset.query_filter, 'publication_field': dataset.published_field},
            'source_timezone': dataset.timezone,
            'endpoint': dataset.endpoint, 'schema_validated_on': dataset.validated_on,
            'query_start': self.since, 'query_end_exclusive': self.until,
            'limit': settings.limit, 'page_size': settings.page_size,
            'next_offset': 0, 'complete_window': False, 'limit_reached': False,
        }

    def records(self):
        offset = 0
        seen_pages = set()
        d = self.dataset
        while offset < self.settings.record_limit:
            size = min(self.settings.page_size, self.settings.record_limit - offset)
            date_filter = f"{d.published_field} >= '{self.since}T00:00:00' AND {d.published_field} < '{self.until}T00:00:00'"
            query = {
                '$where': (d.query_filter + ' AND ' if d.query_filter else '') + date_filter,
                '$order': d.order or f'{d.published_field} DESC,{d.id_field} DESC,:id DESC',
                '$limit': size, '$offset': offset,
            }
            rows = self.fetch(d.endpoint + '?' + urlencode(query), self.settings)
            if not isinstance(rows, list) or len(rows) > size:
                raise ConnectorError(f'{self.name.upper()} response must be a bounded JSON array')
            signature = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).digest()
            if rows and signature in seen_pages:
                raise ConnectorError(f'{self.name} repeated page; coverage unverified')
            seen_pages.add(signature)
            yield from rows
            offset += len(rows)
            self.metadata['next_offset'] = offset
            if len(rows) < size:
                self.metadata['complete_window'] = True
                return
            if offset < self.settings.record_limit:
                self.sleep(self.settings.request_interval)
        self.metadata['limit_reached'] = True

    def canonical_record(self, record):
        d = self.dataset
        record_id = clean(record.get(d.id_field))
        if not record_id:
            raise ValueError('missing source identifier')
        canonical = {target: record.get(source) for target, source in d.fields.items()}
        kind = d.kind
        if d.type_field and kind != 'award':
            kind = d.types.get((clean(record.get(d.type_field)) or '').casefold(), 'unknown')
        canonical.update(source_record_id=record_id, published_at=record.get(d.published_field),
                         opportunity_type=kind)
        # Use a tested official API record query; never use bidtab as solicitation URL.
        canonical['notice_url'] = safe_url(canonical.get('notice_url')) or d.endpoint + '?' + urlencode(
            {'$where': d.id_field + "='" + record_id.replace("'", "''") + "'"})
        return canonical

    def normalize(self, record, retrieved_at):
        if not isinstance(record, dict):
            raise ValueError('record must be an object')
        d = self.dataset
        # Reject invalid availability field types before persisting a row that
        # would otherwise fail later during status calculation/reporting.
        d.availability(record)
        result = normalize_record(self.canonical_record(record), self.name, retrieved_at)
        published, _, pw = parse_date(result.published_text, timezone=d.timezone, date_only=True)
        midnight = bool(result.due_text and re.fullmatch(r'\d{4}-\d{2}-\d{2}T00:00:00(?:\.0+)?', result.due_text))
        due, precision, dw = parse_date(result.due_text, timezone=d.timezone, date_only=midnight)
        warnings = json.loads(result.warnings)
        warnings.extend(w for w in (pw, dw) if w and w not in warnings)
        if midnight:
            warnings.append('midnight deadline treated as date-only; confirm exact time in notice')
        elif due and precision == 'datetime' and datetime.fromisoformat(result.due_text.replace('Z', '+00:00')).tzinfo is None:
            warnings.append(f'deadline timezone assumed {d.timezone}; confirm in notice')
        warnings.extend(['Summary feed only; verify current solicitation, scope and eligibility at the primary source',
                         'Work location and remote eligibility not stated/validated'])
        return replace(result, published_at=published, due_at=due, due_precision=precision,
                       source_timezone=d.timezone, source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False),
                       warnings=json.dumps(warnings))
