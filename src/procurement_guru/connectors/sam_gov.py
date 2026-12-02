"""SAM public Opportunities v2. Metadata only; no attachment/description downloads."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
from http.client import HTTPException
import logging
import math
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote, quote_plus
from urllib.request import Request, HTTPRedirectHandler, build_opener

from procurement_guru.config import SAMSettings
from procurement_guru.connectors.base import ConnectorError, QuotaExhausted, UpstreamUnavailable, scope_dates
from procurement_guru.normalize import clean, normalize_record, parse_date, safe_url

ENDPOINT = 'https://api.sam.gov/opportunities/v2/search'
DOCUMENTATION = 'https://open.gsa.gov/api/get-opportunities-public-api/'
logger = logging.getLogger(__name__)


class NoRedirect(HTTPRedirectHandler):
    # A credential-bearing request must never follow a server redirect.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sanitize(value, secret=None):
    """Remove credential fields and redact query keys/echoes before persistence."""
    if isinstance(value, dict):
        return {k: sanitize(v, secret) for k, v in value.items()
                if k.casefold() not in {'api_key', 'apikey', 'authorization', 'access_token'}}
    if isinstance(value, list):
        return [sanitize(v, secret) for v in value]
    if isinstance(value, str):
        value = re.sub(r'(?i)([?&](?:api_key|apikey|access_token)=)[^&#\s]*', r'\1REDACTED', value)
        if secret:
            for form in {secret, quote(secret, safe=''), quote_plus(secret)}:
                value = value.replace(form, 'REDACTED')
    return value


def fetch_json(url, settings, *, opener=None, sleep=time.sleep):
    opener = opener or build_opener(NoRedirect()).open
    for attempt in range(settings.retries + 1):
        delay = 2 ** attempt
        try:
            request = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'procurement-guru/0.1'})
            with opener(request, timeout=settings.timeout) as response:
                payload = response.read(20_000_001)
                if len(payload) > 20_000_000:
                    raise ConnectorError('SAM response exceeds 20 MB; reduce page size')
                return json.loads(payload)
        except HTTPError as exc:
            code = exc.code
            if code in {401, 403}:
                raise UpstreamUnavailable(f'SAM HTTP {code} access denied; verify key and account access') from None
            if code == 429:
                raise QuotaExhausted('SAM HTTP 429; quota exhausted; no retry attempted') from None
            if code not in {500, 502, 503, 504} or attempt == settings.retries:
                raise ConnectorError(f'SAM HTTP {code}; check credentials/quota or retry later; earlier pages retained') from None
            retry = exc.headers.get('Retry-After') if exc.headers else None
            if retry:
                try:
                    try:
                        wait = float(retry)
                    except ValueError:
                        wait = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
                    delay = max(delay, wait)
                    if not math.isfinite(wait) or delay > 60:
                        raise ValueError
                except (ValueError, TypeError, OverflowError):
                    raise ConnectorError('SAM Retry-After invalid or exceeds 60 seconds; retry later') from None
            logger.warning('sam retry attempt=%s http_status=%s delay=%s', attempt + 1, code, delay)
        except (URLError, TimeoutError, OSError, HTTPException):
            if attempt == settings.retries:
                raise ConnectorError('SAM transport failure; earlier pages retained') from None
            logger.warning('sam transport retry attempt=%s delay=%s', attempt + 1, delay)
        except (ValueError, UnicodeError):
            raise ConnectorError('SAM returned invalid JSON') from None
        sleep(delay)
    raise AssertionError('unreachable')


def classify(record):
    """Current source type outranks title acronyms and original baseType."""
    kind = (clean(record.get('type')) or '').casefold()
    if kind in {'award notice', 'award'}:
        return 'award'
    if kind in {'cancelled', 'canceled', 'cancellation'}:
        return 'cancelled'
    if kind in {'intent to award', 'intent-to-award'}:
        return 'intent_to_award'
    if kind in {'amendment', 'amended notice'}:
        return 'amendment'
    if kind in {'presolicitation', 'pre-solicitation', 'pre solicitation'}:
        return 'presolicitation'
    if kind == 'sources sought':
        return 'sources_sought'
    if kind in {'request for information', 'rfi'}:
        return 'RFI'
    title = clean(record.get('title')) or ''
    if re.search(r'\b(cancelled|canceled|cancellation)\b', title, re.I):
        return 'cancelled'
    if re.search(r'\b(intent[- ]to[- ]award|notice of intent to (?:award|sole source))\b', title, re.I):
        return 'intent_to_award'
    if re.search(r'\b(amendment|amended|addendum|correction)\b', title, re.I):
        return 'amendment'
    if re.search(r'\b(request for information|RFI)\b', title, re.I):
        return 'RFI'
    return {'solicitation': 'solicitation', 'combined synopsis/solicitation': 'combined_synopsis',
            'special notice': 'special_notice'}.get(kind, 'unknown')


class SAMConnector:
    name = 'sam'

    def __init__(self, settings: SAMSettings, *, fetch=fetch_json, sleep=time.sleep, now=None):
        self.settings, self.fetch, self.sleep = settings, fetch, sleep
        today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
        self.since, self.until = scope_dates(settings, today)
        if (self.until - self.since).days > 365 and not (settings.exhaustive and settings.partition_days):
            raise ValueError('SAM scope exceeds one year; use exhaustive mode with partition_days')
        self.metadata = {'access_method': 'SAM Opportunities v2 JSON API', 'endpoint': ENDPOINT,
                         'documentation': DOCUMENTATION, 'live_validation': 'pending',
                         'query_start': self.since.isoformat(), 'query_end_inclusive': self.until.isoformat(),
                         'limit': settings.limit, 'page_size': settings.page_size, 'next_page': 0,
                         'complete_window': False, 'limit_reached': False, 'records_received': 0, 'duplicates_skipped': 0,
                         'filters': {k: getattr(settings, k) for k in ('ptypes', 'naics', 'psc', 'state', 'zip')},
                         'limitations': 'Latest versions only; publication window; descriptions not fetched; filters may omit leads'}

    def records(self):
        secret = os.environ.get('SAM_API_KEY', '').strip()
        if not secret:
            raise UpstreamUnavailable('SAM_API_KEY is required for SAM API access; configure it in your environment')
        if self.settings.exhaustive and self.settings.verified_request_budget is None:
            raise UpstreamUnavailable('Exhaustive SAM access requires verified_request_budget from the remaining account allowance')
        # Verified allocations have no hidden retries: one search attempt is one HTTP call.
        protected = self.settings.exhaustive or self.settings.verified_request_budget is not None
        transport = replace(self.settings, retries=0) if protected else self.settings
        budget = min(self.settings.max_requests, self.settings.verified_request_budget or self.settings.max_requests)
        self.metadata.update(request_budget=budget, retries_per_search=transport.retries)
        # Single-value code parameters: explicit bounded union, not undocumented comma syntax.
        queries = [(n, c) for n in (self.settings.naics or (None,)) for c in (self.settings.psc or (None,))]
        if len(queries) > 25:
            raise ConnectorError('SAM filter combinations exceed 25; narrow the configured search')
        partitions = []
        start = self.since
        while start <= self.until:
            end = min(self.until, start + timedelta(days=(self.settings.partition_days or 366) - 1))
            partitions.append((start, end))
            start = end + timedelta(days=1)
        # Newest partition first; duplicate identities from union searches use the first sighting.
        queries = [(start, end, n, c) for start, end in reversed(partitions) for n, c in queries]
        self.metadata.update(partitions=[{'start':a.isoformat(), 'end':b.isoformat()} for a,b in reversed(partitions)],
                             partitions_completed=0)
        fetched, seen = 0, set()
        size = min(self.settings.page_size, self.settings.record_limit)
        requests = 0
        for query_index, (start, end, naics, psc) in enumerate(queries):
            self.metadata.update(query_index=query_index, next_page=0)
            page = 0
            query_seen = set()
            while fetched < self.settings.record_limit:
                if requests >= budget:
                    raise QuotaExhausted('SAM request budget reached; window incomplete; earlier pages retained')
                if requests:
                    self.sleep(self.settings.request_interval)
                params = {'postedFrom': start.strftime('%m/%d/%Y'), 'postedTo': end.strftime('%m/%d/%Y'),
                          'limit': size, 'offset': page, 'api_key': secret}
                for key, value in [('ptype', self.settings.ptypes), ('ncode', naics), ('ccode', psc),
                                   ('state', self.settings.state), ('zip', self.settings.zip)]:
                    if value:
                        params[key] = value
                # Count attempted search calls, including failed calls. Retries may add HTTP calls.
                self.metadata['search_attempts'] = requests + 1
                # Never retain a request URL, response envelope links, or exception text.
                requests += 1
                self.metadata['requests'] = requests
                payload = self.fetch(ENDPOINT + '?' + urlencode(params, doseq=True), transport)
                if not isinstance(payload, dict):
                    raise ConnectorError('SAM response must be an object')
                rows = payload.get('opportunitiesData')
                total = payload.get('totalRecords')
                if not isinstance(rows, list) or len(rows) > size or type(total) is not int or total < 0:
                    raise ConnectorError('SAM invalid response envelope; earlier pages retained')
                if rows and total < page * size + len(rows):
                    raise ConnectorError('SAM page exceeds reported total; earlier pages retained')
                if payload.get('offset', page) != page:
                    raise ConnectorError('SAM unexpected page index; earlier pages retained')
                if not rows and page * size < total:
                    raise ConnectorError('SAM empty page before reported total; earlier pages retained')
                self.metadata['records_received'] += len(rows)
                for row_index, row in enumerate(rows):
                    row = sanitize(row, secret)
                    record_id = row.get('noticeId') if isinstance(row, dict) else None
                    # Safely isolate malformed IDs in normalize rather than in pagination.
                    if isinstance(record_id, str) and record_id:
                        if record_id in query_seen:
                            raise ConnectorError('SAM repeated notice ID within query; coverage unverified')
                        query_seen.add(record_id)
                        if record_id in seen:
                            self.metadata['duplicates_skipped'] += 1
                            continue
                        seen.add(record_id)
                    fetched += 1
                    yield row
                    if fetched >= self.settings.record_limit:
                        self.metadata['limit_reached'] = True
                        if row_index + 1 == len(rows):
                            self.metadata['next_page'] = page + 1
                        query_complete = row_index + 1 == len(rows) and (page + 1) * size >= total
                        if query_complete:
                            self.metadata['queries_completed'] = query_index + 1
                            self.metadata['partitions_completed'] = (query_index + 1) // (len(queries) // len(partitions))
                        self.metadata['complete_window'] = query_index + 1 == len(queries) and query_complete
                        return
                page += 1
                self.metadata.update(next_page=page, requests=requests, query_index=query_index)
                if page * size >= total:
                    break
                if len(rows) < size:
                    raise ConnectorError('SAM short page before reported total; earlier pages retained')
            self.metadata['queries_completed'] = query_index + 1
            self.metadata['partitions_completed'] = (query_index + 1) // (len(queries) // len(partitions))
        self.metadata['complete_window'] = True

    def normalize(self, record, retrieved_at):
        if not isinstance(record, dict):
            raise ValueError('SAM record must be an object')
        record = sanitize(record, os.environ.get('SAM_API_KEY', '').strip())
        record_id = clean(record.get('noticeId'))
        if not record_id:
            raise ValueError('SAM noticeId missing')
        description = clean(record.get('description'))
        reference = safe_url(description)
        if reference or description in {None, 'null'}:
            description = ''
        place = record.get('placeOfPerformance') or {}
        if not isinstance(place, dict):
            raise ValueError('invalid placeOfPerformance')
        parts = []
        for field in ('city', 'state', 'country', 'zip'):
            value = place.get(field)
            if isinstance(value, dict):
                value = value.get('name') or value.get('code')
            if clean(value):
                parts.append(clean(value))
        result = normalize_record({'source_record_id': record_id, 'title': record.get('title'),
                                   'agency': record.get('fullParentPathName') or record.get('department') or record.get('office'),
                                   'solicitation_id': record.get('solicitationNumber'),
                                   'notice_url': safe_url(record.get('uiLink')),
                                   'description': description, 'opportunity_type': classify(record),
                                   'location': ', '.join(parts) or None}, self.name, retrieved_at)
        warnings = json.loads(result.warnings)
        published_text = clean(record.get('postedDate'))
        due_text = clean(record.get('responseDeadLine') or record.get('reponseDeadLine') or record.get('responseDeadline'))
        def federal_date(value, publication=False):
            value = value.replace(' ', 'T', 1) if value else value
            if value and len(value) > 10 and not re.search(r'(Z|[+-]\d\d:\d\d)$', value):
                if publication:
                    warnings.append('publication timezone absent; retaining calendar date only')
                    value = value[:10]
                else:
                    warnings.append('deadline timezone absent; response time needs manual verification')
                    return None, 'unknown', None
            return parse_date(value, timezone='UTC')
        published, _, pub_warning = federal_date(published_text, True)
        due, precision, due_warning = federal_date(due_text)
        warnings.extend(w for w in (pub_warning, due_warning) if w)
        if reference:
            warnings.append('description is an API reference; content not retrieved or scored')
        if not parts:
            warnings.append('place of performance not stated; remote eligibility unknown')
        if precision == 'date':
            warnings.append('deadline date has no timezone; status uncertain within one day of deadline')
        return replace(result, published_at=published, published_text=published_text, due_at=due,
                       due_text=due_text, due_precision=precision, source_timezone='unknown' if precision != 'datetime' else 'source offset',
                       source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False), warnings=json.dumps(warnings))


class SAMFixtureConnector(SAMConnector):
    """Source-shaped synthetic fixtures use the same normalizer and SAM namespace."""
    def __init__(self, path, settings):
        super().__init__(settings)
        self.path = Path(path)
        self.metadata.update(access_method='local_fixture', live_validation='not applicable')

    def records(self):
        try:
            rows = json.loads(self.path.read_text())
        except (OSError, ValueError):
            raise ConnectorError('Cannot read SAM fixture JSON array') from None
        if not isinstance(rows, list):
            raise ConnectorError('SAM fixture must be a JSON array')
        self.metadata.update(complete_window=len(rows) <= self.settings.record_limit,
                             limit_reached=len(rows) > self.settings.record_limit)
        yield from rows[:self.settings.record_limit]

    def normalize(self, record, retrieved_at):
        result = super().normalize(record, retrieved_at)
        warnings = json.loads(result.warnings)
        warnings.append('synthetic fixture; not a live opportunity')
        return replace(result, warnings=json.dumps(warnings))
