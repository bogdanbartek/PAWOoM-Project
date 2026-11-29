"""LAB7: konsument w tle w messaging.py - ACK, DLQ dla błędnej treści, ponowienie dla błędu chwilowego.

Testy nie łączą się z RabbitMQ: kanał i połączenie są atrapami.
"""
import json

from app.messaging import (
    DEAD_LETTER_EXCHANGE,
    DEAD_LETTER_QUEUE,
    RabbitEventBroker,
    _BackgroundConsumer,
)


class FakeMethod:
    delivery_tag = 7


class FakeConnection:
    def __init__(self):
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)


class FakeChannel:
    def __init__(self):
        self.acks, self.nacks, self.declared, self.bound = [], [], [], []
        self.connection = FakeConnection()

    def basic_ack(self, delivery_tag):
        self.acks.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue):
        self.nacks.append((delivery_tag, requeue))

    def exchange_declare(self, exchange, exchange_type, durable):
        self.declared.append(("exchange", exchange, exchange_type))

    def queue_declare(self, queue, durable, arguments=None):
        self.declared.append(("queue", queue, arguments))

    def queue_bind(self, exchange, queue, routing_key=None):
        self.bound.append((exchange, queue, routing_key))


def deliver(handler, body):
    consumer = _BackgroundConsumer(RabbitEventBroker("amqp://x"), "q", "rk", handler)
    channel = FakeChannel()
    consumer._on_message(channel, FakeMethod(), None, body)
    return channel


def test_successful_handler_acks():
    seen = []
    channel = deliver(seen.append, json.dumps({"event_id": "e1"}).encode())
    assert seen == [{"event_id": "e1"}]
    assert (channel.acks, channel.nacks) == ([7], [])


def test_invalid_event_is_dead_lettered_without_requeue():
    def reject(_event):
        raise ValueError("missing field")

    channel = deliver(reject, b'{"x": 1}')
    assert channel.nacks == [(7, False)]


def test_malformed_json_is_dead_lettered():
    channel = deliver(lambda event: None, b"not json")
    assert channel.nacks == [(7, False)]


def test_transient_failure_is_requeued_with_pause():
    def boom(_event):
        raise RuntimeError("dependency down")

    channel = deliver(boom, b"{}")
    assert channel.nacks == [(7, True)]
    assert channel.connection.slept == [1.0]


def test_queue_declaration_always_uses_dead_letter_arguments():
    channel = FakeChannel()
    RabbitEventBroker("amqp://x")._declare_queue(channel, "scooter.payment-events", "payment.completed")

    assert ("queue", "scooter.payment-events", {"x-dead-letter-exchange": DEAD_LETTER_EXCHANGE}) in channel.declared
    assert ("queue", DEAD_LETTER_QUEUE, None) in channel.declared
    assert ("pawoom.events", "scooter.payment-events", "payment.completed") in channel.bound
