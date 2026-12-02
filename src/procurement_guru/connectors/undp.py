"""UNDP listing snapshots with opt-in bounded public detail reads; no documents."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import logging
import json
import re
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from procurement_guru.connectors.base import ConnectorError, scope_dates
from procurement_guru.connectors.bulk import read_bulk
from procurement_guru.normalize import clean, normalize_record, parse_date

logger = logging.getLogger(__name__)

ENDPOINT = 'https://procurement-notices.undp.org/'
VALIDATED_ON = '2026-11-25'
LIMITATIONS = ('Authorized listing snapshot; optional bounded detail enrichment, no documents or attachments. '
               'Publication lookback/cap can miss older open notices and amendments. '
               'Individual and corporate opportunities retained; international, US-based and remote eligibility unverified. '
               'Snapshot coverage does not establish complete historical coverage or current eligibility.')
FIELDS = ('title', 'reference', 'office_country', 'procurement_method', 'deadline', 'published')
DETAIL_PARSER_VERSION = 2


class DetailParser(HTMLParser):
    """Only Introduction/Description postContent blocks, never whole-page text."""

    SKIP = {'script', 'style', 'nav', 'footer', 'header', 'noscript'}
    MAX_CHARS = 40_000

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.text = []
        self.depth = 0
        self.skip = 0
        self.size = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag == 'div':
            if self.depth:
                self.depth += 1
            elif 'postContent' in dict(attrs).get('class', '').split():
                self.depth = 1
                self.text = []
                self.size = 0
        if self.depth and tag in {'p', 'div', 'li', 'h1', 'h2', 'h3', 'h4', 'br', 'tr'}:
            self.text.append('\n')

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == 'div' and self.depth:
            self.depth -= 1
            if not self.depth:
                self.blocks.append(''.join(self.text))
        if self.depth and tag in {'p', 'li', 'h1', 'h2', 'h3', 'h4', 'tr'}:
            self.text.append('\n')

    def handle_data(self, data):
        if self.depth and not self.skip and self.size < self.MAX_CHARS:
            fragment = data[:self.MAX_CHARS - self.size]
            self.text.append(fragment)
            self.size += len(fragment)

    def result(self):
        sections = []
        for block in self.blocks:
            lines = [clean(line) for line in block.splitlines() if clean(line)]
            if not lines or not re.fullmatch(r'(Introduction|Description)\s*:?', lines[0], re.I):
                continue
            lines = [line for line in lines[1:] if not re.match(
                r'(This specific tender is managed via|If you already have a supplier profile|'
                r'If you are new to the portal)', line, re.I)]
            # Observed portal footer follows scope, sometimes in the same paragraph.
            # Keep procurement requirements before it; never turn footer into evidence.
            scope = re.split(
                r'\b(?:Please indicate whether you intend to submit a bid|'
                r'Should you be interested, please submit a bid|'
                r'Interested suppliers must submit their offer directly in the system|'
                r'Proposal should be submitted directly in the portal)',
                ' '.join(lines), maxsplit=1, flags=re.I)[0]
            sections.append(scope)
        return clean(' '.join(sections))[:self.MAX_CHARS]


def parse_detail(payload):
    parser = DetailParser()
    try:
        parser.feed(payload.decode('utf-8-sig'))
        parser.close()
    except (UnicodeError, ValueError, RecursionError):
        raise ConnectorError('UNDP invalid detail HTML') from None
    description = parser.result()
    if len(description) < 200:
        raise ConnectorError('UNDP detail page missing substantive text; verify layout/access')
    return description


class NoDetailRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Fail closed, including same-host redirects: each selected notice gets one
        # HTTP attempt, and no destination can escape the validated listing link.
        raise ConnectorError('UNDP detail redirect refused; verify notice URL manually')


def fetch_html(url, settings, *, opener=None, sleep=time.sleep):
    """One HTTP attempt per selected notice, without redirect traversal."""
    if opener is None:
        opener = build_opener(NoDetailRedirects()).open
    return read_bulk(replace(settings, retries=0), url, opener=opener, sleep=sleep)


def classify(record):
    method = (clean(record.get('procurement_method')) or '').casefold()
    for prefix, kind in [('rfp', 'RFP'), ('rfq', 'RFQ'), ('itb', 'IFB'), ('rfi', 'RFI'),
                         ('eoi', 'solicitation'), ('ic', 'solicitation')]:
        if re.match(r'^' + prefix + r'\b', method):
            return kind
    return 'unknown'


class ListingParser(HTMLParser):
    """Read the six observed listing cells, ignoring their mobile labels."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.row = None
        self.cells = []
        self.depth = 0
        self.label_depth = 0
        self.text = []
        self.header = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get('class', '').split()
        if 'vacanciesTable__header' in classes:
            self.header = True
        if tag == 'a' and 'vacanciesTable__row' in classes:
            if self.row is not None:
                raise ConnectorError('UNDP nested listing rows; layout changed')
            url = urljoin(ENDPOINT, attrs.get('href', ''))
            parsed = urlsplit(url)
            match = re.fullmatch(r'(nego_id|notice_id)=(\d+)', parsed.query)
            expected = '/view_negotiation.cfm' if match and match[1] == 'nego_id' else '/view_notice.cfm'
            if parsed.scheme != 'https' or parsed.netloc != urlsplit(ENDPOINT).netloc or parsed.path != expected or not match or parsed.fragment:
                raise ConnectorError('UNDP unsupported listing link; layout changed')
            # The legacy notice and negotiation ID spaces are independent.
            self.row = dict(id=match[2] if match[1] == 'nego_id' else 'notice:' + match[2],
                            id_kind=match[1], detail_url=url)
            self.cells = []
        if self.row is not None and tag == 'div':
            if self.depth:
                self.depth += 1
                if 'vacanciesTable__cell__label' in classes:
                    self.label_depth = self.depth
            elif 'vacanciesTable__cell' in classes:
                self.depth = 1
                self.text = []
        if self.depth and tag == 'br':
            self.text.append(' ')

    def handle_data(self, data):
        if self.depth and not self.label_depth:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == 'div' and self.depth:
            if self.depth == self.label_depth:
                self.label_depth = 0
            self.depth -= 1
            if not self.depth:
                self.cells.append(clean(' '.join(self.text)))
        if tag == 'a' and self.row is not None:
            if self.depth or len(self.cells) != len(FIELDS):
                raise ConnectorError('UNDP expected six listing cells; layout changed')
            self.rows.append({**self.row, **dict(zip(FIELDS, self.cells))})
            self.row = None


def parse_listing(payload):
    parser = ListingParser()
    try:
        parser.feed(payload.decode('utf-8-sig'))
        parser.close()
    except (UnicodeError, ValueError, RecursionError):
        raise ConnectorError('UNDP invalid listing HTML') from None
    if parser.row is not None or not parser.header or not parser.rows:
        # An empty page is not proof of no opportunities; fail visibly on layout/access drift.
        raise ConnectorError('UNDP listing missing or empty; verify access/layout manually')
    ids = [r['id'] for r in parser.rows]
    if len(ids) != len(set(ids)):
        raise ConnectorError('UNDP duplicate listing IDs; inspect snapshot')
    return parser.rows


def source_date(value):
    text = clean(value)
    if not text:
        return None, 'unknown', None, 'unknown'
    zone = 'America/New_York' if text.endswith('(New York time)') else 'unknown'
    value = text.removesuffix('(New York time)').strip() if zone != 'unknown' else text
    for fmt in ('%d-%b-%y %I:%M %p', '%d-%b-%Y %I:%M %p', '%d-%b-%y', '%d-%b-%Y'):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if '%I' not in fmt:
            return parsed.date().isoformat(), 'date', None, zone
        if zone == 'unknown':
            return None, 'unknown', 'Deadline time lacks a verified timezone; confirm cutoff', zone
        due, precision, warning = parse_date(parsed.isoformat(), timezone=zone)
        return due, precision, warning, zone
    return None, 'unknown', 'Unparseable listing date: ' + text, zone


class UNDPConnector:
    name = 'undp'

    def __init__(self, settings, *, reader=read_bulk, detail_reader=None, now=None):
        self.settings, self.reader = settings, reader
        self.detail_reader = detail_reader if detail_reader is not None else (fetch_html if getattr(settings, 'detail_limit', 0) > 0 else None)
        self.now = now
        today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
        self.start, self.end = scope_dates(settings, today)
        self.metadata = dict(access_method='authorized public listing HTML; one request per run',
            endpoint=ENDPOINT, limit=settings.limit, query_start=self.start.isoformat(),
            query_end_inclusive=self.end.isoformat(), complete_window=False, limit_reached=False,
            live_validation=f'successful {VALIDATED_ON}', coverage=LIMITATIONS)

    def enrich(self, records, db=None):
        """Preserve saved details, then selectively refresh open listing candidates."""
        from procurement_guru.assessment import assess
        from procurement_guru.profile import load_profile
        now = self.now or datetime.now(timezone.utc)
        enabled = getattr(self.settings, 'detail_limit', 0) > 0
        profile = load_profile(self.settings.profile) if enabled else None
        candidates = []
        self.metadata.update(detail_requested=0, detail_enriched=0, detail_failed=0,
                             detail_cached=0, detail_errors=[])
        for record in records:
            saved = None
            if db is not None:
                stored = db.connection.execute(
                    'SELECT source_payload FROM opportunities WHERE source=? AND identity_key=?',
                    (self.name, f'id:{record["id"]}')).fetchone()
                saved = json.loads(stored['source_payload']) if stored else None
            if saved and saved.get('detail_enriched'):
                for key in ('description', 'detail_enriched', 'detail_metadata'):
                    record[key] = saved[key]
            if not enabled or self.detail_reader is None:
                continue
            # Select using listing signals, so stale enriched text cannot hide a candidate.
            listing = {k: v for k, v in record.items() if k != 'description'}
            try:
                normalized = self.normalize(listing, now.isoformat())
            except (ValueError, TypeError, KeyError):
                # The ingestion loop owns per-record rejection counts and diagnostics.
                continue
            assessment = assess(vars(normalized), profile, now)
            if assessment['status'] != 'open' or not (
                    assessment['relevance'] in {'HIGH RELEVANCE', 'MODERATE RELEVANCE'} or
                    assessment['investigation_priority'] in {'scope_check', 'metadata_check'}):
                continue
            metadata = record.get('detail_metadata', {})
            try:
                fetched_at = datetime.fromisoformat(metadata.get('retrieved_at', ''))
                fresh = now - fetched_at < timedelta(days=self.settings.detail_refresh_days)
            except (ValueError, TypeError):
                fresh = False
            # A changed detail URL or procurement reference requires a fresh read.
            if (fresh and metadata.get('url') == record['detail_url']
                    and metadata.get('reference') == record.get('reference')
                    and metadata.get('parser_version') == DETAIL_PARSER_VERSION):
                self.metadata['detail_cached'] += 1
                continue
            candidates.append((assessment['technical_score'], record['id'], record))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _, record_id, record in candidates[:getattr(self.settings, 'detail_limit', 0)]:
            if self.metadata['detail_requested']:
                time.sleep(self.settings.detail_request_interval)
            self.metadata['detail_requested'] += 1
            try:
                # Detail transport makes one attempt; listing retry policy is unchanged.
                payload, metadata = self.detail_reader(record['detail_url'], self.settings)
                description = parse_detail(payload)
            except Exception as exc:
                self.metadata['detail_failed'] += 1
                # Do not retain server text, URLs from exceptions, or credentials.
                error = dict(source_record_id=record_id, error=type(exc).__name__)
                self.metadata['detail_errors'].append(error)
                logger.warning('UNDP detail fetch failed id=%s type=%s', record_id, type(exc).__name__)
                continue
            record.update(description=description, detail_enriched=True,
                detail_metadata={**metadata, 'url': record['detail_url'],
                                 'retrieved_at': now.isoformat(), 'reference': record.get('reference'), 'parser_version': DETAIL_PARSER_VERSION})
            self.metadata['detail_enriched'] += 1

    def records(self):
        payload, metadata = self.reader(self.settings, ENDPOINT)
        self.metadata.update(metadata, access_method='authorized public listing HTML; one request per run')
        rows = parse_listing(payload)
        selected = []
        for row in rows:
            published, _, _, _ = source_date(row['published'])
            # Unknown publication dates survive for manual review.
            if published is None or self.start.isoformat() <= published[:10] <= self.end.isoformat():
                selected.append(row)
        selected.sort(key=lambda r: (source_date(r['published'])[0] or '', r['id']), reverse=True)
        self.metadata.update(snapshot_records=len(rows), matching_records=len(selected),
            limit_reached=len(selected) > self.settings.record_limit, complete_window=False,
            snapshot_selection_complete=len(selected) <= self.settings.record_limit)
        yield from selected[:self.settings.record_limit]

    def normalize(self, record, retrieved_at):
        record_id = clean(record.get('id'))
        if not record_id or not re.fullmatch(r'(?:notice:)?\d+', record_id):
            raise ValueError('invalid UNDP identifier')
        published, _, pw, _ = source_date(record.get('published'))
        due, precision, dw, zone = source_date(record.get('deadline'))
        office_country = clean(record.get('office_country')) or ''
        office, sep, country = office_country.partition('/')
        result = normalize_record(dict(source_record_id=record_id, title=record.get('title'),
            solicitation_id=record.get('reference'), agency=office or None,
            location=country.strip() if sep else None, notice_url=record.get('detail_url'),
            opportunity_type=classify(record), published_at=published, due_at=due), self.name, retrieved_at)
        warnings = [w for w in (pw, dw) if w]
        warnings.extend(['International, US-based contractor and remote eligibility unverified; individual-versus-firm conditions need review'])
        payload = dict(record)
        if not payload.get('description'):
            warnings.insert(0, 'Description not stated in listing; scope requires manual detail review')
        return replace(result, description=payload.get('description') or '', due_precision=precision, source_timezone=zone,
            published_text=clean(record.get('published')), due_text=clean(record.get('deadline')),
            source_payload=json.dumps(payload, sort_keys=True, ensure_ascii=False), warnings=json.dumps(warnings))
