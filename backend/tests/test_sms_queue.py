import json
import uuid

import aio_pika
import pytest

from app.config import settings
from app.jasmin_client import JasminError
from app.sms_queue import (
    QueueBroker,
    SMS_DLQ_NAME,
    SMS_QUEUE_NAME,
    classify_jasmin_failure,
    parse_sms_job,
)


MESSAGE_ID = "00000000-0000-4000-8000-000000000001"


class FakeExchange:
    def __init__(self):
        self.published = []

    async def publish(self, message, *, routing_key, mandatory):
        self.published.append((message, routing_key, mandatory))
        return True


class FakeChannel:
    def __init__(self):
        self.is_closed = False
        self.default_exchange = FakeExchange()
        self.declared = []
        self.qos = None

    async def declare_queue(self, name, *, durable, arguments=None):
        self.declared.append((name, durable, arguments))

    async def set_qos(self, *, prefetch_count):
        self.qos = prefetch_count


class FakeConnection:
    def __init__(self):
        self.is_closed = False
        self.channels = []
        self.closed = False

    async def channel(self, **kwargs):
        channel = FakeChannel()
        channel.options = kwargs
        self.channels.append(channel)
        return channel

    async def close(self):
        self.closed = True
        self.is_closed = True


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not-json",
        b"[]",
        b'{"message_id": "not-a-uuid"}',
        b'{"message_id": 123}',
        b'{"message_id": "00000000-0000-4000-8000-000000000001", "body": "secret"}',
    ],
)
def test_parse_sms_job_rejects_malformed_or_unexpected_payload(body):
    with pytest.raises(ValueError):
        parse_sms_job(body)


def test_parse_sms_job_accepts_only_canonical_message_reference():
    body = json.dumps({"message_id": MESSAGE_ID}).encode()
    assert parse_sms_job(body) == MESSAGE_ID


def test_parse_sms_job_rejects_uppercase_noncanonical_uuid():
    body = json.dumps({"message_id": MESSAGE_ID.upper()}).encode()
    with pytest.raises(ValueError, match="canonical"):
        parse_sms_job(body)


def test_classify_jasmin_definite_rejections_and_uncertain_results():
    assert classify_jasmin_failure(
        JasminError("Jasmin rejected SMS submission")
    ) == ("FAILED", "JASMIN_REJECTED")
    assert classify_jasmin_failure(
        JasminError("Jasmin HTTP submission failed with status 422")
    ) == ("FAILED", "JASMIN_HTTP_REJECTED")
    assert classify_jasmin_failure(
        JasminError("Jasmin HTTP submission failed with status 503")
    ) == ("UNKNOWN", "JASMIN_RESULT_UNCERTAIN")
    assert classify_jasmin_failure(
        JasminError("Jasmin submission timed out; provider result may be uncertain")
    ) == ("UNKNOWN", "JASMIN_RESULT_UNCERTAIN")


@pytest.mark.asyncio
async def test_queue_broker_declares_durable_queues_and_publishes_persistent_job(monkeypatch):
    connection = FakeConnection()
    calls = []

    async def fake_connect_robust(url, *, timeout):
        calls.append((url, timeout))
        return connection

    monkeypatch.setattr("app.sms_queue.aio_pika.connect_robust", fake_connect_robust)
    monkeypatch.setattr(settings, "rabbitmq_url", "amqp://user:pass@rabbitmq:5672/")
    broker = QueueBroker()

    await broker.publish_sms_job(MESSAGE_ID)

    assert calls == [("amqp://user:pass@rabbitmq:5672/", 5)]
    assert len(connection.channels) == 2
    for channel in connection.channels:
        assert (SMS_DLQ_NAME, True, None) in channel.declared
        main_queue = [item for item in channel.declared if item[0] == SMS_QUEUE_NAME]
        assert len(main_queue) == 1
        assert main_queue[0][1] is True
        assert main_queue[0][2] == {
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": SMS_DLQ_NAME,
        }
    assert connection.channels[1].qos == 20

    message, routing_key, mandatory = connection.channels[0].default_exchange.published[0]
    assert routing_key == SMS_QUEUE_NAME
    assert mandatory is True
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert message.message_id == MESSAGE_ID
    assert json.loads(message.body) == {"message_id": MESSAGE_ID}


@pytest.mark.asyncio
async def test_queue_broker_rejects_invalid_uuid_before_connecting(monkeypatch):
    broker = QueueBroker()

    async def unexpected_connect(*args, **kwargs):
        raise AssertionError("connection must not be opened for invalid input")

    monkeypatch.setattr("app.sms_queue.aio_pika.connect_robust", unexpected_connect)
    with pytest.raises(ValueError, match="UUID"):
        await broker.publish_sms_job("not-a-uuid")


@pytest.mark.asyncio
async def test_queue_broker_close_resets_channels_and_closes_connection(monkeypatch):
    connection = FakeConnection()

    async def fake_connect_robust(url, *, timeout):
        return connection

    monkeypatch.setattr("app.sms_queue.aio_pika.connect_robust", fake_connect_robust)
    broker = QueueBroker()
    await broker.connect()
    await broker.close()

    assert connection.closed is True
    assert broker.connection is None
    assert broker.publisher_channel is None
    assert broker.consumer_channel is None
