"""Testy z LAB1 (LAB7: kontrakt z numerem seryjnym, kategorią i licznikiem serwisu).

Fixture `client` (tests/conftest.py) daje teraz świeżą bazę SQLite w tmp_path
i pusty zamiennik Redis, więc każdy test nadal zaczyna od pustego stanu.
"""
from conftest import NO_RENTAL


SCOOTER = {
    "id": 1, "serial_number": "XMI-4PRO-0001", "name": "Hulajnoga 1",
    "model": "Xiaomi Mi 4 Pro", "category": "B",
}


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "Scooter Rental Service"}


def test_list_and_detail(client):
    response = client.get("/scooters")
    assert response.status_code == 200
    assert response.json() == []

    assert client.post("/scooters", json=SCOOTER).status_code == 201

    response = client.get("/scooters")
    assert response.status_code == 200
    assert response.json() == [{**SCOOTER, "status": "available", "rentals_since_service": 0, **NO_RENTAL}]

    response = client.get("/scooters/1")
    assert response.status_code == 200
    assert response.json() == {**SCOOTER, "status": "available", "rentals_since_service": 0, **NO_RENTAL}


def test_create_then_read(client):
    response = client.post("/scooters", json=SCOOTER)
    assert response.status_code == 201
    assert response.json() == {**SCOOTER, "status": "available", "rentals_since_service": 0, **NO_RENTAL}

    response = client.get("/scooters/1")
    assert response.status_code == 200
    assert response.json() == {**SCOOTER, "status": "available", "rentals_since_service": 0, **NO_RENTAL}


def test_not_found(client):
    response = client.get("/scooters/999")
    assert response.status_code == 404
    assert response.json() == {"detail": "Scooter not found"}


def test_invalid_data_leaves_state_unchanged(client):
    response = client.post("/scooters", json={"id": 0, "name": "", "model": "X"})
    assert response.status_code == 422
    error_fields = {tuple(error["loc"]) for error in response.json()["detail"]}
    assert ("body", "id") in error_fields
    assert ("body", "name") in error_fields

    assert client.get("/scooters").json() == []


def test_duplicate_id_conflict_keeps_original(client):
    assert client.post("/scooters", json=SCOOTER).status_code == 201

    response = client.post(
        "/scooters", json={**SCOOTER, "serial_number": "SEG-NINE-0002", "name": "Inna nazwa", "model": "Segway Ninebot"}
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter with this ID already exists"}

    response = client.get("/scooters/1")
    assert response.json()["name"] == "Hulajnoga 1"
    assert response.json()["model"] == "Xiaomi Mi 4 Pro"
    assert len(client.get("/scooters").json()) == 1


def test_rent_and_return_rules(client):
    client.post("/scooters", json=SCOOTER)

    # Dozwolone: available -> rented.
    response = client.post("/scooters/1/rent")
    assert response.status_code == 200
    assert response.json()["status"] == "rented"

    # Niedozwolone: ponowne wypożyczenie, stan bez zmian.
    response = client.post("/scooters/1/rent")
    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter is not available for rental"}
    assert client.get("/scooters/1").json()["status"] == "rented"

    # LAB7: rented -> inspection (przegląd po zwrocie), licznik wypożyczeń + 1.
    response = client.post("/scooters/1/return")
    assert response.status_code == 200
    assert response.json()["status"] == "inspection"
    assert response.json()["rentals_since_service"] == 1

    # Niedozwolone: zwrot niewypożyczonej, stan bez zmian.
    response = client.post("/scooters/1/return")
    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter is not currently rented"}
    assert client.get("/scooters/1").json()["status"] == "inspection"


def test_rent_and_return_missing_scooter(client):
    assert client.post("/scooters/999/rent").status_code == 404
    assert client.post("/scooters/999/return").status_code == 404
