"""Keep tests independent of developer credentials and local dotenv files."""
import socket

import pytest


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    for name in ('SAM_API_KEY', 'SOCRATA_APP_TOKEN', 'PROCUREMENT_GURU_DB',
                 'PROCUREMENT_GURU_CONFIG', 'PROCUREMENT_GURU_PROFILE',
                 'PROCUREMENT_GURU_ALLOWED_HOSTS',
                 'PYTHON_DOTENV_DISABLED', 'DELAWARE_SOCRATA_APP_TOKEN',
                 'MONTGOMERY_SOCRATA_APP_TOKEN', 'PROCUREMENT_GURU_REVISION'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv('PROCUREMENT_GURU_MAINTENANCE_FILE', raising=False)
    path = tmp_path / 'test.env'
    path.write_text('')
    monkeypatch.setenv('PROCUREMENT_GURU_ENV_FILE', str(path))


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch):
    """Connectors must use recorded fixtures/fakes, including in worker threads."""
    def blocked(*args, **kwargs):
        raise AssertionError('Tests must mock network integrations')
    monkeypatch.setattr(socket.socket, 'connect', blocked)
    monkeypatch.setattr(socket.socket, 'connect_ex', blocked)
    monkeypatch.setattr(socket, 'getaddrinfo', blocked)
