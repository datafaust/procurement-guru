"""Keep tests independent of developer credentials and local dotenv files."""
import pytest


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    for name in ('SAM_API_KEY', 'SOCRATA_APP_TOKEN', 'PROCUREMENT_GURU_DB',
                 'PROCUREMENT_GURU_CONFIG', 'PROCUREMENT_GURU_PROFILE',
                 'PYTHON_DOTENV_DISABLED'):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / 'test.env'
    path.write_text('')
    monkeypatch.setenv('PROCUREMENT_GURU_ENV_FILE', str(path))
