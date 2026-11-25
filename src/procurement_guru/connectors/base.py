from collections.abc import Iterator
from typing import Protocol
from procurement_guru.models import Opportunity


class ConnectorError(Exception):
    """Source retrieval failed; earlier pages may have been persisted."""


class Connector(Protocol):
    name: str
    metadata: dict

    def records(self) -> Iterator[object]: ...
    def normalize(self, record: object, retrieved_at: str) -> Opportunity: ...
