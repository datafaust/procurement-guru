"""Validated, fingerprinted TOML business rules; no inferred qualifications."""
from dataclasses import dataclass
import hashlib
from importlib.resources import files
import json
import math
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class Profile:
    data: dict
    fingerprint: str


def load_profile(path: str | None = None) -> Profile:
    text = Path(path).read_text() if path else files('procurement_guru').joinpath('default_profile.toml').read_text()
    data = tomllib.loads(text)
    if not isinstance(data.get('business_name'), str) or not data['business_name'].strip():
        raise ValueError('profile business_name must be nonempty text')
    if not isinstance(data.get('version'), str) or not data['version'].strip():
        raise ValueError('profile version must be nonempty text')
    for section in ('thresholds', 'business', 'qualifications', 'notice_reviews', 'evidence', 'technical_evidence'):
        if not isinstance(data.get(section, {}), dict):
            raise ValueError(f'profile {section} must be a TOML table')
    for section in ('groups', 'negative_groups'):
        if not isinstance(data.get(section, []), list) or any(not isinstance(g, dict) for g in data.get(section, [])):
            raise ValueError(f'profile {section} must be an array of tables')
    thresholds = data.get('thresholds', {})
    values = [thresholds.get(key) for key in ('moderate', 'high')]
    if any(type(v) is not int or not 1 <= v <= 100 for v in values) or values[0] >= values[1]:
        raise ValueError('thresholds require 1 <= moderate < high <= 100')
    if not data.get('groups'):
        raise ValueError('profile requires positive groups')
    for group in data['groups'] + data.get('negative_groups', []):
        if not isinstance(group.get('name'), str) or not group['name'].strip():
            raise ValueError('keyword group requires a name')
        for key in ('weight', 'cap'):
            v = group.get(key)
            if type(v) not in (float, int) or not math.isfinite(v) or not 0 < v <= 100:
                raise ValueError('group weight/cap must be finite and in (0,100]')
        if not isinstance(group.get('terms'), list) or not group['terms'] or any(
                not isinstance(t, str) or not t.strip() for t in group['terms']):
            raise ValueError('group terms must be nonempty strings')
        if len({t.casefold() for t in group['terms']}) != len(group['terms']):
            raise ValueError('duplicate group terms')
        strong = group.get('strong_terms', [])
        if not isinstance(strong, list) or any(t not in group['terms'] for t in strong):
            raise ValueError('strong_terms must be a subset of group terms')
        if strong:
            v = group.get('strong_weight')
            if type(v) not in (float, int) or not math.isfinite(v) or not 0 < v <= group['cap']:
                raise ValueError('strong_weight must be positive and bounded by group cap')
    technical = data.get('technical_evidence', {})
    for key in ('naics', 'psc', 'commercial_terms', 'custom_work_terms', 'investigation_terms'):
        values = technical.get(key, [])
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError(f'technical_evidence {key} must contain nonempty strings')
    for key, maximum in [('code_weight', 5), ('code_cap', 10), ('commercial_penalty', 50), ('commercial_cap', 35)]:
        value = technical.get(key, 0)
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError(f'technical_evidence {key} must be an integer in [0,{maximum}]')
    qualifications = data.get('qualifications', {})
    if any(v not in ('met', 'not_met', 'unknown') for v in qualifications.values()):
        raise ValueError('qualifications must be met/not_met/unknown; absent means unknown')
    business = data.get('business', {})
    if type(business.get('team_size')) is not int or business['team_size'] < 1:
        raise ValueError('business team_size must be a positive integer')
    for key in ('subcontracting_possible', 'include_remote_us'):
        if type(business.get(key)) is not bool:
            raise ValueError(f'business {key} must be boolean')
    for key in ('preferred_regions', 'company_past_performance', 'individual_experience',
                'financial_constraints', 'operational_constraints'):
        if not isinstance(business.get(key), list) or any(not isinstance(v, str) for v in business[key]):
            raise ValueError(f'business {key} must be a list of strings')
    phrases = data.get('evidence', {}).get('boilerplate_phrases', [])
    if not isinstance(phrases, list):
        raise ValueError('boilerplate_phrases must be a list')
    for term in phrases:
        if not isinstance(term, str) or not term.strip():
            raise ValueError('boilerplate phrases must be nonempty strings')
    for review in data.get('notice_reviews', {}).values():
        if not isinstance(review, dict):
            raise ValueError('notice review must be a TOML table')
        fingerprint = review.get('content_fingerprint', '')
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in '0123456789abcdef' for c in fingerprint):
            raise ValueError('notice review requires current content_fingerprint (64 lowercase hex digits)')
        if type(review.get('complete', False)) is not bool or not isinstance(review.get('evidence'), str) or not review['evidence'].strip():
            raise ValueError('notice review requires evidence and boolean complete')
        requirements = review.get('requirements', [])
        if not isinstance(requirements, list):
            raise ValueError('requirements must be an array of tables')
        for requirement in requirements:
            if not isinstance(requirement, dict) or any(
                    not isinstance(requirement.get(k), str) or not requirement[k].strip()
                    for k in ('qualification', 'evidence')):
                raise ValueError('verified requirement requires qualification and evidence')
            if type(requirement.get('nonwaivable', False)) is not bool:
                raise ValueError('nonwaivable must be boolean')
            if requirement.get('timing') not in ('proposal', 'award', 'unknown'):
                raise ValueError('requirement timing must be proposal/award/unknown')
    if 'federal_discovery' in data:
        from procurement_guru.config import SAMSettings
        discovery = data['federal_discovery']
        if not isinstance(discovery, dict) or set(discovery) - {'ptypes', 'naics', 'psc', 'state', 'zip'}:
            raise ValueError('invalid federal_discovery configuration')
        SAMSettings(**discovery)
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return Profile(data, fingerprint)
