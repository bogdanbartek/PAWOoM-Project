import io
import json
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.messaging import InMemoryEventBroker

RESERVED_UNTIL = "2099-01-01T00:00:00+00:00"
# Odpowiedź floty na POST /scooters/1/reserve (LAB7: płatność rezerwuje hulajnogę).
SCOOTER = {
    "id": 1, "serial_number": "XMI-4PRO-0001", "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro",
    "category": "B", "status": "reserved", "rentals_since_service": 0,
    "reserved_payment_id": 1, "reserved_until": RESERVED_UNTIL,
}
# Płatność z payment_body(): kategoria B (60 zł/dzień) × 2 dni = 120 zł.
PAYMENT_1 = {
    "id": 1, "scooter_id": 1, "category": "B", "rental_days": 2,
    "daily_rate": 60.0, "amount": 120.0, "status": "pending", "reserved_until": RESERVED_UNTIL,
    "insurance_id": None, "premium": 0.0, "deposit": 0.0, "total_amount": 120.0, "paid_at": None,
    "deposit_deducted": None, "deposit_refund": None, "amount_due": None, "settled_at": None,
}


def http_error(code, detail=None):
    body = io.BytesIO(json.dumps({"detail": detail}).encode()) if detail else None
    return HTTPError("http://scooter/scooters/1", code, "error", {}, body)


class FakeEurekaClient:
    """Zamiennik klienta Eureka: bez rejestru i bez sieci.

    `response` - odpowiedź zależności, `error` - wyjątek rzucany przez do_service.
    `calls` - (nazwa usługi, ścieżka, return_type, timeout), `requests` - (metoda, ścieżka, dane).
    """

    def __init__(self, response=None, error=None):
        self.response = response if response is not None else dict(SCOOTER)
        self.error = error
        self.calls = []
        self.requests = []
        self.starts = 0
        self.stops = 0

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1

    async def do_service(self, service_name, path, return_type=None, timeout=None, method="GET",
                         headers=None, data=None):
        self.calls.append((service_name, path, return_type, timeout))
        self.requests.append((method, path, data))
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture
def eureka_fake():
    return FakeEurekaClient()


@pytest.fixture
def broker():
    """LAB5: broker w pamięci - testy nie łączą się z RabbitMQ."""
    return InMemoryEventBroker()


@pytest.fixture
def client(eureka_fake, broker):
    with TestClient(create_app(eureka_client=eureka_fake, event_broker=broker)) as test_client:
        yield test_client


def payment_body(payment_id=1, scooter_id=1, rental_days=2):
    return {"id": payment_id, "scooter_id": scooter_id, "rental_days": rental_days}


def insure(client, payment_id=1, insurance_id=50, premium=9.6, deposit=150.0):
    """LAB7: to, co robi INSURANCE-SERVICE przy zawarciu ubezpieczenia (wymagane do zapłaty)."""
    response = client.post(f"/payments/{payment_id}/insurance",
                           json={"insurance_id": insurance_id, "premium": premium, "deposit": deposit})
    assert response.status_code == 200, response.text
    return response.json()
