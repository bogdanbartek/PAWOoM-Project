"""LAB7 (sens biznesowy): rezerwacja na czas płatności, start wypożyczenia po PaymentCompleted,
termin zwrotu i dni opóźnienia w ScooterReturned, migracja starej bazy i flota startowa."""
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import MemoryRedis, cache_key

START = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)


class Clock:
    """Zegar sterowany przez test (repozytorium woła go przy każdej operacji)."""

    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


def scooter(scooter_id=1, serial="SEG-2024-0001", category="A"):
    return {"id": scooter_id, "serial_number": serial, "name": f"Hulajnoga {scooter_id}",
            "model": "Segway Ninebot", "category": category}


def paid(payment_id, scooter_id=1, rental_days=2, event_id=None):
    return {"event_id": event_id or f"evt-pay-{payment_id}", "event_type": "PaymentCompleted",
            "payment_id": payment_id, "scooter_id": scooter_id, "amount": 180.0,
            "rental_days": rental_days, "category": "A"}


def with_clock(client):
    clock = Clock()
    client.app.state.repository.clock = clock
    return clock


# --- rezerwacja ------------------------------------------------------------------


def test_reservation_blocks_second_customer(client):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())

    first = client.post("/scooters/1/reserve", json={"payment_id": 10, "minutes": 15})
    second = client.post("/scooters/1/reserve", json={"payment_id": 11})

    assert first.status_code == 200
    assert (first.json()["status"], first.json()["reserved_payment_id"]) == ("reserved", 10)
    assert first.json()["reserved_until"] == (clock.now + timedelta(minutes=15)).isoformat()
    assert second.status_code == 409
    assert second.json() == {"detail": "Scooter is reserved by another customer"}
    # Ponowienie tej samej płatności (np. po timeoucie) nie jest błędem.
    assert client.post("/scooters/1/reserve", json={"payment_id": 10}).status_code == 200
    # Zarezerwowanej hulajnogi nie widać na liście dostępnych.
    assert client.get("/scooters?status=available").json() == []


def test_release_only_by_the_reserving_payment(client):
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/reserve", json={"payment_id": 10})

    assert client.post("/scooters/1/release", json={"payment_id": 99}).status_code == 409
    released = client.post("/scooters/1/release", json={"payment_id": 10})

    assert released.status_code == 200
    assert (released.json()["status"], released.json()["reserved_payment_id"]) == ("available", None)


def test_reservation_expires_and_cache_does_not_keep_it(client, redis_fake):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/reserve", json={"payment_id": 10, "minutes": 15})
    assert client.get("/scooters/1").json()["status"] == "reserved"
    assert client.get("/scooters/1").headers["X-Cache"] == "HIT"

    clock.advance(minutes=16)

    response = client.get("/scooters/1")
    assert response.headers["X-Cache"] == "MISS"  # kopia z wygasłą rezerwacją pominięta
    assert response.json()["status"] == "available"
    assert client.post("/scooters/1/reserve", json={"payment_id": 11}).status_code == 200


def test_invalid_reservation_body_returns_422(client):
    client.post("/scooters", json=scooter())
    assert client.post("/scooters/1/reserve", json={"payment_id": 0}).status_code == 422
    assert client.post("/scooters/1/reserve", json={"payment_id": 1, "minutes": 61}).status_code == 422
    assert client.post("/scooters/404/reserve", json={"payment_id": 1}).status_code == 404


def test_cannot_reserve_rented_or_inspected_scooter(client):
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/rent")
    assert client.post("/scooters/1/reserve", json={"payment_id": 1}).json() == {
        "detail": "Scooter is not available for rental"
    }


# --- PaymentCompleted rozpoczyna wypożyczenie ------------------------------------


def test_payment_completed_starts_rental_with_due_date(client, broker, redis_fake):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/reserve", json={"payment_id": 10})
    client.get("/scooters/1")  # kopia "reserved" w cache
    broker.publish("payment.completed", paid(10, rental_days=2))

    broker.drain()

    state = client.get("/scooters/1").json()
    assert state["status"] == "rented"
    assert state["rental_payment_id"] == 10
    assert state["rented_at"] == clock.now.isoformat()
    assert state["rental_due_at"] == (clock.now + timedelta(days=2)).isoformat()
    assert state["reserved_payment_id"] is None


def test_duplicate_payment_event_does_not_restart_rental(client, broker):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/reserve", json={"payment_id": 10})
    broker.publish("payment.completed", paid(10))
    broker.drain()
    due = client.get("/scooters/1").json()["rental_due_at"]

    clock.advance(hours=5)
    broker.publish("payment.completed", paid(10))  # to samo event_id
    broker.publish("payment.completed", paid(10, event_id="evt-other"))  # inne id, ta sama płatność
    broker.drain()

    assert client.get("/scooters/1").json()["rental_due_at"] == due


def test_payment_for_unreserved_scooter_does_not_rent_it(client, broker):
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/reserve", json={"payment_id": 10})
    broker.publish("payment.completed", paid(77))  # płatność, która nie rezerwowała

    broker.drain()

    state = client.get("/scooters/1").json()
    assert (state["status"], state["reserved_payment_id"]) == ("reserved", 10)


# --- zwrot w terminie i po terminie ----------------------------------------------


def rent_paid(client, broker, payment_id=10, rental_days=2):
    client.post("/scooters/1/reserve", json={"payment_id": payment_id})
    broker.publish("payment.completed", paid(payment_id, rental_days=rental_days))
    broker.drain()


def test_return_on_time_has_no_late_days(client, broker):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())
    rent_paid(client, broker)
    clock.advance(days=1, hours=23)

    returned = client.post("/scooters/1/return").json()

    event = broker.published[-1][1]
    assert (event["payment_id"], event["late_days"]) == (10, 0)
    assert event["due_at"] == (START + timedelta(days=2)).isoformat()
    assert event["returned_at"] == clock.now.isoformat()
    assert (returned["status"], returned["rental_payment_id"], returned["rental_due_at"]) == ("inspection", None, None)


def test_late_return_counts_every_started_day(client, broker):
    clock = with_clock(client)
    client.post("/scooters", json=scooter())
    rent_paid(client, broker, rental_days=2)
    clock.advance(days=3, hours=12)  # termin minął 1,5 doby temu -> 2 dni opóźnienia

    client.post("/scooters/1/return")

    assert broker.published[-1][1]["late_days"] == 2


def test_rental_day_length_comes_from_environment(make_client, monkeypatch, broker):
    monkeypatch.setenv("RENTAL_DAY_SECONDS", "60")  # "doba" = minuta (pokaz)
    with make_client() as client:
        clock = with_clock(client)
        client.post("/scooters", json=scooter())
        rent_paid(client, broker, rental_days=1)
        assert client.get("/scooters/1").json()["rental_due_at"] == (START + timedelta(minutes=1)).isoformat()
        clock.advance(minutes=3, seconds=30)
        client.post("/scooters/1/return")
    assert broker.published[-1][1]["late_days"] == 3


def test_manual_rent_by_staff_has_no_due_date(client, broker):
    client.post("/scooters", json=scooter())
    client.post("/scooters/1/rent")

    client.post("/scooters/1/return")

    event = broker.published[-1][1]
    assert (event["payment_id"], event["due_at"], event["late_days"]) == (None, None, 0)


# --- migracja starej bazy i flota startowa -----------------------------------------


OLD_SCHEMA = """
CREATE TABLE scooters (
    id INTEGER NOT NULL PRIMARY KEY, serial_number VARCHAR(32) NOT NULL UNIQUE, name VARCHAR(100) NOT NULL,
    model VARCHAR(100) NOT NULL, category VARCHAR(1) NOT NULL, status VARCHAR(20) NOT NULL,
    rentals_since_service INTEGER NOT NULL,
    CONSTRAINT ck_scooters_status CHECK (status IN ('available', 'rented', 'inspection', 'maintenance'))
);
CREATE TABLE scooter_payment_stats (
    scooter_id INTEGER NOT NULL PRIMARY KEY REFERENCES scooters (id), paid_payments_count INTEGER NOT NULL,
    total_paid_amount FLOAT NOT NULL, last_payment_id INTEGER, last_paid_at VARCHAR(40)
);
INSERT INTO scooters VALUES (7, 'OLD-0007', 'Stara', 'Model', 'B', 'available', 2);
INSERT INTO scooter_payment_stats VALUES (7, 4, 480.0, 33, NULL);
"""


def test_database_from_previous_version_is_upgraded_without_data_loss(tmp_path, monkeypatch, eureka_fake, broker):
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.executescript(OLD_SCHEMA)
    connection.close()
    monkeypatch.setenv("CACHE_PREFIX", "test")

    app = create_app(database_url="sqlite:///" + path.as_posix(), redis_client=MemoryRedis(),
                     eureka_client=eureka_fake, event_broker=broker)
    with TestClient(app) as client:
        state = client.get("/scooters/7").json()
        assert (state["serial_number"], state["rentals_since_service"]) == ("OLD-0007", 2)
        assert client.post("/scooters/7/reserve", json={"payment_id": 1}).status_code == 200
        assert client.get("/scooters/7/payment-summary").json()["paid_payments_count"] == 4

    connection = sqlite3.connect(path)
    foreign_keys = connection.execute("PRAGMA foreign_key_list(scooter_payment_stats)").fetchall()
    connection.close()
    assert foreign_keys[0][2] == "scooters"  # klucz obcy dalej wskazuje właściwą tabelę


def test_demo_fleet_is_seeded_once(make_client, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_FLEET", "true")
    with make_client() as client:
        assert [s["serial_number"] for s in client.get("/scooters").json()] == [
            "SEG-MAX-G2-0001", "XMI-4PRO-0002", "XMI-4PRO-0003", "SEG-F40-0004", "MTS-CITY-0005",
        ]
        client.post("/scooters/1/rent")
    with make_client() as client:  # ta sama baza: bez duplikatów i bez nadpisania stanu
        fleet = client.get("/scooters").json()
        assert len(fleet) == 5
        assert fleet[0]["status"] == "rented"


def test_cache_key_helper_still_matches(client, redis_fake):
    client.post("/scooters", json=scooter())
    client.get("/scooters/1")
    assert cache_key(1) in redis_fake.values
