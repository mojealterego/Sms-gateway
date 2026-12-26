import inspect

import pytest

from app import db
from app.config import settings


class FakeConnection:
    def __init__(self, fail=False):
        self.fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def execute(self, statement):
        if self.fail:
            raise OSError("database unavailable")
        return 1


class FakeEngine:
    def __init__(self, fail=False):
        self.fail = fail
        self.connect_calls = 0
        self.dispose_calls = 0

    def connect(self):
        self.connect_calls += 1
        return FakeConnection(self.fail)

    async def dispose(self):
        self.dispose_calls += 1


class FakeRedis:
    def __init__(self, fail_ping=False):
        self.fail_ping = fail_ping
        self.ping_calls = 0
        self.closed = False

    async def ping(self):
        self.ping_calls += 1
        if self.fail_ping:
            raise OSError("redis unavailable")
        return True

    async def aclose(self):
        self.closed = True


class FakeRedisFactory:
    client = None
    calls = 0

    @classmethod
    def from_url(cls, url, decode_responses=True):
        cls.calls += 1
        return cls.client


@pytest.fixture
def resource_state(monkeypatch):
    engine = FakeEngine()
    client = FakeRedis()
    FakeRedisFactory.client = client
    FakeRedisFactory.calls = 0
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "Redis", FakeRedisFactory)
    monkeypatch.setattr(db, "_redis_client", None)
    monkeypatch.setattr(db, "_resources_initialized", False)
    monkeypatch.setattr(settings, "app_env", "test")
    yield engine, client
    FakeRedisFactory.client = None


@pytest.mark.asyncio
async def test_resource_initialization_is_idempotent_and_closes_everything(resource_state):
    engine, client = resource_state

    await db.init_resources()
    await db.init_resources()

    assert engine.connect_calls == 1
    assert FakeRedisFactory.calls == 1
    assert db.get_redis() is client

    await db.close_resources()

    assert client.closed is True
    assert engine.dispose_calls == 1
    with pytest.raises(RuntimeError, match="nie został zainicjalizowany"):
        db.get_redis()


@pytest.mark.asyncio
async def test_development_keeps_redis_client_after_temporary_ping_failure(
    resource_state, monkeypatch
):
    engine, client = resource_state
    client.fail_ping = True
    monkeypatch.setattr(settings, "app_env", "development")

    await db.init_resources()

    assert db.get_redis() is client
    assert engine.dispose_calls == 0
    await db.close_resources()
    assert client.closed is True


@pytest.mark.asyncio
async def test_production_redis_failure_closes_partial_resources(
    resource_state, monkeypatch
):
    engine, client = resource_state
    client.fail_ping = True
    monkeypatch.setattr(settings, "app_env", "production")

    with pytest.raises(RuntimeError, match="Redis is mandatory in production"):
        await db.init_resources()

    assert client.closed is True
    assert engine.dispose_calls == 1
    assert db._redis_client is None
    assert db._resources_initialized is False


@pytest.mark.asyncio
async def test_postgres_failure_aborts_before_redis_initialization(resource_state):
    engine, _ = resource_state
    engine.fail = True

    with pytest.raises(RuntimeError, match="PostgreSQL initialization failed"):
        await db.init_resources()

    assert engine.dispose_calls == 1
    assert FakeRedisFactory.calls == 0
    assert db._redis_client is None


def test_get_db_remains_a_fastapi_async_generator_dependency():
    assert inspect.isasyncgenfunction(db.get_db)
