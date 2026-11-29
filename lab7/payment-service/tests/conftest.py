import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.messaging import InMemoryEventBroker

SCOOTER = {
    "id": 1, "serial_number": "XMI-4PRO-0001", "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro",
    "category": "B", "status": "available", "rentals_since_service": 0,
}
# Płatność z payment_body(): kategoria B (60 zł/dzień) × 2 dni = 120 zł.
PAYMENT_1 = {
    "id": 1, "scooter_id": 1, "category": "B", "rental_days": 2,
    "daily_rate": 60.0, "amount": 120.0, "status": "pending",
}


class FakeEurekaClient:
    """Zamiennik klienta Eureka: bez rejestru i bez sieci.

    `response` - odpowiedź zależności, `error` - wyjątek rzucany przez do_service.
    Zapisuje wywołania (nazwa usługi, ścieżka, return_type, timeout) oraz start/stop.
    """

    def __init__(self, response=None, error=None):
        self.response = response if response is not None else dict(SCOOTER)
        self.error = error
        self.calls = []
        self.starts = 0
        self.stops = 0

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1

    async def do_service(self, service_name, path, return_type=None, timeout=None):
        self.calls.append((service_name, path, return_type, timeout))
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
