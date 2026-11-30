"""LAB7: zawieranie ubezpieczenia wypożyczenia - dane z PAYMENT-SERVICE, wycena z POLICY-SERVICE."""
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.messaging import InMemoryEventBroker
from tests.conftest import INSURED, QUOTE, FakeEurekaClient, http_error, insurance_body


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "service": "Insurance Service"}


def test_create_insurance_uses_payment_and_policy_services(client, eureka_fake):
    response = client.post("/insurances", json=insurance_body())

    assert response.status_code == 201
    assert response.json() == {
        "id": 1, "payment_id": 5, "scooter_id": 1, "category": "A",
        "policy_id": 2, "policy_name": "Komfort", "provider": "ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej",
        "rate_percent": 8.0, "max_coverage_pln": 5000.0, "rental_days": 3, "daily_rate": 90.0,
        "rental_amount": 270.0, "premium": 21.6, "deposit_amount": 200.0,
        "total_due": 491.6, "insured": INSURED, "status": "active",
        "deposit_status": "awaiting_payment", "inspection_job_id": None, "inspection_result": None,
        "damage_description": None, "settlement": None,
    }
    assert eureka_fake.calls == [
        ("PAYMENT-SERVICE", "/payments/5/details", "json", 3),
        ("POLICY-SERVICE", "/policies/2/quote?category=A&amount=270.0", "json", 3),
    ]
    # LAB7: składka i kaucja dopisane do płatności - klient zapłaci całość w PAYMENT-SERVICE.
    assert eureka_fake.writes == [
        ("POST", "PAYMENT-SERVICE", "/payments/5/insurance", {"insurance_id": 1, "premium": 21.6, "deposit": 200.0}),
    ]
    assert client.get("/insurances/1").json() == response.json()


@pytest.mark.parametrize(
    "insured",
    [{"email": "bez-malpy"}, {"email": "a@b"}, {"phone": "123"}, {"phone": "abc def ghi"}, {"first_name": ""}],
)
def test_invalid_insured_person_returns_422_without_calls(client, eureka_fake, insured):
    response = client.post("/insurances", json=insurance_body(**insured))

    assert response.status_code == 422
    assert eureka_fake.calls == eureka_fake.writes == []
    assert client.get("/insurances").json() == []


def test_paid_payment_cannot_be_insured(client, eureka_fake):
    eureka_fake.set_payment(status="paid")

    response = client.post("/insurances", json=insurance_body())

    assert response.status_code == 409
    assert response.json() == {"detail": "Payment is already paid"}
    assert [c[0] for c in eureka_fake.calls] == ["PAYMENT-SERVICE"]  # bez wyceny polisy


def test_one_active_insurance_per_payment(client):
    assert client.post("/insurances", json=insurance_body(insurance_id=1)).status_code == 201

    response = client.post("/insurances", json=insurance_body(insurance_id=2))

    assert response.status_code == 409
    assert response.json() == {"detail": "Payment is already insured"}


def test_duplicate_id_returns_409_before_calling_dependencies(client, eureka_fake):
    client.post("/insurances", json=insurance_body())
    eureka_fake.calls.clear()

    response = client.post("/insurances", json=insurance_body())

    assert response.status_code == 409
    assert response.json() == {"detail": "Insurance with this ID already exists"}
    assert eureka_fake.calls == []
    assert len(eureka_fake.writes) == 1  # tylko z pierwszego, udanego zawarcia


@pytest.mark.parametrize(
    ("service", "error", "status", "detail"),
    [
        ("PAYMENT-SERVICE", http_error(404, "Payment not found"), 404, "Payment not found"),
        ("PAYMENT-SERVICE", http_error(503, "Scooter Service is unavailable"), 502, "Payment Service returned an HTTP error"),
        ("PAYMENT-SERVICE", URLError("refused"), 503, "Payment Service is unavailable"),
        ("POLICY-SERVICE", http_error(404, "Policy not found"), 404, "Policy not found"),
        ("POLICY-SERVICE", http_error(409, "Policy does not cover scooter category A"), 409,
         "Policy does not cover scooter category A"),
        ("POLICY-SERVICE", TimeoutError("slow"), 503, "Policy Service is unavailable"),
    ],
)
def test_dependency_errors_are_mapped_and_nothing_is_stored(client, eureka_fake, service, error, status, detail):
    eureka_fake.responses[service] = error

    response = client.post("/insurances", json=insurance_body())

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert client.get("/insurances").json() == []


@pytest.mark.parametrize(
    ("service", "bad"),
    [("PAYMENT-SERVICE", {"payment": {"id": 99}, "scooter": {"category": "A"}}),
     ("PAYMENT-SERVICE", {"payment": {"id": 5}, "scooter": {"category": "Z"}}),
     ("POLICY-SERVICE", {"premium": 1.0}),
     ("POLICY-SERVICE", {k: v for k, v in QUOTE.items() if k != "max_coverage_pln"})],
)
def test_invalid_dependency_response_maps_to_502(client, eureka_fake, service, bad):
    eureka_fake.responses[service] = bad
    assert client.post("/insurances", json=insurance_body()).status_code == 502


def test_cancel_only_before_payment(client, broker, eureka_fake):
    client.post("/insurances", json=insurance_body(insurance_id=1))

    cancelled = client.post("/insurances/1/cancel")
    again = client.post("/insurances/1/cancel")

    assert cancelled.status_code == 200
    assert eureka_fake.writes[-1] == ("DELETE", "PAYMENT-SERVICE", "/payments/5/insurance/1", None)
    assert (cancelled.json()["status"], cancelled.json()["deposit_status"]) == ("cancelled", "cancelled")
    assert again.json() == {"detail": "Insurance is already cancelled"}
    # Po anulowaniu można ubezpieczyć tę samą płatność ponownie.
    assert client.post("/insurances", json=insurance_body(insurance_id=2)).status_code == 201
    assert client.post("/insurances/404/cancel").status_code == 404


def test_filters(client, eureka_fake):
    client.post("/insurances", json=insurance_body(insurance_id=1))
    eureka_fake.set_payment(id=6, scooter_id=2)
    eureka_fake.responses["PAYMENT-SERVICE"]["scooter"]["id"] = 2
    client.post("/insurances", json=insurance_body(insurance_id=2, payment_id=6))

    assert [i["id"] for i in client.get("/insurances?scooter_id=2").json()] == [2]
    assert [i["id"] for i in client.get("/insurances?payment_id=5").json()] == [1]
    assert [i["id"] for i in client.get("/insurances?deposit_status=awaiting_payment").json()] == [1, 2]
    assert client.get("/insurances?deposit_status=lost").status_code == 422


def test_details_reads_current_payment_and_scooter(client, eureka_fake):
    client.post("/insurances", json=insurance_body())
    eureka_fake.set_payment(status="paid")

    response = client.get("/insurances/1/details")

    assert response.status_code == 200
    assert response.json()["payment"]["status"] == "paid"
    assert response.json()["scooter"]["serial_number"] == "SEG-2024-0001"
    eureka_fake.responses["PAYMENT-SERVICE"] = URLError("down")
    assert client.get("/insurances/1/details").status_code == 503
    assert client.get("/insurances/1").status_code == 200  # własne dane dostępne bez zależności


def test_lifespan_starts_two_consumers_and_registers_in_eureka():
    fake, broker = FakeEurekaClient(), InMemoryEventBroker()
    with TestClient(create_app(eureka_client=fake, event_broker=broker)):
        assert set(broker.consumers) == {"insurance.payment-events", "insurance.inspection-events"}
        assert broker._bindings["payment.completed"] == ["insurance.payment-events"]
        assert broker._bindings["maintenance.inspection.completed"] == ["insurance.inspection-events"]
        assert (fake.starts, fake.stops) == (1, 0)
    assert (fake.starts, fake.stops) == (1, 1)
    assert broker.closed is True
