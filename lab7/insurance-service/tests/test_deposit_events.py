"""LAB7: kaucja sterowana zdarzeniami - PaymentCompleted (held) i InspectionCompleted (returned/retained)."""
import pytest

from app.events import INSPECTION_ROUTING_KEY, PAYMENT_ROUTING_KEY
from tests.conftest import inspection_completed, insurance_body, payment_completed


def deposit(client, insurance_id=1):
    return client.get(f"/insurances/{insurance_id}").json()["deposit_status"]


def insured_and_paid(client, broker):
    client.post("/insurances", json=insurance_body())
    broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
    broker.drain()  # jak konsument w tle


def test_payment_completed_holds_deposit(client, broker):
    client.post("/insurances", json=insurance_body())
    assert deposit(client) == "awaiting_payment"

    broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
    assert broker.drain() == 1

    assert deposit(client) == "held"
    assert client.post("/insurances/1/cancel").json() == {"detail": "Insurance cannot be cancelled after payment"}


@pytest.mark.parametrize(("result", "status"), [("ok", "returned"), ("damaged", "retained")])
def test_inspection_result_settles_deposit(client, broker, result, status):
    insured_and_paid(client, broker)

    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(result=result))
    broker.drain()

    insurance = client.get("/insurances/1").json()
    assert insurance["deposit_status"] == status
    assert (insurance["inspection_job_id"], insurance["inspection_result"]) == (11, result)


def test_inspection_before_payment_does_not_touch_deposit(client, broker):
    client.post("/insurances", json=insurance_body())

    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed())
    result = client.post("/insurances/inspection-events/consume").json()

    assert result == {"queue": "insurance.inspection-events", "consumed_messages": 1, "unmatched": 1}
    assert deposit(client) == "awaiting_payment"


def test_duplicate_events_change_state_once(client, broker):
    client.post("/insurances", json=insurance_body())
    for _ in range(2):
        broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
    first = client.post("/insurances/payment-events/consume").json()

    for _ in range(2):
        broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(result="damaged"))
    second = client.post("/insurances/inspection-events/consume").json()

    assert (first["applied"], first["duplicates"]) == (1, 1)
    assert (second["applied"], second["duplicates"]) == (1, 1)
    assert deposit(client) == "retained"


def test_settled_deposit_is_not_changed_by_a_later_inspection(client, broker):
    insured_and_paid(client, broker)
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(event_id="evt-a", result="ok"))
    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(event_id="evt-b", result="damaged"))
    broker.drain()

    assert deposit(client) == "returned"


def test_uninsured_payment_and_other_event_types_are_acknowledged(client, broker):
    broker.publish(PAYMENT_ROUTING_KEY, payment_completed(payment_id=77))
    broker.publish(PAYMENT_ROUTING_KEY, {"event_id": "evt-x", "event_type": "PaymentRefunded"})

    result = client.post("/insurances/payment-events/consume").json()

    assert result == {"queue": "insurance.payment-events", "consumed_messages": 2, "uninsured": 1, "ignored": 1}


def test_cancelled_insurance_is_not_activated_by_payment(client, broker):
    client.post("/insurances", json=insurance_body())
    client.post("/insurances/1/cancel")

    broker.publish(PAYMENT_ROUTING_KEY, payment_completed())
    broker.drain()

    assert deposit(client) == "cancelled"


@pytest.mark.parametrize(
    ("routing_key", "event", "field"),
    [
        (PAYMENT_ROUTING_KEY, {"event_type": "PaymentCompleted", "payment_id": 5}, "event_id"),
        (PAYMENT_ROUTING_KEY, payment_completed(amount=-1), "amount"),
        (INSPECTION_ROUTING_KEY, inspection_completed(result="maybe"), "result"),
        (INSPECTION_ROUTING_KEY, {**inspection_completed(), "job_id": True}, "job_id"),
    ],
)
def test_invalid_events_go_to_dead_letter_and_return_422(client, broker, routing_key, event, field):
    broker.publish(routing_key, event)
    path = "/insurances/payment-events/consume" if routing_key == PAYMENT_ROUTING_KEY else "/insurances/inspection-events/consume"

    response = client.post(path)

    assert response.status_code == 422
    assert field in response.json()["detail"]
    assert broker.dead_letters == [event]
    assert client.post(path).json()["consumed_messages"] == 0  # kolejka nie jest zablokowana


def test_broker_outage_on_manual_consume_returns_503(client, broker):
    broker.down = True
    assert client.post("/insurances/payment-events/consume").json() == {"detail": "RabbitMQ broker is unavailable"}


def test_retained_deposit_keeps_damage_description(client, broker):
    insured_and_paid(client, broker)

    broker.publish(INSPECTION_ROUTING_KEY, inspection_completed(result="damaged", damage_description="Pęknięta rama"))
    broker.drain()

    insurance = client.get("/insurances/1").json()
    assert (insurance["deposit_status"], insurance["damage_description"]) == ("retained", "Pęknięta rama")


def test_event_without_description_is_still_accepted(client, broker):
    """Tolerant Reader: starszy producent bez pola damage_description."""
    insured_and_paid(client, broker)
    event = inspection_completed(result="damaged")
    del event["damage_description"]

    broker.publish(INSPECTION_ROUTING_KEY, event)
    broker.drain()

    insurance = client.get("/insurances/1").json()
    assert (insurance["deposit_status"], insurance["damage_description"]) == ("retained", None)
