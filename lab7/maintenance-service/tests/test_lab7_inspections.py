"""LAB7: przegląd po zwrocie (ScooterReturned), wynik przeglądu, InspectionCompleted i serwis."""
from urllib.error import URLError

import pytest

from app.events import INSPECTION_ROUTING_KEY, RETURNED_ROUTING_KEY
from tests.conftest import http_error, job_body, scooter_returned

CONSUME = "/jobs/scooter-events/consume"


def returned_and_started(client, broker, event_id="evt-ret-0001"):
    """Zwrot hulajnogi -> zlecenie przeglądu (konsument w tle) -> start. Zwraca id zlecenia."""
    broker.publish(RETURNED_ROUTING_KEY, scooter_returned(event_id=event_id))
    broker.drain()
    job = client.get("/jobs?type=inspection&status=pending").json()[-1]
    assert client.post(f"/jobs/{job['id']}/start").status_code == 200
    return job["id"]


def test_scooter_returned_creates_pending_inspection(client, broker):
    assert "maintenance.scooter-events" in broker.consumers

    broker.publish(RETURNED_ROUTING_KEY, scooter_returned())
    assert broker.drain() == 1

    jobs = client.get("/jobs").json()
    assert len(jobs) == 1
    job = jobs[0]
    assert (job["id"], job["type"], job["status"], job["scooter_id"]) == (1, "inspection", "pending", 1)
    assert job["description"] == "Przegląd po zwrocie hulajnogi (SN SEG-2024-0001)"
    assert job["source_event_id"] == "evt-ret-0001"


def test_duplicate_scooter_returned_creates_one_job(client, broker):
    for _ in range(2):
        broker.publish(RETURNED_ROUTING_KEY, scooter_returned())

    result = client.post(CONSUME).json()

    assert (result["consumed_messages"], result["created"], result["duplicates"]) == (2, 1, 1)
    assert len(client.get("/jobs").json()) == 1


def test_auto_ids_do_not_collide_with_manual_jobs(client, broker):
    client.post("/jobs", json=job_body(job_id=5))
    broker.publish(RETURNED_ROUTING_KEY, scooter_returned())
    broker.drain()
    assert [j["id"] for j in client.get("/jobs").json()] == [5, 6]


def test_invalid_scooter_returned_goes_to_dead_letter(client, broker):
    bad = {"event_type": "ScooterReturned", "scooter_id": 1}
    broker.publish(RETURNED_ROUTING_KEY, bad)

    response = client.post(CONSUME)

    assert response.status_code == 422
    assert broker.dead_letters == [bad]
    assert client.get("/jobs").json() == []


def test_inspection_ok_updates_fleet_and_publishes_event(client, broker, eureka_fake):
    job_id = returned_and_started(client, broker)

    response = client.post(f"/jobs/{job_id}/complete", json={"result": "ok"})

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["result"], body["scooter_status_after"]) == ("completed", "ok", "available")
    assert eureka_fake.posts == [("SCOOTER-SERVICE", "/scooters/1/inspection-result", {"result": "ok"})]
    routing_key, event = broker.published[-1]
    assert routing_key == INSPECTION_ROUTING_KEY
    assert (event["event_type"], event["job_id"], event["scooter_id"], event["result"]) == (
        "InspectionCompleted", job_id, 1, "ok",
    )
    assert client.get("/jobs?type=service").json() == []  # sprawna hulajnoga - bez serwisu


@pytest.mark.parametrize(
    ("body", "description"),
    [({"result": "damaged", "damage_description": "  Pęknięty błotnik, luz na kierownicy ", "repair_cost": 320},
      "Naprawa po przeglądzie #{job} (wycena 320.00 zł): Pęknięty błotnik, luz na kierownicy"),
     ({"result": "ok"}, "Serwis okresowy (limit wypożyczeń od ostatniego serwisu) #{job}")],
)
def test_scooter_in_maintenance_gets_follow_up_service_job(client, broker, eureka_fake, body, description):
    eureka_fake.post_default_status = "maintenance"  # flota: uszkodzona albo serwis okresowy
    job_id = returned_and_started(client, broker)

    client.post(f"/jobs/{job_id}/complete", json=body)

    services = client.get("/jobs?type=service").json()
    assert len(services) == 1
    assert services[0]["description"] == description.format(job=job_id)
    assert (services[0]["status"], services[0]["follow_up_of"]) == ("pending", job_id)


def test_service_job_completion_returns_scooter_to_fleet(client, broker, eureka_fake):
    eureka_fake.post_default_status = "maintenance"
    job_id = returned_and_started(client, broker)
    client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": "Pęknięty błotnik", "repair_cost": 150})
    service_id = client.get("/jobs?type=service").json()[0]["id"]
    eureka_fake.post_default_status = "available"

    client.post(f"/jobs/{service_id}/start")
    response = client.post(f"/jobs/{service_id}/complete")

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["scooter_status_after"]) == ("completed", "available")
    assert eureka_fake.posts[-1] == ("SCOOTER-SERVICE", "/scooters/1/service-complete", None)


def test_repair_of_scooter_not_in_maintenance_completes_without_fleet_change(client, eureka_fake):
    client.post("/jobs", json=job_body())
    client.post("/jobs/1/start")
    eureka_fake.post_responses["/scooters/1/service-complete"] = http_error(409, "Scooter is not in maintenance")

    response = client.post("/jobs/1/complete")

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["scooter_status_after"]) == ("completed", None)


def test_inspection_requires_result_and_service_rejects_it(client, broker):
    job_id = returned_and_started(client, broker)
    assert client.post(f"/jobs/{job_id}/complete").json() == {
        "detail": "Inspection result is required ('ok' or 'damaged')"
    }
    assert client.post(f"/jobs/{job_id}/complete", json={"result": "maybe"}).status_code == 422

    client.post("/jobs", json=job_body(job_id=50, type="service"))
    client.post("/jobs/50/start")
    assert client.post("/jobs/50/complete", json={"result": "ok"}).json() == {"detail": "Only inspections have a result"}


def test_manual_jobs_cannot_be_inspections(client):
    assert client.post("/jobs", json=job_body(type="inspection")).status_code == 422


def test_fleet_outage_keeps_inspection_in_progress(client, broker, eureka_fake):
    job_id = returned_and_started(client, broker)
    eureka_fake.post_responses["/scooters/1/inspection-result"] = URLError("down")

    response = client.post(f"/jobs/{job_id}/complete", json={"result": "ok"})

    assert response.status_code == 503
    assert client.get(f"/jobs/{job_id}").json()["status"] == "in_progress"
    assert broker.published[-1][0] == RETURNED_ROUTING_KEY  # InspectionCompleted nie poszło


def test_broker_outage_retry_does_not_repeat_fleet_call(client, broker, eureka_fake):
    job_id = returned_and_started(client, broker)
    broker.down = True

    failed = client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": "Pęknięty błotnik", "repair_cost": 150})
    assert failed.status_code == 503
    assert client.get(f"/jobs/{job_id}").json()["status"] == "in_progress"

    broker.down = False
    retried = client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": "Pęknięty błotnik", "repair_cost": 150})

    assert retried.status_code == 200
    assert len(eureka_fake.posts) == 1  # wynik przeglądu wysłany do floty tylko raz
    assert [rk for rk, _ in broker.published].count(INSPECTION_ROUTING_KEY) == 1
    # Ponowienie z innym wynikiem niż zapisany jest odrzucane.
    assert client.post(f"/jobs/{job_id}/complete", json={"result": "ok"}).status_code == 409


def test_fleet_rejection_is_passed_through(client, broker, eureka_fake):
    job_id = returned_and_started(client, broker)
    eureka_fake.post_responses["/scooters/1/inspection-result"] = http_error(409, "Scooter is not waiting for inspection")

    response = client.post(f"/jobs/{job_id}/complete", json={"result": "ok"})

    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter is not waiting for inspection"}


def test_job_filters(client, broker):
    client.post("/jobs", json=job_body(job_id=1, type="service"))
    broker.publish(RETURNED_ROUTING_KEY, scooter_returned(scooter_id=1))
    broker.drain()

    assert [j["id"] for j in client.get("/jobs?type=inspection").json()] == [2]
    assert [j["id"] for j in client.get("/jobs?status=pending&scooter_id=1").json()] == [1, 2]
    assert client.get("/jobs?type=wash").status_code == 422


def test_damaged_inspection_stores_description_and_sends_it_in_event(client, broker):
    job_id = returned_and_started(client, broker)

    response = client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": " Urwana stopka ", "repair_cost": 89.999})

    assert (response.json()["damage_description"], response.json()["repair_cost"]) == ("Urwana stopka", 90.0)
    _, event = broker.published[-1]
    assert (event["result"], event["damage_description"], event["repair_cost"]) == ("damaged", "Urwana stopka", 90.0)


@pytest.mark.parametrize("description", [None, "", "   ", "ab"])
def test_damaged_inspection_requires_description(client, broker, eureka_fake, description):
    job_id = returned_and_started(client, broker)

    response = client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": description})

    assert response.status_code == 422
    assert response.json() == {"detail": "Damage description is required for a damaged scooter (min. 3 characters)"}
    assert client.get(f"/jobs/{job_id}").json()["status"] == "in_progress"
    assert eureka_fake.posts == []  # flota nie dostała wyniku


def test_description_is_rejected_for_ok_and_too_long(client, broker):
    job_id = returned_and_started(client, broker)

    ok_with_note = client.post(f"/jobs/{job_id}/complete", json={"result": "ok", "damage_description": "rysa"})
    too_long = client.post(f"/jobs/{job_id}/complete", json={"result": "damaged", "damage_description": "x" * 501})

    assert ok_with_note.json() == {
        "detail": "Damage description and repair cost are only allowed for a damaged scooter"
    }
    assert too_long.status_code == 422


def test_ok_inspection_event_has_no_description(client, broker):
    job_id = returned_and_started(client, broker)
    client.post(f"/jobs/{job_id}/complete", json={"result": "ok"})
    _, event = broker.published[-1]
    assert event["damage_description"] is None
