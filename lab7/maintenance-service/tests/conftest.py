import io
import json

import pytest
from fastapi.testclient import TestClient
from urllib.error import HTTPError

from app.main import create_app
from app.messaging import InMemoryEventBroker

SCOOTER = {
    "id": 1, "serial_number": "SEG-2024-0001", "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro",
    "category": "A", "status": "available", "rentals_since_service": 0,
}


def http_error(code, detail="error"):
    body = io.BytesIO(json.dumps({"detail": detail}).encode())
    return HTTPError("http://scooter/scooters/1", code, "error", {}, body)


class FakeEurekaClient:
    """Zamiennik klienta Eureka: bez rejestru i bez sieci.

    GET: `response` albo `error`. POST: `post_responses[ścieżka]` (odpowiedź albo wyjątek),
    domyślnie hulajnoga w stanie `post_default_status`. Wywołania GET trafiają do `calls`
    (format z LAB3), a POST do `posts` razem z treścią.
    """

    def __init__(self, response=None, error=None):
        self.response = response if response is not None else dict(SCOOTER)
        self.error = error
        self.post_responses: dict[str, object] = {}
        self.post_default_status = "available"
        self.calls = []
        self.posts = []
        self.starts = 0
        self.stops = 0

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1

    async def do_service(self, service_name, path, return_type=None, timeout=None,
                         method="GET", headers=None, data=None):
        if method == "GET":
            self.calls.append((service_name, path, return_type, timeout))
            if self.error is not None:
                raise self.error
            return self.response
        self.posts.append((service_name, path, data))
        response = self.post_responses.get(path, {**SCOOTER, "status": self.post_default_status})
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def eureka_fake():
    return FakeEurekaClient()


@pytest.fixture
def broker():
    """Broker w pamięci - testy nie łączą się z RabbitMQ."""
    return InMemoryEventBroker()


@pytest.fixture
def client(eureka_fake, broker):
    with TestClient(create_app(eureka_client=eureka_fake, event_broker=broker)) as test_client:
        yield test_client


def job_body(job_id=1, scooter_id=1, description="Wymiana opon", **extra):
    return {"id": job_id, "scooter_id": scooter_id, "description": description, **extra}


def scooter_returned(event_id="evt-ret-0001", scooter_id=1, serial_number="SEG-2024-0001"):
    return {
        "event_id": event_id, "event_type": "ScooterReturned", "scooter_id": scooter_id,
        "serial_number": serial_number, "category": "A", "rentals_since_service": 1,
        "occurred_at": "2026-11-29T10:00:00+00:00",
    }
