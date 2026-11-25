"""Authorized UNDP listing HTML only. Never follow detail or document links."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit

from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.bulk import read_bulk
from procurement_guru.normalize import clean, normalize_record, parse_date

ENDPOINT = 'https://procurement-notices.undp.org/'
VALIDATED_ON = '2026-11-25'
LIMITATIONS = ('Authorized listing-only snapshot; no descriptions, details or documents fetched. '
               'Publication lookback/cap can miss older open notices and amendments. '
               'Individual and corporate opportunities retained; international, US-based and remote eligibility unverified. '
               'Snapshot coverage does not establish complete historical coverage or current eligibility.')
FIELDS = ('title', 'reference', 'office_country', 'procurement_method', 'deadline', 'published')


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

    def __init__(self, settings, *, reader=read_bulk, now=None):
        self.settings, self.reader = settings, reader
        today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
        self.start = today - timedelta(days=settings.days)
        self.end = today
        self.metadata = dict(access_method='authorized public listing HTML; one request per run',
            endpoint=ENDPOINT, limit=settings.limit, query_start=self.start.isoformat(),
            query_end_inclusive=self.end.isoformat(), complete_window=False, limit_reached=False,
            live_validation=f'successful {VALIDATED_ON}', coverage=LIMITATIONS)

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
            limit_reached=len(selected) > self.settings.limit, complete_window=False,
            snapshot_selection_complete=len(selected) <= self.settings.limit)
        yield from selected[:self.settings.limit]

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
        warnings.extend(['Description not stated in listing; scope requires manual detail review',
            'International, US-based contractor and remote eligibility unverified; individual-versus-firm conditions need review'])
        return replace(result, due_precision=precision, source_timezone=zone,
            published_text=clean(record.get('published')), due_text=clean(record.get('deadline')),
            source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False), warnings=json.dumps(warnings))
