from collections.abc import Iterator
from typing import Protocol
from procurement_guru.models import Opportunity


class ConnectorError(Exception):
    """Source retrieval failed; earlier pages may have been persisted."""


class QuotaExhausted(ConnectorError):
    """Verified request allowance or server quota reached."""


class UpstreamUnavailable(ConnectorError):
    """Required credentials or supported upstream access unavailable."""


def scope_dates(settings, today):
    """Inclusive calendar bounds; preserve each source's timezone convention."""
    from datetime import date, timedelta
    end = date.fromisoformat(settings.end_date) if settings.end_date else today
    start = date.fromisoformat(settings.start_date) if settings.start_date else end - timedelta(days=settings.days)
    if start > end:
        raise ValueError('scope date range is reversed')
    return start, end


class Connector(Protocol):
    name: str
    metadata: dict

    def records(self) -> Iterator[object]: ...
    def normalize(self, record: object, retrieved_at: str) -> Opportunity: ...
