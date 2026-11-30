"""LAB7 (sens biznesowy): wycena naprawy przy przeglądzie, dane wypożyczenia (payment_id, dni
spóźnienia) przekazywane do InspectionCompleted i trwałość zleceń w SQLite."""
import pytest
from fastapi.testclient import TestClient

from app.events import INSPECTION_ROUTING_KEY, RETURNED_ROUTING_KEY
from app.main import create_app
from app.messaging import InMemoryEventBroker
from tests.conftest import FakeEurekaClient, job_body, scooter_returned


def returned(payment_id=42, late_days=2, event_id="evt-ret-0001"):
    return {**scooter_returned(event_id=event_id), "payment_id": payment_id, "late_days": late_days}


def started_inspection(client, broker, **event):
    broker.publish(RETURNED_ROUTING_KEY, returned(**event))
    broker.drain()
    job = client.get("/jobs?type=inspection").json()[-1]
    client.post(f"/jobs/{job['id']}/start")
    return job


def test_returned_event_carries_rental_into_inspection_job(client, broker):
    job = started_inspection(client, broker)

    assert (job["payment_id"], job["late_days"]) == (42, 2)
    assert job["description"] == "Przegląd po zwrocie hulajnogi (SN SEG-2024-0001), zwrot po terminie: 2 dni"


def test_inspection_completed_has_repair_cost_payment_and_late_days(client, broker):
    job = started_inspection(client, broker)

    response = client.post(f"/jobs/{job['id']}/complete",
                           json={"result": "damaged", "damage_description": "Pęknięty błotnik", "repair_cost": 650})

    assert response.status_code == 200
    routing_key, event = broker.published[-1]
    assert routing_key == INSPECTION_ROUTING_KEY
    assert (event["repair_cost"], event["payment_id"], event["late_days"]) == (650.0, 42, 2)


def test_ok_inspection_sends_no_repair_cost(client, broker):
    job = started_inspection(client, broker, late_days=0)
    client.post(f"/jobs/{job['id']}/complete", json={"result": "ok"})

    event = broker.published[-1][1]
    assert (event["repair_cost"], event["late_days"]) == (None, 0)


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"result": "damaged", "damage_description": "Rysa na ramie"}, "Repair cost is required for a damaged scooter"),
        ({"result": "ok", "repair_cost": 10}, "Damage description and repair cost are only allowed for a damaged scooter"),
    ],
)
def test_repair_cost_rules(client, broker, eureka_fake, body, detail):
    job = started_inspection(client, broker)

    response = client.post(f"/jobs/{job['id']}/complete", json=body)

    assert response.status_code == 422
    assert response.json() == {"detail": detail}
    assert eureka_fake.posts == []  # flota nie dostała wyniku
    assert client.get(f"/jobs/{job['id']}").json()["status"] == "in_progress"


@pytest.mark.parametrize("cost", [0, -10, 50_001, "dużo"])
def test_repair_cost_must_be_a_positive_amount(client, broker, cost):
    job = started_inspection(client, broker)
    body = {"result": "damaged", "damage_description": "Rysa", "repair_cost": cost}
    assert client.post(f"/jobs/{job['id']}/complete", json=body).status_code == 422


def test_service_job_rejects_repair_cost(client):
    client.post("/jobs", json=job_body(type="service"))
    client.post("/jobs/1/start")
    assert client.post("/jobs/1/complete", json={"repair_cost": 100}).json() == {"detail": "Only inspections have a result"}


@pytest.mark.parametrize("field", [{"late_days": -1}, {"late_days": "2"}, {"payment_id": 0}])
def test_invalid_rental_fields_go_to_dead_letter(client, broker, field):
    broker.publish(RETURNED_ROUTING_KEY, {**returned(), **field})
    broker.drain()

    assert len(broker.dead_letters) == 1
    assert client.get("/jobs").json() == []


def test_old_producer_without_rental_fields_is_accepted(client, broker):
    broker.publish(RETURNED_ROUTING_KEY, scooter_returned())
    broker.drain()

    job = client.get("/jobs").json()[0]
    assert (job["payment_id"], job["late_days"]) == (None, 0)


def test_jobs_and_processed_events_survive_restart(tmp_path):
    path = str(tmp_path / "jobs.db")
    broker = InMemoryEventBroker()
    with TestClient(create_app(FakeEurekaClient(), broker, database_path=path)) as client:
        broker.publish(RETURNED_ROUTING_KEY, returned())
        broker.drain()

    broker = InMemoryEventBroker()
    with TestClient(create_app(FakeEurekaClient(), broker, database_path=path)) as client:
        assert [j["payment_id"] for j in client.get("/jobs").json()] == [42]
        broker.publish(RETURNED_ROUTING_KEY, returned())  # ponowne dostarczenie po restarcie
        assert client.post("/jobs/scooter-events/consume").json()["duplicates"] == 1
        assert len(client.get("/jobs").json()) == 1
