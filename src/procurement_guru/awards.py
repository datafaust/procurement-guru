"""Small award-intelligence projection over existing provenance and human reviews.

No money totals: master agreements, releases and amendments can overlap. Source
adapters supply award facts; assessments retain the established scoring rules.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from procurement_guru.assessment import assess, stale
from procurement_guru.connectors.checkbook import text

CAUTION = ('Funded contractor prospects, not active solicitations. An award or recorded subcontract '
           'does not establish available subcontracting work or budget. Values are not summed; '
           'master agreements and child contracts may overlap. Exact-name groups without vendor IDs '
           'are provisional and require identity verification. A positive contract ceiling alone does not prove funded work; '
           'check actual spending. Recorded subcontract evidence may be historical.')


def money(value):
    value = text(value)
    if value is None:
        return None
    try:
        number = Decimal(value.replace(',','').removeprefix('$'))
        return str(number) if number.is_finite() else None
    except InvalidOperation:
        return None


def version(row):
    try:
        return int(row.get('prime_contract_version', ''))
    except (ValueError, TypeError):
        return -1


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


def subcontracting_leads(db, profile, limit=20, now=None):
    now = now or datetime.now(timezone.utc)
    groups = {}
    for row in db.all('checkbook'):
        # Use highest published amendment version; never add repeated transaction amounts.
        observations = [json.loads(o[0]) for o in db.connection.execute(
            'SELECT source_payload FROM observations WHERE opportunity_id=? ORDER BY id', (row['id'],))]
        if not observations:
            observations = [json.loads(row['source_payload'])]
        observations = [transaction for p in observations for transaction in p.get('_transactions',[p])]
        highest = max(version(p) for p in observations)
        latest = [p for p in observations if version(p) == highest]
        payload = latest[-1]
        facts = award_facts(payload)
        evidence_row = {**row, 'title':facts['purpose'] or facts['contract_id'],
                        'description':facts['purpose'] or '',
                        'source_payload':json.dumps(payload,sort_keys=True,ensure_ascii=False)}
        a = db.assessment(row['id'])
        if not a or stale(a,evidence_row,profile,now):
            a = assess(evidence_row,profile,now)  # Read-only projection; no scoring changes.
        if not a['positive_matches'] or a['technical_score'] <= 0:
            continue
        subcontracts = {}
        for p in latest:
            name = text(p.get('sub_vendor'))
            reference = text(p.get('sub_contract_reference_id'))
            if name or reference:
                subcontracts[reference or name] = {k:v for k,v in p.items() if k.startswith('sub_')}
        facts.update(opportunity_id=row['id'], source=row['source'], source_url=row['notice_url'],
            retrieved_at=row['retrieved_at'], technical_score=a['technical_score'],
            alignment=a['positive_matches'], relevance=a['relevance'],
            subcontracts=list(subcontracts.values()), review_state=row['review_state'],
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
                f'  Subcontract indicator: {md(c["subcontract_indicator"])}; recorded subcontracts: {len(c["subcontracts"])}; evidence: {md(json.dumps(c["subcontracts"],ensure_ascii=False) if c["subcontracts"] else None)}.',
                f'  Review: {md(c["review_state"])}; notes: {md(c["notes"])}; next action: {md(c["next_action"] or "Verify contractor identity, current scope and teaming fit manually")}.',
                f'  [Official contract search](<{c["source_url"]}>); retrieved: {md(c["retrieved_at"])}.']
        lines.append('')
    return '\n'.join(lines) + '\n'
