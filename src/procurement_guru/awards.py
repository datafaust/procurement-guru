"""Small award-intelligence projection over existing provenance and human reviews.

No money totals: master agreements, releases and amendments can overlap. Source
adapters supply award facts; assessments retain the established scoring rules.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from procurement_guru.assessment import assess, stale
from procurement_guru.db import SUGGESTION_EXCLUDED_STATES
from procurement_guru.connectors.checkbook import text

CAUTION = ('Funded contractor prospects, not active solicitations. An award or recorded subcontract '
           'does not establish available subcontracting work or budget. Values are not summed; '
           'master agreements and child contracts may overlap. Exact-name groups without vendor IDs '
           'are provisional and require identity verification. A positive contract ceiling alone does not prove funded work; '
           'check actual spending. Recorded subcontract observations include historical versions; current status is unknown. '
           'Repeated identical evidence within a prime version is shown once, with its retrieval timestamps.')


def money(value):
    value = text(value)
    if value is None:
        return None
    try:
        number = Decimal(value.replace(',','').removeprefix('$'))
        return str(number) if number.is_finite() else None
    except InvalidOperation:
        return None


def opportunity_value(source, payload):
    """Published amounts only; preserve source meaning rather than infer a budget."""
    if source == 'checkbook':
        value = payload.get('prime_contract_current_amount')
        label, currency = 'Current contract value', 'USD'
    elif source == 'sam':
        award = payload.get('award')
        value = award.get('amount') if isinstance(award, dict) else None
        label, currency = 'Award amount', 'USD'
    elif source == 'nyc':
        value = payload.get('contract_amount')
        label, currency = 'Reported contract amount', 'currency unverified'
    else:
        return None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    amount = money(value)
    if amount is None:
        return None
    return {'amount': format(Decimal(amount), ',f'), 'currency': currency, 'label': label}


def award_facts(payload):
    """Checkbook adapter; future sources can emit the same compact fact shape."""
    return dict(contract_id=text(payload.get('prime_contract_id')),
        contractor_name=text(payload.get('prime_vendor')),
        contractor_id=text(payload.get('prime_vendor_code')),  # Not currently returned by live API.
        agency=text(payload.get('prime_contracting_agency')),
        purpose=text(payload.get('prime_contract_purpose')),
        contract_value=money(payload.get('prime_contract_current_amount')),
        original_value=money(payload.get('prime_contract_original_amount')),
        spending=money(payload.get('prime_vendor_spent_to_date')),
        currency='USD', value_evidence='published Checkbook current/original amount and spent-to-date fields',
        performance_start=text(payload.get('prime_contract_start_date')),
        performance_end=text(payload.get('prime_contract_end_date')),
        registered_at=text(payload.get('prime_contract_registration_date')),
        contract_status=text(payload.get('_query_status')) or 'unknown',
        parent_contract_id=text(payload.get('parent_contract_id')),
        contract_version=text(payload.get('prime_contract_version')),
        subcontract_indicator=text(payload.get('contract_includes_sub_vendors')))


def subcontract_evidence(db, row):
    """Distinct versioned evidence, never a vendor count or additive budget."""
    observations = [dict(o) for o in db.connection.execute(
        'SELECT source_payload,retrieved_at FROM observations WHERE opportunity_id=? ORDER BY id',
        (row['id'],))] or [row]
    evidence = {}
    for observation in observations:
        payload = json.loads(observation['source_payload'])
        for transaction in payload.get('_transactions', [payload]):
            fields = {k:v for k,v in transaction.items() if k.startswith('sub_')}
            if not _substantive_subcontract(fields):
                continue
            prime_version = text(transaction.get('prime_contract_version'))
            # Names and even references alone cannot identify a unique observation.
            key = (prime_version, json.dumps(fields, sort_keys=True, ensure_ascii=False))
            item = evidence.setdefault(key, dict(fields,
                prime_contract_id=text(transaction.get('prime_contract_id')),
                prime_contract_version=prime_version, source=row['source'],
                source_url=row['notice_url'], retrieved_at=observation['retrieved_at'],
                retrieval_timestamps=[], current_status='unknown'))
            timestamp = observation['retrieved_at']
            if timestamp not in item['retrieval_timestamps']:
                item['retrieval_timestamps'].append(timestamp)
            item['retrieved_at'] = min(item['retrieval_timestamps'])
    return list(evidence.values())


def _substantive_subcontract(fields):
    """Require identifying/scope/date facts or nonzero money, not default flags.

    This gates the projection only: raw fields and the versioned evidence key
    remain untouched. Missing vendor/reference IDs do not rule out evidence.
    """
    placeholders = {'', '-', '--', '–', '—', 'n/a', 'na', 'none', 'null', 'unknown', 'not stated'}
    for key in ('sub_vendor', 'sub_vendor_code', 'sub_contract_reference_id',
                'sub_contract_purpose', 'sub_contract_start_date', 'sub_contract_end_date',
                'sub_contract_registration_date'):
        value = text(fields.get(key))
        if value and value.casefold() not in placeholders:
            return True
    for key in ('sub_contract_original_amount', 'sub_contract_current_amount',
                'sub_vendor_paid_to_date'):
        value = money(fields.get(key))
        if value is not None and Decimal(value) != 0:
            return True
    return False


def subcontracting_leads(db, profile, limit=20, now=None):
    now = now or datetime.now(timezone.utc)
    groups = {}
    for row in db.all('checkbook'):
        if row['review_state'] in SUGGESTION_EXCLUDED_STATES:
            continue
        # The normalized record is authoritative across Explorer, assessment and Leads.
        payload = json.loads(row['source_payload'])
        facts = award_facts(payload)
        a = db.assessment(row['id'])
        if not a or stale(a,row,profile,now):
            a = assess(row,profile,now)  # Read-only fallback; current persisted assessments are reused.
        if not a['positive_matches'] or a['technical_score'] <= 0:
            continue
        facts.update(opportunity_id=row['id'], source=row['source'], source_url=row['notice_url'],
            retrieved_at=row['retrieved_at'], technical_score=a['technical_score'],
            alignment=a['positive_matches'], relevance=a['relevance'],
            subcontracts=subcontract_evidence(db,row), review_state=row['review_state'],
            notes=row['notes'], next_action=row['next_action'],
            potentially_ongoing=_ongoing(facts,now.date().isoformat()))
        # Exact source names are a provisional research convenience, never a fuzzy entity merge.
        key = ('checkbook:vendor:' + facts['contractor_id'] if facts['contractor_id'] else
               'checkbook:name:' + facts['contractor_name'] if facts['contractor_name'] else
               'checkbook:contract:' + facts['contract_id'])
        group = groups.setdefault(key, dict(identity_key=key, contractor_name=facts['contractor_name'],
            contractor_id=facts['contractor_id'], identity_confidence='source identifier' if facts['contractor_id'] else 'provisional exact source name; verify identity', contracts=[]))
        group['contracts'].append(facts)
    output = list(groups.values())
    for group in output:
        group['contracts'].sort(key=lambda c:(c['technical_score'], c['potentially_ongoing'] is True, c['registered_at'] or '', c['contract_id']),reverse=True)
    output.sort(key=lambda g: max((c['technical_score'],c['potentially_ongoing'] is True,c['registered_at'] or '',g['identity_key']) for c in g['contracts']),reverse=True)
    return output[:limit]


def _ongoing(facts,today):
    start, end = facts['performance_start'], facts['performance_end']
    try:
        from datetime import date
        if not start or not end:
            return None
        date.fromisoformat(start); date.fromisoformat(end)
        return start <= today <= end
    except ValueError:
        return None


def render_leads(groups):
    from procurement_guru.report import md
    lines = ['## Subcontracting Leads', '', CAUTION, '']
    if not groups:
        lines.append('No technically aligned contractor prospects in the imported award evidence.')
    for group in groups:
        lines += [f'### {md(group["contractor_name"])}', '',
                  f'- Vendor identifier: {md(group["contractor_id"])}; identity: {md(group["identity_confidence"])}.']
        for c in group['contracts']:
            terms = '; '.join(', '.join(g['terms']) for g in c['alignment'])
            lines += [f'- Contract {md(c["contract_id"])} (local ID {c["opportunity_id"]}); agency: {md(c["agency"])}; version {md(c["contract_version"])}; parent {md(c["parent_contract_id"])}.',
                f'  Purpose/evidence: {md(c["purpose"])}; technical alignment {c["technical_score"]}/100: {md(terms)}.',
                f'  Current value: {md(c["contract_value"])} USD; original value: {md(c["original_value"])} USD; actual spent to date: {md(c["spending"])} USD (published source amounts).',
                f'  Performance: {md(c["performance_start"])} to {md(c["performance_end"])}; potentially ongoing: {c["potentially_ongoing"] if c["potentially_ongoing"] is not None else "unknown"}; registered: {md(c["registered_at"])}; source status: {md(c["contract_status"])}.',
                f'  Subcontract indicator: {md(c["subcontract_indicator"])}; recorded subcontract observations: {len(c["subcontracts"])}; evidence: {md(json.dumps(c["subcontracts"],ensure_ascii=False) if c["subcontracts"] else None)}.',
                f'  Review: {md(c["review_state"])}; notes: {md(c["notes"])}; next action: {md(c["next_action"] or "Verify contractor identity, current scope and teaming fit manually")}.',
                f'  [Official contract search](<{c["source_url"]}>); retrieved: {md(c["retrieved_at"])}.']
        lines.append('')
    return '\n'.join(lines) + '\n'
