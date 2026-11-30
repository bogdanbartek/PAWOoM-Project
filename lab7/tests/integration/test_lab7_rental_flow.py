"""LAB7: pełny przepływ klienta przez bramkę - kaucja, przegląd, serwis okresowy i DLQ.

Wszystkie zdarzenia (PaymentCompleted, ScooterReturned, InspectionCompleted) odbierają
konsumenci w tle; testy czekają na skutek (wait_until), nie wołają /consume.
"""
import uuid

import rabbit_api
from helpers import (
    create_scooter,
    inspect,
    ok,
    rent,
    return_and_find_inspection,
    wait_until,
)


def deposit_status(client, insurance_id):
    return client.get(f"/api/insurances/{insurance_id}").json()["deposit_status"]


def test_rental_with_ok_inspection_returns_deposit(client):
    scooter = create_scooter(client, "A")
    rental = rent(client, scooter["id"], days=3)
    insurance = rental["insurance"]
    assert (insurance["rental_amount"], insurance["premium"], insurance["deposit_amount"], insurance["total_due"]) == (
        270.0, 21.6, 200.0, 491.6,
    )
    assert client.get(f"/api/scooters/{scooter['id']}").json()["status"] == "rented"

    job = return_and_find_inspection(client, scooter["id"])
    completed = inspect(client, job["id"], "ok")

    assert (completed["status"], completed["scooter_status_after"]) == ("completed", "available")
    wait_until(lambda: deposit_status(client, insurance["id"]) == "returned", "kaucja returned")
    assert client.get(f"/api/scooters/{scooter['id']}").json()["status"] == "available"
    # Flota policzyła płatność z PaymentCompleted (statystyki LAB5).
    summary = wait_until(lambda: client.get(f"/api/scooters/{scooter['id']}/payment-summary").json()
                         if client.get(f"/api/scooters/{scooter['id']}/payment-summary").json()["paid_payments_count"] else None,
                         "statystyki płatności floty")
    assert summary["total_paid_amount"] == 270.0


def test_damaged_scooter_keeps_deposit_and_goes_to_service(client):
    scooter = create_scooter(client, "B")
    insurance = rent(client, scooter["id"], days=1)["insurance"]

    job = return_and_find_inspection(client, scooter["id"])
    completed = inspect(client, job["id"], "damaged", "Pęknięty błotnik", repair_cost=400)

    assert (completed["scooter_status_after"], completed["damage_description"]) == ("maintenance", "Pęknięty błotnik")
    wait_until(lambda: deposit_status(client, insurance["id"]) == "retained", "kaucja retained")
    assert client.get(f"/api/insurances/{insurance['id']}").json()["damage_description"] == "Pęknięty błotnik"
    assert client.post(f"/api/scooters/{scooter['id']}/rent").status_code == 409

    service = ok(client.get(f"/api/jobs?type=service&scooter_id={scooter['id']}"))[0]
    assert service["follow_up_of"] == job["id"]
    assert service["description"] == f"Naprawa po przeglądzie #{job['id']} (wycena 400.00 zł): Pęknięty błotnik"
    ok(client.post(f"/api/jobs/{service['id']}/start"))
    done = ok(client.post(f"/api/jobs/{service['id']}/complete"))

    assert done["scooter_status_after"] == "available"
    fleet = client.get(f"/api/scooters/{scooter['id']}").json()
    assert (fleet["status"], fleet["rentals_since_service"]) == ("available", 0)


def test_periodic_service_after_three_rentals(client):
    """SERVICE_INTERVAL_RENTALS=3 w compose.yaml: trzecie wypożyczenie kończy się serwisem."""
    scooter = create_scooter(client, "C")
    statuses = []
    for _ in range(3):
        rent(client, scooter["id"], days=1, policy_id=1)
        job = return_and_find_inspection(client, scooter["id"])
        statuses.append(inspect(client, job["id"], "ok")["scooter_status_after"])

    assert statuses == ["available", "available", "maintenance"]
    service = ok(client.get(f"/api/jobs?type=service&scooter_id={scooter['id']}"))
    assert service[0]["description"].startswith("Serwis okresowy")


def test_invalid_event_goes_to_dead_letter_queue(client):
    marker = f"evt-it-bad-{uuid.uuid4().hex[:8]}"
    rabbit_api.publish_raw("payment.completed", {"event_id": marker, "event_type": "PaymentCompleted", "amount": -5})

    def in_dead_letter():
        return any(m.get("event_id") == marker for m in rabbit_api.peek_messages(rabbit_api.DEAD_LETTER_QUEUE, 200))

    # Oba konsumenci PaymentCompleted (flota i ubezpieczenia) odrzucają ją bez ponowienia.
    wait_until(in_dead_letter, "zepsute zdarzenie w pawoom.dead-letter")
    for queue in ("scooter.payment-events", "insurance.payment-events"):
        assert rabbit_api.queue_info(queue)["consumers"] >= 1
        assert all(m.get("event_id") != marker for m in rabbit_api.peek_messages(queue))


def test_duplicate_inspection_event_does_not_change_settled_deposit(client):
    scooter = create_scooter(client, "A")
    insurance = rent(client, scooter["id"], days=2)["insurance"]
    job = return_and_find_inspection(client, scooter["id"])
    inspect(client, job["id"], "ok")
    wait_until(lambda: deposit_status(client, insurance["id"]) == "returned", "kaucja returned")

    # Ponowne (sfałszowane) zdarzenie z wynikiem "damaged" nie zmienia rozliczonej kaucji.
    rabbit_api.publish_raw("maintenance.inspection.completed", {
        "event_id": f"evt-it-dup-{uuid.uuid4().hex[:8]}", "event_type": "InspectionCompleted",
        "scooter_id": scooter["id"], "job_id": job["id"], "result": "damaged",
    })
    wait_until(lambda: rabbit_api.queue_info("insurance.inspection-events")["messages"] == 0, "pusta kolejka", timeout=10)
    assert deposit_status(client, insurance["id"]) == "returned"
