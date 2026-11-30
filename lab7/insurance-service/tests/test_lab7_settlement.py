"""LAB7 (sens biznesowy): rozliczenie kaucji - koszt naprawy, udział własny, wypłata ubezpieczyciela
do limitu polisy, opłata za przetrzymanie, zdarzenie DepositSettled i trwałość kaucji."""
import pytest
from fastapi.testclient import TestClient

from app.events import DEPOSIT_ROUTING_KEY, INSPECTION_ROUTING_KEY, PAYMENT_ROUTING_KEY
from app.main import create_app
from app.messaging import BrokerUnavailableError, InMemoryEventBroker
from app.settlement import deposit_status_after, settle
from tests.conftest import FakeEurekaClient, http_error, inspection_completed, insurance_body, payment_completed

# --- czysta funkcja rozliczenia ----------------------------------------------------
# Komfort, kategoria A: kaucja 200 zł, limit 5000 zł; stawka 90 zł/dzień -> spóźnienie 135 zł/dzień.


def komfort(repair_cost=0.0, late_days=0, max_coverage=5000.0):
    return settle(deposit=200.0, max_coverage=max_coverage, daily_rate=90.0, repair_cost=repair_cost, late_days=late_days)


def test_ok_and_on_time_returns_whole_deposit():
    s = komfort()
    assert (s.deposit_deducted, s.deposit_refund, s.amount_due, s.insurer_payout) == (0, 200, 0, 0)
    assert deposit_status_after(200.0, s) == "returned"


def test_small_damage_is_paid_from_deposit_and_rest_returns():
    s = komfort(repair_cost=50.0)
    assert (s.customer_damage_share, s.insurer_payout, s.deposit_refund) == (50, 0, 150)
    assert deposit_status_after(200.0, s) == "partially_returned"


def test_damage_above_deposit_is_covered_by_insurer():
    s = komfort(repair_cost=650.0)
    assert (s.customer_damage_share, s.insurer_payout, s.uncovered_damage) == (200, 450, 0)
    assert (s.deposit_deducted, s.deposit_refund, s.amount_due) == (200, 0, 0)
    assert deposit_status_after(200.0, s) == "retained"


def test_damage_above_policy_limit_is_charged_to_customer():
    s = komfort(repair_cost=3000.0, max_coverage=2000.0)
    assert (s.customer_damage_share, s.insurer_payout, s.uncovered_damage, s.amount_due) == (200, 2000, 800, 800)


def test_late_return_fee_is_taken_from_deposit():
    s = komfort(late_days=1)
    assert (s.late_fee, s.deposit_deducted, s.deposit_refund, s.amount_due) == (135, 135, 65, 0)


def test_late_fee_beyond_deposit_becomes_amount_due():
    s = komfort(repair_cost=650.0, late_days=1)
    assert (s.deposit_deducted, s.deposit_refund, s.amount_due) == (200, 0, 135)


def test_negative_inputs_are_rejected():
    with pytest.raises(ValueError):
        komfort(repair_cost=-1.0)


# --- przepływ zdarzeń ------------------------------------------------------------------


def held(client, broker):
    broker.bind_queue("payment.deposit-events", DEPOSIT_ROUTING_KEY)  # jak konsument w PAYMENT-SERVICE
    client.post("/insurances", json=insurance_body())
    broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
    broker.drain()


def test_damage_with_cost_and_late_return_is_settled_and_published(client, broker):
    held(client, broker)

    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(
        result="damaged", damage_description="Pęknięty błotnik", repair_cost=650.0, late_days=1,
    ))
    broker.drain()

    insurance = client.get("/insurances/1").json()
    assert insurance["deposit_status"] == "retained"
    assert insurance["settlement"] == {
        "repair_cost": 650.0, "late_days": 1, "late_fee": 135.0,
        "customer_damage_share": 200.0, "insurer_payout": 450.0, "uncovered_damage": 0.0,
        "deposit_deducted": 200.0, "deposit_refund": 0.0, "amount_due": 135.0,
    }
    routing_key, event = broker.published[-1]
    assert routing_key == DEPOSIT_ROUTING_KEY
    assert event["event_type"] == "DepositSettled"
    assert (event["insurance_id"], event["payment_id"], event["deposit"]) == (1, 5, 200.0)
    assert (event["deposit_refund"], event["deposit_deducted"], event["amount_due"]) == (0.0, 200.0, 135.0)
    assert list(broker._queues["payment.deposit-events"]) == [event]


def test_small_damage_returns_part_of_deposit(client, broker):
    held(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(result="damaged", damage_description="Rysa", repair_cost=50))
    broker.drain()

    insurance = client.get("/insurances/1").json()
    assert (insurance["deposit_status"], insurance["settlement"]["deposit_refund"]) == ("partially_returned", 150.0)


def test_ok_inspection_ignores_repair_cost(client, broker):
    held(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(result="ok", repair_cost=999))
    broker.drain()

    assert client.get("/insurances/1").json()["settlement"]["deposit_refund"] == 200.0


def test_failed_publish_keeps_deposit_held_and_event_in_queue(client, broker, monkeypatch):
    held(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed())

    def broker_down(*_args):
        raise BrokerUnavailableError("RabbitMQ is unavailable")

    monkeypatch.setattr(broker, "publish", broker_down)  # odbiór działa, publikacja DepositSettled nie
    response = client.post("/insurances/inspection-events/consume")

    assert response.status_code == 503
    assert client.get("/insurances/1").json()["deposit_status"] == "held"  # rollback

    monkeypatch.undo()
    assert broker.drain() == 1  # wiadomość nie zginęła - ponowienie się udaje
    assert client.get("/insurances/1").json()["deposit_status"] == "returned"


def test_inspection_of_another_rental_does_not_touch_this_deposit(client, broker):
    held(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(payment_id=6, result="damaged", repair_cost=100))
    broker.drain()

    assert client.get("/insurances/1").json()["deposit_status"] == "held"


@pytest.mark.parametrize("field", [{"repair_cost": -5}, {"late_days": -1}, {"late_days": 1.5}, {"payment_id": 0}])
def test_invalid_settlement_fields_go_to_dead_letter(client, broker, field):
    held(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, {**inspection_completed(result="damaged"), **field})

    broker.drain()

    assert len(broker.dead_letters) == 1
    assert client.get("/insurances/1").json()["deposit_status"] == "held"


# --- uzgodnienie z PAYMENT-SERVICE -------------------------------------------------------


def test_payment_rejecting_charges_means_no_insurance(client, eureka_fake):
    eureka_fake.paths["/payments/5/insurance"] = http_error(409, "Payment is already insured")

    response = client.post("/insurances", json=insurance_body())

    assert response.status_code == 409
    assert response.json() == {"detail": "Payment is already insured"}
    assert client.get("/insurances").json() == []


def test_payment_with_other_insurance_is_rejected_early(client, eureka_fake):
    eureka_fake.set_payment(insurance_id=77)

    response = client.post("/insurances", json=insurance_body())

    assert response.json() == {"detail": "Payment is already insured"}
    assert eureka_fake.writes == []


def test_cancel_after_payment_was_paid_meanwhile(client, eureka_fake):
    client.post("/insurances", json=insurance_body())
    eureka_fake.paths["/payments/5/insurance/1"] = http_error(409, "Payment is already paid")

    response = client.post("/insurances/1/cancel")

    assert response.json() == {"detail": "Insurance cannot be cancelled after payment"}
    assert client.get("/insurances/1").json()["status"] == "active"


# --- trwałość ------------------------------------------------------------------------------


def test_held_deposit_survives_restart(tmp_path):
    path = str(tmp_path / "insurance.db")
    broker = InMemoryEventBroker()
    with TestClient(create_app(FakeEurekaClient(), broker, database_path=path)) as client:
        client.post("/insurances", json=insurance_body())
        broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
        broker.drain()

    broker = InMemoryEventBroker()
    with TestClient(create_app(FakeEurekaClient(), broker, database_path=path)) as client:
        assert client.get("/insurances/1").json()["deposit_status"] == "held"
        broker.publish(PAYMENT_ROUTING_KEY, payment_completed())  # to samo event_id po restarcie
        broker.publish(INSPECTION_ROUTING_KEY, inspection_completed())
        assert client.post("/insurances/payment-events/consume").json()["duplicates"] == 1
        broker.drain()
        assert client.get("/insurances/1").json()["deposit_status"] == "returned"
