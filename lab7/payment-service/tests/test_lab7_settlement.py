"""LAB7 (sens biznesowy): płatność za całość (wypożyczenie + składka + kaucja), rezerwacja,
anulowanie, zamknięcie płatności zdarzeniem DepositSettled i trwałość danych w SQLite."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import create_app
from app.messaging import InMemoryEventBroker
from tests.conftest import FakeEurekaClient, http_error, insure, payment_body


def settled(event_id="evt-dep-1", payment_id=1, insurance_id=50, refund=100.0, deducted=50.0, due=0.0):
    return {
        "event_id": event_id, "event_type": "DepositSettled", "payment_id": payment_id,
        "insurance_id": insurance_id, "deposit": 150.0, "deposit_deducted": deducted,
        "deposit_refund": refund, "amount_due": due, "occurred_at": "2026-11-30T12:00:00+00:00",
    }


def paid_payment(client):
    client.post("/payments", json=payment_body())
    insure(client)
    assert client.post("/payments/1/pay").status_code == 200


# --- kaucja i składka w płatności ---------------------------------------------------


def test_payment_requires_insurance_with_deposit(client, broker):
    client.post("/payments", json=payment_body())

    response = client.post("/payments/1/pay")

    assert response.status_code == 409
    assert response.json() == {"detail": "Rental requires an insurance with a deposit"}
    assert broker.published == []


def test_insurance_adds_premium_and_deposit_to_total(client):
    client.post("/payments", json=payment_body())

    payment = insure(client, premium=9.6, deposit=150.0)

    assert (payment["amount"], payment["premium"], payment["deposit"], payment["total_amount"]) == (
        120.0, 9.6, 150.0, 279.6,
    )
    assert insure(client)["total_amount"] == 279.6  # ponowienie tej samej polisy: bez zmian
    other = client.post("/payments/1/insurance", json={"insurance_id": 51, "premium": 1, "deposit": 1})
    assert other.status_code == 409
    assert other.json() == {"detail": "Payment is already insured"}


def test_insurance_cannot_change_after_payment(client):
    paid_payment(client)

    attach = client.post("/payments/1/insurance", json={"insurance_id": 50, "premium": 0, "deposit": 0})
    detach = client.delete("/payments/1/insurance/50")

    assert (attach.status_code, detach.status_code) == (409, 409)
    assert detach.json() == {"detail": "Payment is already paid"}
    assert client.get("/payments/1").json()["total_amount"] == 279.6


def test_detach_restores_rental_amount(client):
    client.post("/payments", json=payment_body())
    insure(client)

    assert client.delete("/payments/1/insurance/99").status_code == 404
    payment = client.delete("/payments/1/insurance/50").json()

    assert (payment["insurance_id"], payment["total_amount"]) == (None, 120.0)


def test_invalid_charges_return_422(client):
    client.post("/payments", json=payment_body())
    for body in ({"insurance_id": 0, "premium": 1, "deposit": 1}, {"insurance_id": 1, "premium": -1, "deposit": 1}):
        assert client.post("/payments/1/insurance", json=body).status_code == 422


# --- rezerwacja i anulowanie ---------------------------------------------------------


def test_pay_after_reservation_expired_is_rejected(client, broker):
    client.post("/payments", json=payment_body())
    insure(client)
    client.app.state.clock = lambda: datetime(2099, 1, 1, 0, 0, 1, tzinfo=timezone.utc)

    response = client.post("/payments/1/pay")

    assert response.status_code == 409
    assert response.json() == {"detail": "Reservation expired, create a new payment"}
    assert client.get("/payments/1").json()["status"] == "expired"
    assert broker.published == []


def test_cancel_requires_cancelled_insurance_and_releases_scooter(client, eureka_fake):
    client.post("/payments", json=payment_body())
    insure(client)

    blocked = client.post("/payments/1/cancel")
    client.delete("/payments/1/insurance/50")
    cancelled = client.post("/payments/1/cancel")

    assert blocked.json() == {"detail": "Cancel the insurance first"}
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert eureka_fake.requests[-1] == ("POST", "/scooters/1/release", {"payment_id": 1})
    assert client.post("/payments/1/pay").json() == {"detail": "Payment is already cancelled"}


def test_cancel_tolerates_expired_reservation(client, eureka_fake):
    client.post("/payments", json=payment_body())
    eureka_fake.error = http_error(409, "Scooter is not reserved for this payment")

    assert client.post("/payments/1/cancel").json()["status"] == "cancelled"


def test_paid_payment_cannot_be_cancelled(client):
    paid_payment(client)
    assert client.post("/payments/1/cancel").json() == {"detail": "Payment is already paid"}


# --- DepositSettled zamyka płatność ------------------------------------------------


def test_deposit_settled_closes_payment_with_refund(client, broker):
    paid_payment(client)
    assert "payment.deposit-events" in broker.consumers  # konsument w tle zarejestrowany
    broker.publish("insurance.deposit.settled", settled(refund=100.0, deducted=50.0))

    broker.drain()

    payment = client.get("/payments/1").json()
    assert payment["status"] == "closed"
    assert (payment["deposit_refund"], payment["deposit_deducted"], payment["amount_due"]) == (100.0, 50.0, 0.0)
    assert payment["settled_at"] == "2026-11-30T12:00:00+00:00"


def test_duplicate_settlement_is_ignored(client, broker):
    paid_payment(client)
    broker.publish("insurance.deposit.settled", settled())
    broker.publish("insurance.deposit.settled", settled())  # to samo event_id
    broker.publish("insurance.deposit.settled", settled(event_id="evt-dep-2", refund=0.0, deducted=150.0))

    broker.drain()

    assert client.get("/payments/1").json()["deposit_refund"] == 100.0
    assert broker.dead_letters == []


def test_invalid_settlements_go_to_dead_letter_queue(client, broker):
    client.post("/payments", json=payment_body())  # pending - nie można rozliczyć kaucji
    for event in (settled(payment_id=404), settled(event_id="evt-x"), {**settled(event_id="evt-y"), "deposit_refund": -1}):
        broker.publish("insurance.deposit.settled", event)

    broker.drain()

    assert len(broker.dead_letters) == 3
    assert client.get("/payments/1").json()["status"] == "pending"


def test_manual_consume_endpoint(client, broker):
    paid_payment(client)
    broker.publish("insurance.deposit.settled", settled())

    response = client.post("/payments/deposit-events/consume")

    assert response.json() == {"queue": "payment.deposit-events", "consumed_messages": 1, "applied": 1}


# --- trwałość -------------------------------------------------------------------------


def test_payments_survive_restart(tmp_path):
    path = str(tmp_path / "payments.db")
    with TestClient(create_app(FakeEurekaClient(), InMemoryEventBroker(), database_path=path)) as client:
        client.post("/payments", json=payment_body())
        insure(client)
        client.post("/payments/1/pay")

    with TestClient(create_app(FakeEurekaClient(), InMemoryEventBroker(), database_path=path)) as client:
        payment = client.get("/payments/1").json()
        assert (payment["status"], payment["total_amount"]) == ("paid", 279.6)
        assert client.post("/payments", json=payment_body()).status_code == 409


def test_list_filters_by_scooter(client, eureka_fake):
    client.post("/payments", json=payment_body(payment_id=1))
    eureka_fake.response = {**eureka_fake.response, "id": 2}
    client.post("/payments", json=payment_body(payment_id=2, scooter_id=2))

    assert [p["id"] for p in client.get("/payments?scooter_id=2").json()] == [2]
