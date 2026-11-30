"""LAB7: cena wypożyczenia = liczba dni × stawka dzienna kategorii hulajnogi."""
import pytest

from tests.conftest import SCOOTER, http_error, payment_body


@pytest.mark.parametrize(
    ("category", "days", "rate", "amount"),
    [("S", 1, 120.0, 120.0), ("A", 3, 90.0, 270.0), ("B", 7, 60.0, 420.0), ("C", 30, 40.0, 1200.0)],
)
def test_amount_is_days_times_daily_rate_of_category(client, eureka_fake, category, days, rate, amount):
    eureka_fake.response = {**SCOOTER, "category": category}

    response = client.post("/payments", json=payment_body(rental_days=days))

    assert response.status_code == 201
    body = response.json()
    assert (body["category"], body["rental_days"], body["daily_rate"], body["amount"]) == (
        category, days, rate, amount,
    )


@pytest.mark.parametrize("days", [0, 31, -1])
def test_rental_days_out_of_range_returns_422(client, eureka_fake, days):
    response = client.post("/payments", json=payment_body(rental_days=days))

    assert response.status_code == 422
    assert ("body", "rental_days") in {tuple(e["loc"]) for e in response.json()["detail"]}
    assert eureka_fake.calls == []


def test_client_cannot_set_amount(client):
    response = client.post("/payments", json={**payment_body(rental_days=1), "amount": 0.01})

    assert response.status_code == 201
    assert response.json()["amount"] == 60.0  # pole amount od klienta jest ignorowane


@pytest.mark.parametrize(
    "detail", ["Scooter is not available for rental", "Scooter is reserved by another customer"]
)
def test_unavailable_scooter_returns_409_and_stores_nothing(client, eureka_fake, detail):
    # LAB7: o dostępności decyduje flota przy rezerwacji (409 z jej opisem).
    eureka_fake.error = http_error(409, detail)

    response = client.post("/payments", json=payment_body())

    assert response.status_code == 409
    assert response.json() == {"detail": detail}
    assert client.get("/payments").json() == []


def test_unknown_category_from_fleet_maps_to_502(client, eureka_fake):
    eureka_fake.response = {**SCOOTER, "category": "Z"}

    response = client.post("/payments", json=payment_body())

    assert response.status_code == 502
    assert response.json() == {"detail": "Scooter Service returned an unknown category"}


def test_pricing_endpoint_lists_daily_rates(client, eureka_fake):
    response = client.get("/payments/pricing")

    assert response.status_code == 200
    assert response.json() == {
        "currency": "PLN",
        "min_rental_days": 1,
        "max_rental_days": 30,
        "rates": [
            {"category": "S", "daily_rate": 120.0},
            {"category": "A", "daily_rate": 90.0},
            {"category": "B", "daily_rate": 60.0},
            {"category": "C", "daily_rate": 40.0},
        ],
    }
    assert eureka_fake.calls == []
