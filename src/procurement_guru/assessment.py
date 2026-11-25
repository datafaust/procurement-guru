"""Deterministic notice triage. Relevance is never a comprehensive bid score."""
from datetime import datetime, timezone
import hashlib
import json
import re

from procurement_guru.models import status

ENGINE_VERSION = '3.2'
ELIGIBLE = 'ELIGIBLE FOR FURTHER REVIEW'
MANUAL = 'REQUIRES MANUAL REVIEW'
DISQUALIFIED = 'CONFIRMED DISQUALIFICATION'
BID_TYPES = {'RFP', 'RFQ', 'IFB', 'small_purchase', 'subcontract', 'solicitation', 'combined_synopsis'}


def matches(term: str, text: str) -> bool:
    # Alphanumeric boundaries avoid R in 'repair', SQL in 'NoSQL', AI in 'mail'.
    pattern = r'(?<!\w)' + r'[\s-]+'.join(re.escape(p) for p in re.split(r'[\s-]+', term.strip())) + r'(?!\w)'
    return bool(re.search(pattern, text, re.IGNORECASE))


def classify(row: dict) -> tuple[str, str]:
    payload = json.loads(row['source_payload'])
    if row['source'] == 'world_bank':
        from procurement_guru.connectors.world_bank import classify as world_bank_classify
        return world_bank_classify(payload), 'World Bank explicit notice type; general notices are upcoming procurement intelligence'
    if row['source'] == 'passport':
        from procurement_guru.connectors.passport import classify as passport_classify
        return passport_classify(payload), 'PASSPort lifecycle and explicit procurement method (AM72 distinguished from research RFI)'
    if row['source'] == 'nyscr' and row['opportunity_type'] != 'unknown':
        return row['opportunity_type'], 'explicit NYSCR alert type; local snapshot requires verification'
    if row['source'] == 'sam':
        from procurement_guru.connectors.sam_gov import classify as federal_classify
        return federal_classify(payload), 'SAM current notice type and conservative title hints'
    notice = str(payload.get('type_of_notice_description', '')).casefold()
    method = str(payload.get('selection_method_description', ''))
    title = row['title']
    # Authoritative notice intent takes precedence over selection method/title acronyms.
    if notice == 'award' or row['opportunity_type'] == 'award':
        return 'award', 'source notice is an award'
    if notice in {'intent to award', 'intent to negotiate', 'vendor list'}:
        return 'administrative', f'source notice: {notice}'
    for term, kind in [('public hearing', 'administrative'), ('pre-solicitation', 'administrative'),
                       ('amendment', 'amendment'), ('addendum', 'amendment'), ('correction', 'amendment')]:
        if matches(term, title + ' ' + notice):
            return kind, f'notice/title contains {term}'
    from procurement_guru.connectors.registry import SOCRATA_DATASETS
    dataset = SOCRATA_DATASETS.get(row['source'])
    if dataset and dataset.type_field and row['opportunity_type'] != 'unknown':
        return row['opportunity_type'], 'source solicitation type field'
    # Do not classify from arbitrary instructions in the description.
    text = title + ' ' + method
    for terms, kind in [(['request for information', 'RFI'], 'RFI'),
                        (['sources sought'], 'sources_sought'),
                        (['subcontracting opportunity', 'subcontract solicitation'], 'subcontract'),
                        (['request for proposal', 'request for proposals', 'RFP', 'competitive sealed proposals'], 'RFP'),
                        (['request for quote', 'request for quotations', 'request for quotation', 'request for qualifications', 'RFQ'], 'RFQ'),
                        (['invitation for bids', 'IFB', 'competitive sealed bids', 'public bid'], 'IFB'),
                        (['small purchase'], 'small_purchase')]:
        if any(matches(t, text) for t in terms):
            return kind, f'title/selection method matches {kind}'
    original = row['opportunity_type']
    if original not in {'unknown', 'other'}:
        return ('IFB' if original == 'bid' else original), 'original normalized source classification'
    return 'unknown', 'insufficient classification evidence'


def content_fingerprint(row: dict) -> str:
    # Retrieval timestamps deliberately excluded: unchanged refreshes do not invalidate.
    fields = ('title', 'description', 'agency', 'opportunity_type', 'published_at', 'due_at',
              'due_precision', 'source_timezone', 'notice_url', 'source_payload', 'warnings', 'location')
    content = {k: row.get(k) for k in fields}
    if row.get('source') == 'undp':
        payload = json.loads(row['source_payload'])
        # Detail provenance/cache state is retained in SQLite, but is not notice content.
        # URL/reference remain in the listing payload; scope remains in description.
        payload.pop('detail_metadata', None)
        payload.pop('detail_enriched', None)
        content['source_payload'] = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def assess(row: dict, profile, now: datetime | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    kind, class_reason = classify(row)
    state, action = status({**row, 'opportunity_type': kind}, now)
    text = row['title'] + '\n' + row['description']
    positive, negative = [], []
    for key, output in [('groups', positive), ('negative_groups', negative)]:
        for group in profile.data.get(key, []):
            hits = [term for term in group['terms'] if matches(term, text)]
            # Nested synonyms are one signal, not independent corroboration.
            terms = [t for t in hits if not any(t != other and matches(t, other) for other in hits)]
            if terms:
                strong = [t for t in group.get('strong_terms', []) if matches(t, text)]
                output.append({'service_area': group['name'], 'terms': terms,
                               'strong_terms': strong,
                               'contribution': min(group['cap'], max(group['weight'] * len(terms),
                                                   group.get('strong_weight', 0) if strong else 0))})
    keyword_score = min(100, sum(g['contribution'] for g in positive))
    discovery = profile.data.get('technical_evidence', {})
    payload = json.loads(row['source_payload'])
    code_matches = []
    # Only structured federal fields, never codes embedded in titles or descriptions.
    if row['source'] == 'sam':
        for field, key in [('naicsCode', 'naics'), ('classificationCode', 'psc')]:
            code = str(payload.get(field) or '').upper()
            if code in discovery.get(key, []):
                code_matches.append({'field': field, 'code': code, 'source_url': row['notice_url']})
    code_support = min(discovery.get('code_cap', 10), len(code_matches) * discovery.get('code_weight', 5)) if positive else 0
    raw = min(100, keyword_score + code_support)
    commercial = [t for t in discovery.get('commercial_terms', []) if matches(t, text)]
    custom = [t for t in discovery.get('custom_work_terms', []) if matches(t, text)]
    # Product procurement is low priority unless explicit delivery work is also present.
    commercial_cap = discovery.get('commercial_cap', 25) if commercial and not custom else 100
    penalty = min(raw / 2, sum(g['contribution'] for g in negative) +
                  (discovery.get('commercial_penalty', 20) if commercial else 0))
    before_cap = round(max(0, raw - penalty))
    score = min(commercial_cap, before_cap)
    thresholds = profile.data['thresholds']
    boilerplate = any(matches(t, row['description']) for t in profile.data.get('evidence', {}).get('boilerplate_phrases', []))
    sparse = not row['description'].strip() or boilerplate
    hints = [t for t in discovery.get('investigation_terms', []) if matches(t, text)]
    completeness = 'sparse' if sparse else 'scope_text_present'
    relevance = ('HIGH RELEVANCE' if score >= thresholds['high']
                 else 'MODERATE RELEVANCE' if score >= thresholds['moderate']
                 else 'INSUFFICIENT INFORMATION' if sparse and not negative and not commercial
                 else 'LOW RELEVANCE' if score else 'IRRELEVANT')
    investigation = ('scope_check' if sparse and not commercial and (positive or (code_matches and hints))
                     else 'metadata_check' if sparse and not commercial and (code_matches or hints)
                     else 'routine')
    missing = ['budget not stated/validated', 'scope and small-team feasibility unverified',
               'company past performance fit unverified']
    for field, label in [('due_at', 'response deadline not stated'), ('description', 'description not stated'),
                         ('notice_url', 'source link not stated'), ('agency', 'agency not stated')]:
        if not row.get(field):
            missing.append(label)
    evidence, blockers, concerns = [], [], []
    if sparse:
        missing.append('scope evidence incomplete; title/codes are discovery signals only')
    if investigation != 'routine':
        missing.append('investigation indicator is not evidence of eligibility, capacity or subcontract availability')
    if commercial:
        concerns.append('Commercial product/licensing evidence; verify whether custom services are actually included')
    if boilerplate:
        missing.append('source description may be portal instructions rather than scope')
    # Do not confuse award closure with expiration.
    deadline_state = status({**row, 'source': 'deadline_only', 'opportunity_type': 'unknown'}, now)[0]
    if row['source'] == 'sam' and state == 'closed' and kind != 'award':
        blockers.append('Source marks notice inactive, archived or cancelled' if deadline_state != 'closed' else 'Notice closed')
        payload = json.loads(row['source_payload'])
        evidence.append({'finding': 'not_met', 'evidence': f'SAM source availability: active={payload.get("active")}; status={payload.get("status")}; classification={kind}',
                         'source_url': row['notice_url']})
    from procurement_guru.connectors.registry import source_availability, SOCRATA_DATASETS
    availability = source_availability(row)
    if availability == 'closed':
        blockers.append('Source marks solicitation closed, cancelled or indefinitely postponed')
        dataset = SOCRATA_DATASETS.get(row['source'])
        payload = json.loads(row['source_payload'])
        keys = (dataset.status_field, dataset.cancellation_field) if dataset else ('notice_status',) if row['source'] == 'world_bank' else ('status',)
        source_status = '; '.join(f'{key}={payload.get(key)}' for key in keys if key)
        evidence.append({'finding': 'not_met', 'evidence': source_status,
                         'source_url': row['notice_url']})
    elif availability == 'unknown' and row['source'] != 'nyscr':
        missing.append('Source availability status missing or unrecognized; verify current notice')
    if row['source'] == 'passport':
        missing.append('PASSPort snapshot; QTB registration pending/unverified, full package eligibility and current availability need review')
        for key in ('status', 'procurement_method'):
            value = json.loads(row['source_payload']).get(key)
            if value:
                evidence.append({'finding':'unknown', 'evidence':f'{key}: {value}', 'source_url':row['notice_url']})
        if 'm/wbe' in str(json.loads(row['source_payload']).get('procurement_method', '')).casefold():
            concerns.append('M/WBE procurement method; certification, applicability and timing unverified')
    if row['source'] == 'nyscr':
        missing.append('Local email snapshot; current availability, amendments and eligibility require official notice review')
        payload = json.loads(row['source_payload'])
        for key in ('eligibility_requirements', 'ad_type'):
            if payload.get(key):
                evidence.append({'finding':'unknown', 'evidence':f'{key}: {payload[key]}', 'source_url':row['notice_url']})
    if row['source'] == 'world_bank':
        missing.append('US-based contractor eligibility, local presence, language, individual-versus-firm selection and remote delivery unverified')
    if row['source'] in {'delaware', 'montgomery'}:
        missing.append('work geography, remote eligibility and local vendor restrictions unverified')
    if row['source'] == 'montgomery':
        payload = json.loads(row['source_payload'])
        if str(payload.get('lsbrpindicator', '')).casefold() == 'y':
            concerns.append('Local Small Business Reserve Program flagged; QTB qualification, applicability and timing unknown')
            evidence.append({'finding': 'unknown', 'evidence': 'lsbrpindicator=Y (Local Small Business Reserve Program)',
                             'source_url': row['notice_url']})
    if deadline_state == 'closed':
        blockers.append('Published response deadline has passed')
        evidence.append({'finding': 'not_met', 'evidence': row['due_at'], 'source_url': row['notice_url']})
    review = profile.data.get('notice_reviews', {}).get(f"{row['source']}:{row['source_record_id']}", {})
    if review and review.get('content_fingerprint') != content_fingerprint(row):
        concerns.append('Configured human eligibility review does not match current notice content')
        review = {}
    if review:
        evidence.append({'finding': 'human_review', 'evidence': review['evidence'],
                         'source_url': row['notice_url'], 'complete': review.get('complete', False)})
    for requirement in review.get('requirements', []):
        finding = profile.data.get('qualifications', {}).get(requirement['qualification'], 'unknown')
        evidence.append({**requirement, 'finding': finding, 'source_url': row['notice_url']})
        if finding == 'not_met' and requirement.get('nonwaivable') and requirement['timing'] == 'proposal':
            blockers.append(f"Verified unmet proposal requirement: {requirement['qualification']}")
        elif finding != 'met':
            concerns.append(f"Check {requirement['qualification']} ({finding}, required at {requirement['timing']})")
    if row['source'] == 'sam':
        payload = json.loads(row['source_payload'])
        code = str(payload.get('typeOfSetAside') or payload.get('setAsideCode') or '').upper()
        qualification = {
            'SBA': 'small_business', 'SBP': 'small_business', '8A': '8a', '8AN': '8a',
            'HZC': 'hubzone', 'HZS': 'hubzone', 'WOSB': 'wosb', 'WOSBSS': 'wosb',
            'EDWOSB': 'edwosb', 'EDWOSBSS': 'edwosb', 'SDVOSBC': 'sdvosb', 'SDVOSBS': 'sdvosb',
        }.get(code)
        label = payload.get('typeOfSetAsideDescription') or payload.get('setAside') or code
        if code or label:
            finding = profile.data.get('qualifications', {}).get(qualification, 'unknown') if qualification else 'unknown'
            evidence.append({'qualification': qualification or 'set_aside_manual_check', 'finding': finding,
                             'evidence': f'SAM set-aside {code}: {label}; proposal timing/waivers must be checked',
                             'source_url': row['notice_url']})
            if finding != 'met':
                concerns.append(f'Set-aside qualification {qualification or code}: {finding}; verify applicability and timing')
        # These are missing checks, never inferred notice-level mandatory requirements.
        missing.extend(['SAM registration/UEI and proposal-versus-award timing unverified',
                        'clearance, contract vehicle, staffing, geography and minimum past performance not comprehensively checked'])
        if not row.get('location'):
            missing.append('place of performance and remote eligibility unknown')
    # Keyword hints are review flags only; negation, exceptions and timing need a human.
    for term in ('certified', 'certification', 'clearance', 'must', 'required', 'authorized reseller',
                 'pre-qualified', 'staffing', 'contract vehicle', 'insurance', 'M/WBE',
                 '8(a)', 'HUBZone', 'WOSB', 'SDVOSB', 'SAM registration', 'past performance', 'onsite'):
        if matches(term, text):
            hit = re.search(r'[^.!?\n]*' + re.escape(term) + r'[^.!?\n]*', text, re.IGNORECASE)
            concerns.append(f'Possible restriction ({term}); verify wording, timing and exceptions')
            evidence.append({'finding': 'unknown', 'evidence': hit.group(0).strip()[:500] if hit else term,
                             'source_url': row['notice_url']})
    complete = review.get('complete', False)
    if not complete:
        missing.append('mandatory requirements not comprehensively checked; absence of a match is not eligibility')
    if state != 'open':
        concerns.append(f'Notice status is {state}')
    if kind not in BID_TYPES:
        concerns.append('Not a confirmed active solicitation; amendment scope must be checked separately')
    concerns.extend(g['service_area'] + ': ' + ', '.join(g['terms']) for g in negative)
    unresolved = any(e.get('qualification') and e['finding'] != 'met' for e in evidence)
    eligibility = (DISQUALIFIED if blockers else
                   ELIGIBLE if complete and not unresolved and state == 'open' and kind in BID_TYPES
                   and row['description'] and row['notice_url'] and not negative else MANUAL)
    next_action = ('Do not bid on this notice; inspect exclusion evidence' if blockers else
                   'Inspect solicitation package, scope, eligibility and deadline; consider a subcontracting role'
                   if kind in BID_TYPES else 'Review as market/partner intelligence; verify any linked solicitation')
    return {'assessed_at': now.isoformat(), 'engine_version': ENGINE_VERSION,
            'profile_version': profile.data['version'], 'profile_fingerprint': profile.fingerprint,
            'content_fingerprint': content_fingerprint(row), 'assessment_day': now.astimezone(timezone.utc).date().isoformat(),
            'classification': kind, 'classification_reason': class_reason,
            'original_classification': row['opportunity_type'],
            'source_classification': {k: json.loads(row['source_payload']).get(k) for k in
                                      ('type_of_notice_description', 'selection_method_description', 'category_description', 'type', 'baseType', 'active', 'status')},
            'status': state, 'actionability': action, 'expired': deadline_state == 'closed',
            'technical_score': score, 'relevance': relevance, 'positive_matches': positive,
            'evidence_completeness': completeness, 'investigation_priority': investigation,
            'investigation_hints': hints, 'code_evidence': code_matches, 'code_support': code_support,
            'commercial_matches': commercial, 'commercial_score_reduction': before_cap - score,
            'keyword_score': keyword_score,
            'negative_matches': negative, 'raw_positive_score': raw, 'negative_penalty': penalty,
            'service_areas': [g['service_area'] for g in positive], 'eligibility': eligibility,
            'eligibility_evidence': evidence, 'disqualifiers': blockers, 'concerns': concerns,
            'missing_information': missing, 'next_action': next_action,
            'criteria': {'technical': score, 'mandatory': None, 'capacity': None, 'financial': None,
                         'past_performance': None, 'time': None},
            'future_weights': {'technical': .30, 'mandatory': .25, 'capacity': .20, 'financial': .10,
                               'past_performance': .10, 'time': .05}, 'bid_no_bid_score': None}


def stale(assessment: dict, row: dict, profile, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return (assessment['engine_version'] != ENGINE_VERSION or
            assessment['profile_fingerprint'] != profile.fingerprint or
            assessment['content_fingerprint'] != content_fingerprint(row) or
            assessment['assessment_day'] != now.astimezone(timezone.utc).date().isoformat() or
            assessment['expired'] != (status({**row, 'source': 'deadline_only', 'opportunity_type': 'unknown'}, now)[0] == 'closed') or
            assessment['status'] != status({**row, 'opportunity_type': assessment['classification']}, now)[0])
