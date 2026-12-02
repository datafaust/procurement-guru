"""Conservative local NYSCR alert adapter. Live email layout remains unverified.

Supports explicit CR# blocks with title and supplied official ad URL. Unknown
layouts are rejected rather than guessed. No website requests are performed.
"""
from dataclasses import replace
from datetime import datetime
import json
import re
from urllib.parse import urlsplit

from procurement_guru.connectors.base import ConnectorError
from procurement_guru.connectors.local_email import decode_email, email_paths
from procurement_guru.normalize import clean, normalize_record, safe_url

LABELS = {
    'cr#': 'source_record_id', 'cr #': 'source_record_id',
    'title': 'title', 'agency': 'agency', 'category': 'category',
    'description': 'description', 'issue date': 'published_at',
    'publication date': 'published_at', 'due date': 'due_at',
    'response deadline': 'due_at', 'ad end date': 'ad_end_date',
    'ad type': 'ad_type', 'procurement type': 'procurement_type',
    'contract #': 'solicitation_id', 'solicitation number': 'solicitation_id',
    'status': 'status', 'eligibility requirements': 'eligibility_requirements',
    'location': 'location', 'url': 'notice_url', 'division': 'division',
}
LABEL = re.compile(r'^(' + '|'.join(re.escape(k) for k in LABELS) + r')\s*:\s*(.*)$', re.I)


def source_date(value):
    # NYSCR's publicly observed US calendar format; preserve exact source text.
    if value and re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}', value):
        try:
            return datetime.strptime(value, '%m/%d/%Y').date().isoformat()
        except ValueError:
            pass
    return value


def official_url(value):
    # HTML decoding preserves anchor captions alongside their href.
    if isinstance(value, str):
        urls = re.findall(r'https?://[^\s<>]+', value)
        if len(urls) != 1:
            return None
        value = urls[0]
    value = safe_url(value)
    if not value:
        return None
    parts = urlsplit(value)
    if (parts.scheme == 'https' and parts.hostname in {'www.nyscr.ny.gov', 'nyscr.ny.gov'}
            and parts.netloc.lower() in {'www.nyscr.ny.gov', 'nyscr.ny.gov', 'www.nyscr.ny.gov:443', 'nyscr.ny.gov:443'} and parts.path.lower().startswith('/ads/')
            and parts.path.lower() != '/ads/search'
            and not re.search(r'token|password|unsubscribe|email|auth', parts.query, re.I)):
        return value
    return None


def parse_alert(email):
    lines = [line.strip() for line in email['text'].splitlines() if line.strip()]
    blocks, current, field = [], None, None
    for line in lines:
        match = LABEL.match(line)
        if match:
            key, value = LABELS[match[1].lower()], match[2].strip()
            if key == 'source_record_id':
                if current is not None:
                    blocks.append(current)
                current = {}
            if current is not None:
                # Repeated fields are ambiguous, never silently choose a deadline.
                if key in current:
                    current['_invalid'] = True
                current[key] = value
                field = key
        elif current is not None and field:
            # Only explicit multiline descriptions/requirements can consume text.
            if not current[field] or field in {'description', 'eligibility_requirements'}:
                current[field] = (current[field] + '\n' + line).strip()
    if current is not None:
        blocks.append(current)
    return [{**block, 'email_sha256': email['email_sha256'],
             'email_sent_at': email['email_sent_at']} for block in blocks]


def availability(payload):
    state = str(payload.get('status', '')).strip().casefold()
    if state in {'closed', 'cancelled', 'canceled', 'withdrawn', 'awarded', 'expired'}:
        return 'closed'
    # Missing status cannot be filled from an old alert's future deadline.
    return 'unknown'


class NYSCRConnector:
    name = 'nyscr'

    def __init__(self, settings, path=None):
        self.settings = settings
        self.path = path or settings.inbox_dir
        self.metadata = dict(access_method='local_eml', parser_version=1,
                             live_validation='unverified; representative NYSCR email required',
                             limit=settings.limit, files_processed=0, complete_window=False,
                             coverage='Only selected local emails; no portal refresh or amendment coverage',
                             documentation='https://www.nyscr.ny.gov/Home/Contracts')

    def records(self):
        paths = email_paths(self.path)
        selected, invalid = {}, []
        self.metadata.update(duplicates_skipped=0, email_records_seen=0)
        for path in paths:
            try:
                email = decode_email(path)
                records = parse_alert(email)
                if not records:
                    records = [{'_invalid': True}]
            except (OSError, ValueError, UnicodeError, LookupError):
                records = [{'_invalid': True}]
            self.metadata['files_processed'] += 1
            for row in records:
                self.metadata['email_records_seen'] += 1
                key = row.get('source_record_id')
                if key in selected:
                    previous = selected[key]
                    if row == previous:
                        self.metadata['duplicates_skipped'] += 1
                        continue
                    old_date, new_date = previous.get('email_sent_at'), row.get('email_sent_at')
                    if old_date and new_date and datetime.fromisoformat(old_date) != datetime.fromisoformat(new_date):
                        if datetime.fromisoformat(new_date) > datetime.fromisoformat(old_date):
                            selected[key] = row
                        self.metadata['duplicates_skipped'] += 1
                    else:
                        # Conflicting undated/equal-time copies need human selection.
                        selected[key] = {'_invalid':True}
                    continue
                if len(selected) + len(invalid) >= self.settings.record_limit:
                    self.metadata['limit_reached'] = True
                    if self.settings.exhaustive:
                        raise ConnectorError('NYSCR safety ceiling reached; no partial email batch imported; select a smaller complete batch')
                    yield from selected.values()
                    yield from invalid
                    return
                if key:
                    selected[key] = row
                else:
                    invalid.append(row)
        self.metadata.update(local_batch_complete=True, limit_reached=False)
        yield from selected.values()
        yield from invalid

    def normalize(self, record, retrieved_at):
        if record.get('_invalid') or not re.fullmatch(r'\d{7}', record.get('source_record_id', '')):
            raise ValueError('Unsupported NYSCR alert layout or CR number')
        url = official_url(record.get('notice_url'))
        if not record.get('title') or not url:
            raise ValueError('NYSCR alert needs explicit title and official ad URL')
        kind = {'rfp':'RFP', 'rfq':'RFQ', 'ifb':'IFB', 'rfi':'RFI',
                'award':'award', 'subcontract':'subcontract',
                'small purchase':'small_purchase'}.get(str(record.get('procurement_type', '')).casefold(), 'unknown')
        ad_type = str(record.get('ad_type', '')).casefold()
        if str(record.get('status', '')).casefold() == 'awarded' or re.match(r'notice of award\b', record['title'], re.I):
            kind = 'award'
        elif 'sole/single source' in ad_type or 'exempt from advertising' in ad_type:
            kind = 'administrative'
        elif 'requests for information' in ad_type:
            kind = 'RFI'
        elif 'grant' in ad_type:
            kind = 'administrative'
        description = record.get('description', '')
        if record.get('eligibility_requirements'):
            description += '\nEligibility requirements: ' + record['eligibility_requirements']
        canonical = {**record, 'notice_url':url, 'description':description, 'opportunity_type':kind,
                     'published_at':source_date(record.get('published_at')),
                     'due_at':source_date(record.get('due_at'))}
        result = normalize_record(canonical, self.name, retrieved_at)
        warnings = json.loads(result.warnings) + [
            'Local alert snapshot; live email layout unverified; verify current notice and amendments',
            'Email sender is not authenticated; import only notifications you trust']
        return replace(result, published_text=clean(record.get('published_at')),
                       due_text=clean(record.get('due_at')),
                       source_payload=json.dumps(record, sort_keys=True, ensure_ascii=False),
                       warnings=json.dumps(warnings))
