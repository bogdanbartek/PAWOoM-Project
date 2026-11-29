"""LAB7: numer seryjny, kategoria, przegląd po zwrocie, serwis okresowy i zdarzenie ScooterReturned."""
import pytest

from app.events import RETURNED_ROUTING_KEY
from app.messaging import InMemoryEventBroker
from tests.conftest import cache_key


def scooter(scooter_id=1, serial="SEG-2024-0001", category="A"):
    return {
        "id": scooter_id, "serial_number": serial, "name": f"Hulajnoga {scooter_id}",
        "model": "Segway Ninebot", "category": category,
    }


def rent_and_return(client, scooter_id=1):
    assert client.post(f"/scooters/{scooter_id}/rent").status_code == 200
    response = client.post(f"/scooters/{scooter_id}/return")
    assert response.status_code == 200
    return response.json()


# --- numer seryjny i kategoria -------------------------------------------------


def test_duplicate_serial_number_is_rejected(client):
    assert client.post("/scooters", json=scooter(1, "SEG-0001")).status_code == 201

    response = client.post("/scooters", json=scooter(2, "SEG-0001"))

    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter with this serial number already exists"}
    assert [s["id"] for s in client.get("/scooters").json()] == [1]


@pytest.mark.parametrize("serial", ["ab-1", "SEG", "SEG 0001", "X" * 33])
def test_invalid_serial_number_returns_422(client, serial):
    response = client.post("/scooters", json=scooter(serial=serial))
    assert response.status_code == 422
    assert ("body", "serial_number") in {tuple(e["loc"]) for e in response.json()["detail"]}


def test_unknown_category_returns_422(client):
    response = client.post("/scooters", json=scooter(category="D"))
    assert response.status_code == 422
    assert ("body", "category") in {tuple(e["loc"]) for e in response.json()["detail"]}


def test_lookup_by_serial_number(client):
    client.post("/scooters", json=scooter(5, "XMI-PRO-0005", "S"))

    response = client.get("/scooters/by-serial/XMI-PRO-0005")

    assert response.status_code == 200
    assert (response.json()["id"], response.json()["category"]) == (5, "S")
    assert client.get("/scooters/by-serial/NOPE-0000").status_code == 404


def test_list_filters_by_status_and_category(client):
    client.post("/scooters", json=scooter(1, "SN-0001", "S"))
    client.post("/scooters", json=scooter(2, "SN-0002", "A"))
    client.post("/scooters", json=scooter(3, "SN-0003", "A"))
    client.post("/scooters/2/rent")

    assert [s["id"] for s in client.get("/scooters?category=A").json()] == [2, 3]
    assert [s["id"] for s in client.get("/scooters?status=available").json()] == [1, 3]
    assert [s["id"] for s in client.get("/scooters?status=available&category=A").json()] == [3]
    assert client.get("/scooters?category=X").status_code == 422


# --- zwrot, przegląd, serwis -------------------------------------------------------


def test_return_publishes_scooter_returned_event(client, broker):
    client.post("/scooters", json=scooter())

    returned = rent_and_return(client)

    assert returned["status"] == "inspection"
    routing_key, event = broker.published[-1]
    assert routing_key == RETURNED_ROUTING_KEY
    assert event["event_type"] == "ScooterReturned"
    assert (event["scooter_id"], event["serial_number"], event["category"]) == (1, "SEG-2024-0001", "A")
    assert event["rentals_since_service"] == 1
    assert event["event_id"].startswith("evt-")


def test_return_rolls_back_when_broker_is_down(client, broker):
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/rent")
    broker.down = True

    response = client.post("/scooters/1/return")

    assert response.status_code == 503
    assert response.json() == {"detail": "RabbitMQ broker is unavailable"}
    state = client.get("/scooters/1").json()
    assert (state["status"], state["rentals_since_service"]) == ("rented", 0)  # rollback
    assert broker.published == []


def test_inspection_ok_makes_scooter_available(client):
    client.post("/scooters", json=scooter())
    rent_and_return(client)

    response = client.post("/scooters/1/inspection-result", json={"result": "ok"})

    assert response.status_code == 200
    assert response.json()["status"] == "available"
    assert client.post("/scooters/1/rent").status_code == 200


def test_damaged_scooter_goes_to_maintenance_and_cannot_be_rented(client):
    client.post("/scooters", json=scooter())
    rent_and_return(client)

    response = client.post("/scooters/1/inspection-result", json={"result": "damaged"})

    assert response.json()["status"] == "maintenance"
    assert client.post("/scooters/1/rent").status_code == 409

    serviced = client.post("/scooters/1/service-complete")
    assert serviced.status_code == 200
    assert (serviced.json()["status"], serviced.json()["rentals_since_service"]) == ("available", 0)


def test_periodic_service_after_n_rentals(client):
    """Domyślnie N = 3: trzecie wypożyczenie kończy się serwisem mimo sprawnej hulajnogi."""
    client.post("/scooters", json=scooter())
    for expected_status in ("available", "available", "maintenance"):
        rent_and_return(client)
        response = client.post("/scooters/1/inspection-result", json={"result": "ok"})
        assert response.json()["status"] == expected_status

    assert client.get("/scooters/1").json()["rentals_since_service"] == 3
    assert client.post("/scooters/1/service-complete").json()["rentals_since_service"] == 0


def test_service_interval_comes_from_environment(make_client, monkeypatch):
    monkeypatch.setenv("SERVICE_INTERVAL_RENTALS", "1")
    with make_client(event_broker=InMemoryEventBroker()) as client:
        client.post("/scooters", json=scooter())
        rent_and_return(client)
        response = client.post("/scooters/1/inspection-result", json={"result": "ok"})
        assert response.json()["status"] == "maintenance"


def test_lifecycle_transitions_are_guarded(client):
    client.post("/scooters", json=scooter())

    # Przegląd i serwis tylko we właściwym stanie.
    assert client.post("/scooters/1/inspection-result", json={"result": "ok"}).json() == {
        "detail": "Scooter is not waiting for inspection"
    }
    assert client.post("/scooters/1/service-complete").json() == {"detail": "Scooter is not in maintenance"}
    # Hulajnogi po zwrocie (inspection) nie można wypożyczyć przed przeglądem.
    rent_and_return(client)
    assert client.post("/scooters/1/rent").status_code == 409
    assert client.post("/scooters/1/inspection-result", json={"result": "maybe"}).status_code == 422
    assert client.post("/scooters/999/inspection-result", json={"result": "ok"}).status_code == 404
    assert client.post("/scooters/999/service-complete").status_code == 404


def test_lifecycle_changes_invalidate_cache(client, redis_fake):
    client.post("/scooters", json=scooter())
    rent_and_return(client)
    client.get("/scooters/1")
    assert cache_key(1) in redis_fake.values

    client.post("/scooters/1/inspection-result", json={"result": "damaged"})
    assert cache_key(1) not in redis_fake.values
    assert client.get("/scooters/1").json()["status"] == "maintenance"

    client.post("/scooters/1/service-complete")
    assert cache_key(1) not in redis_fake.values
    assert client.get("/scooters/1").json()["status"] == "available"


def test_background_consumer_is_registered_and_applies_payment_events(client, broker):
    """Konsument w tle (tu: InMemoryEventBroker.drain) przetwarza PaymentCompleted bez /consume."""
    client.post("/scooters", json=scooter())
    assert "scooter.payment-events" in broker.consumers
    broker.publish("payment.completed", {
        "event_id": "evt-bg-0001", "event_type": "PaymentCompleted", "payment_id": 3,
        "scooter_id": 1, "amount": 270.0, "rental_days": 3, "category": "A",
    })

    assert broker.drain() == 1

    summary = client.get("/scooters/1/payment-summary").json()
    assert (summary["paid_payments_count"], summary["total_paid_amount"]) == (1, 270.0)
