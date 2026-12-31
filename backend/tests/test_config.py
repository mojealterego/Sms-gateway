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


def test_rabbitmq_url_accepts_amqp_and_amqps():
    from app.config import Settings

    base = {
        "database_url": "postgresql+asyncpg://user:pass@db:5432/gateway",
        "redis_url": "redis://redis:6379/0",
    }
    assert Settings(**base, rabbitmq_url="amqp://user:pass@rabbit:5672/").rabbitmq_url.startswith("amqp://")
    assert Settings(**base, rabbitmq_url="amqps://user:pass@rabbit:5671/").rabbitmq_url.startswith("amqps://")


def test_rabbitmq_url_rejects_invalid_scheme_and_missing_host():
    import pytest
    from pydantic import ValidationError
    from app.config import Settings

    base = {
        "database_url": "postgresql+asyncpg://user:pass@db:5432/gateway",
        "redis_url": "redis://redis:6379/0",
    }
    with pytest.raises(ValidationError):
        Settings(**base, rabbitmq_url="http://rabbit:5672/")
    with pytest.raises(ValidationError):
        Settings(**base, rabbitmq_url="amqp:///")


def _valid_production_settings():
    return {
        "app_env": "production",
        "database_url": "postgresql+asyncpg://user:pass@db:5432/gateway",
        "redis_url": "rediss://user:pass@redis:6379/0",
        "rabbitmq_url": "amqps://sms-worker:" + ("R" * 40) + "@rabbit:5671/",
        "api_key": "A" * 40,
        "internal_callback_secret": "B" * 40,
        "sip_jwt_secret": "C" * 40,
        "turn_shared_secret": "D" * 40,
        "jasmin_dlr_token": "E" * 40,
        "jasmin_mo_token": "F" * 40,
        "jasmin_http_url": "https://jasmin.example",
        "jasmin_dlr_url": "https://gateway.example/internal/jasmin/native-dlr",
        "sip_wss_url": "wss://sip.example",
        "sip_domain": "sip.example",
        "sip_allowed_origin": "https://app.example",
        "pl_sip_realm": "sip.operator.example",
        "pl_sip_proxy": "sip.operator.example",
        "pl_sip_username": "account123",
        "pl_sip_password": "P" * 32,
        "public_ip": "8.8.8.8",
        "turn_host": "turn.example",
        "freeswitch_password": "S" * 32,
    }


def test_production_settings_reject_guest_rabbitmq_credentials():
    from app.config import Settings

    values = _valid_production_settings()
    values["rabbitmq_url"] = "amqp://guest:" + ("R" * 40) + "@rabbit:5672/"
    with pytest.raises(ValidationError, match="RABBITMQ_URL"):
        Settings(_env_file=None, **values)


def test_production_settings_accept_unique_non_guest_rabbitmq_credentials():
    from app.config import Settings

    settings = Settings(_env_file=None, **_valid_production_settings())
    assert settings.rabbitmq_url.startswith("amqps://sms-worker:")


def test_production_esl_requires_sip_trunk_credentials_and_browser_origin():
    from pydantic import ValidationError
    from app.config import Settings

    values = _valid_production_settings()
    values.update({
        "freeswitch_mode": "esl",
        "freeswitch_host": "freeswitch",
    })
    settings = Settings(_env_file=None, **values)
    assert settings.pl_sip_transport == "tls"
    assert settings.sip_allowed_origin == "https://app.example"

    for field in ("pl_sip_realm", "pl_sip_proxy", "pl_sip_username", "pl_sip_password", "sip_allowed_origin", "public_ip"):
        invalid = dict(values)
        invalid[field] = ""
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **invalid)


def test_production_sip_wss_host_must_match_sip_domain():
    from pydantic import ValidationError
    from app.config import Settings

    values = _valid_production_settings()
    values["sip_wss_url"] = "wss://another.example"
    with pytest.raises(ValidationError, match="SIP_WSS_URL hostname"):
        Settings(_env_file=None, **values)


def test_public_ip_rejects_private_or_reserved_ranges():
    from pydantic import ValidationError
    from app.config import Settings

    with pytest.raises(ValidationError, match="globally routable"):
        Settings(_env_file=None, public_ip="192.168.1.10")
