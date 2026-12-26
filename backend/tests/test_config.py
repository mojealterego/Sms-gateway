import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings, reveal_secret


def test_database_url_requires_asyncpg_dialect():
    settings = Settings(_env_file=None, database_url="postgresql+asyncpg://user:pass@db:5432/gateway")
    assert settings.database_url.startswith("postgresql+asyncpg://")


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://user:pass@db:5432/gateway",
        "postgres://user:pass@db:5432/gateway",
        "mysql://user:pass@db:3306/gateway",
        "postgresql+asyncpg://",
    ],
)
def test_database_url_rejects_incompatible_or_incomplete_dsn(database_url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=database_url)


def test_secret_settings_are_masked_and_reveal_explicitly():
    settings = Settings(_env_file=None, api_key="unit-test-secret")
    assert isinstance(settings.api_key, SecretStr)
    assert "unit-test-secret" not in str(settings.api_key)
    assert reveal_secret(settings.api_key) == "unit-test-secret"


def test_invalid_tenant_id_is_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, default_tenant_id="not-a-uuid")
