"""Canonical synthetic fixture adapter, independent of live source schemas."""
import json
from pathlib import Path
from procurement_guru.connectors.base import ConnectorError
from procurement_guru.models import Opportunity
from procurement_guru.normalize import normalize_record


class FixtureConnector:
    name = 'fixture'

    def __init__(self, path: str, limit: int = 100):
        self.path = Path(path)
        self.limit = limit
        self.metadata = {'access_method': 'local_fixture', 'limit': limit}

    def records(self):
        try:
            rows = json.loads(self.path.read_text())
        except (OSError, ValueError) as exc:
            raise ConnectorError('Cannot read fixture JSON array') from exc
        if not isinstance(rows, list):
            raise ConnectorError('Fixture must contain a JSON array')
        yield from rows[:self.limit]

    def normalize(self, record: object, retrieved_at: str) -> Opportunity:
        return normalize_record(record, self.name, retrieved_at)
