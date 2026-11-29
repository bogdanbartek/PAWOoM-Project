"""Pomocnik testów integracyjnych: stan kolejek i publikacja wiadomości przez API zarządzania RabbitMQ.

Port AMQP (5672) nie jest opublikowany na hoście (`expose` w compose.yaml), więc testy
uruchamiane na hoście nie łączą się przez `pika`. Publikowany jest tylko panel Management
(127.0.0.1:15672, guest/guest), którego API HTTP wystarcza do potrzebnych operacji.
"""
import json
import os

import httpx

API_URL = os.getenv("RABBITMQ_API_URL", "http://127.0.0.1:15672")
AUTH = (os.getenv("RABBITMQ_USER", "guest"), os.getenv("RABBITMQ_PASSWORD", "guest"))
EXCHANGE = "pawoom.events"
DEAD_LETTER_QUEUE = "pawoom.dead-letter"


def _client() -> httpx.Client:
    return httpx.Client(base_url=API_URL, auth=AUTH, timeout=10.0, trust_env=False)


def queue_info(queue: str) -> dict:
    with _client() as client:
        response = client.get(f"/api/queues/%2F/{queue}")
        response.raise_for_status()
        return response.json()


def peek_messages(queue: str, count: int = 50) -> list[dict]:
    """Podgląd wiadomości bez ich zdejmowania (ack_requeue_true zwraca je do kolejki)."""
    with _client() as client:
        response = client.post(
            f"/api/queues/%2F/{queue}/get",
            json={"count": count, "ackmode": "ack_requeue_true", "encoding": "auto"},
        )
        response.raise_for_status()
        return [json.loads(m["payload"]) for m in response.json()]


def publish_raw(routing_key: str, event: dict) -> None:
    """Publikacja z pominięciem producenta (duplikat albo celowo zepsute zdarzenie)."""
    with _client() as client:
        response = client.post(
            f"/api/exchanges/%2F/{EXCHANGE}/publish",
            json={
                "properties": {"delivery_mode": 2, "content_type": "application/json"},
                "routing_key": routing_key,
                "payload": json.dumps(event),
                "payload_encoding": "string",
            },
        )
        response.raise_for_status()
        assert response.json().get("routed") is True, "wiadomość nie trafiła do żadnej kolejki"
