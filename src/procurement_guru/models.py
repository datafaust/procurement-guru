from dataclasses import dataclass
from datetime import datetime, timezone


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Opportunity:
    source: str
    source_record_id: str
    identity_key: str
    title: str
    agency: str | None
    notice_url: str | None
    solicitation_id: str | None
    description: str
    opportunity_type: str
    published_at: str | None
    due_at: str | None
    due_precision: str
    source_timezone: str
    published_text: str | None
    due_text: str | None
    location: str | None
    retrieved_at: str
    source_payload: str
    warnings: str


def status(opportunity: dict, now: datetime | None = None) -> tuple[str, str]:
    """Compute status at read time, so persisted notices cannot stay falsely open."""
    from zoneinfo import ZoneInfo
    import json

    now = now or datetime.now(timezone.utc)
    kind = opportunity['opportunity_type']
    if kind == 'award':
        return 'closed', 'partner_intel'
    if opportunity.get('source') == 'sam':
        payload = json.loads(opportunity['source_payload'])
        if (str(payload.get('active', '')).casefold() == 'no' or
                str(payload.get('status', '')).casefold() in {'cancelled', 'canceled', 'archived', 'inactive', 'deleted'} or kind == 'cancelled'):
            return 'closed', 'monitor'
    from procurement_guru.connectors.registry import source_availability
    availability = source_availability(opportunity)
    if availability == 'closed':
        return 'closed', 'monitor'
    action = 'monitor' if kind in {'RFI', 'sources_sought', 'presolicitation', 'special_notice', 'intent_to_award', 'amendment'} else 'unknown'
    due = opportunity.get('due_at')
    if not due:
        return 'unknown', action
    if opportunity['due_precision'] == 'date':
        if opportunity['source_timezone'] == 'unknown':
            today = now.astimezone(timezone.utc).date()
            deadline = datetime.fromisoformat(due).date()
            # Without a source zone, avoid declaring an exact cutoff near that day.
            if abs((deadline - today).days) <= 1:
                return 'unknown', action
        else:
            today = now.astimezone(ZoneInfo(opportunity['source_timezone'])).date()
        deadline = datetime.fromisoformat(due).date()
        # Date-only deadlines remain uncertain throughout the due day.
        state = 'closed' if deadline < today else 'open' if deadline > today else 'unknown'
    else:
        state = 'closed' if datetime.fromisoformat(due) <= now else 'open'
    if availability == 'unknown' and state != 'closed':
        state = 'unknown'
    bid_types = {'RFP', 'RFQ', 'small_purchase', 'subcontract', 'bid', 'IFB', 'solicitation', 'combined_synopsis'}
    if state == 'open' and kind in bid_types:
        action = 'bid'
    return state, action
