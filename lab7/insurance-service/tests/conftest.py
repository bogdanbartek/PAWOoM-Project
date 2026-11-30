import io
import json

import pytest
from fastapi.testclient import TestClient
from urllib.error import HTTPError

from app.main import create_app
from app.messaging import InMemoryEventBroker

SCOOTER = {
    "id": 1, "serial_number": "SEG-2024-0001", "name": "Hulajnoga 1", "model": "Segway Ninebot",
    "category": "A", "status": "available", "rentals_since_service": 0,
}
# Wypożyczenie: kategoria A (90 zł/dzień) × 3 dni = 270 zł.
PAYMENT = {
    "id": 5, "scooter_id": 1, "category": "A", "rental_days": 3,
    "daily_rate": 90.0, "amount": 270.0, "status": "pending",
}
# Wycena polisy Komfort (8%): składka 21.60 zł, kaucja dla kategorii A 200 zł.
QUOTE = {
    "policy_id": 2, "policy_name": "Komfort", "provider": "ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej",
    "category": "A", "amount": 270.0, "rate_percent": 8.0, "premium": 21.6, "deposit": 200.0,
    "max_coverage_pln": 5000.0,
}
INSURED = {"first_name": "Jan", "last_name": "Kowalski", "email": "jan.kowalski@example.com", "phone": "+48 600 100 200"}


def http_error(code, detail="error"):
    body = io.BytesIO(json.dumps({"detail": detail}).encode())
    return HTTPError("http://dependency", code, "error", {}, body)


class FakeEurekaClient:
    """Zamiennik klienta Eureka: odpowiedzi zależą od nazwy usługi (PAYMENT-SERVICE, POLICY-SERVICE).

    `responses[service]` to odpowiedź albo wyjątek do rzucenia; `paths[ścieżka]` ma pierwszeństwo
    (np. błąd tylko przy dopisaniu kaucji do płatności). `calls` - GET-y, `writes` - POST/DELETE.
    """

    def __init__(self):
        self.responses = {
            "PAYMENT-SERVICE": {"payment": dict(PAYMENT), "scooter": dict(SCOOTER)},
            "POLICY-SERVICE": dict(QUOTE),
        }
        self.paths = {}
        self.calls = []
        self.writes = []
        self.starts = 0
        self.stops = 0

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1

    async def do_service(self, service_name, path, return_type=None, timeout=None, method="GET",
                         headers=None, data=None):
        if method == "GET":
            self.calls.append((service_name, path, return_type, timeout))
        else:
            self.writes.append((method, service_name, path, data))
        response = self.paths.get(path, self.responses[service_name] if method == "GET" else {})
        if isinstance(response, Exception):
            raise response
        return response

    def set_payment(self, **changes):
        self.responses["PAYMENT-SERVICE"]["payment"].update(changes)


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


def insurance_body(insurance_id=1, payment_id=5, policy_id=2, **insured):
    return {"id": insurance_id, "payment_id": payment_id, "policy_id": policy_id, "insured": {**INSURED, **insured}}


def payment_completed(event_id="evt-pay-0001", payment_id=5, scooter_id=1, amount=270.0, **extra):
    return {
        "event_id": event_id, "event_type": "PaymentCompleted", "payment_id": payment_id,
        "scooter_id": scooter_id, "amount": amount, "rental_days": 3, "category": "A",
        "occurred_at": "2026-11-29T10:00:00+00:00", **extra,
    }


def inspection_completed(event_id="evt-insp-0001", scooter_id=1, job_id=11, result="ok", damage_description=None,
                         payment_id=5, repair_cost=None, late_days=0):
    return {
        "event_id": event_id, "event_type": "InspectionCompleted",
        "scooter_id": scooter_id, "job_id": job_id, "result": result,
        "damage_description": damage_description,
        "payment_id": payment_id, "repair_cost": repair_cost, "late_days": late_days,
    }
