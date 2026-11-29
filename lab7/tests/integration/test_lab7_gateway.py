"""LAB7: trasy bramki i kontrakty usług sprawdzane przez prawdziwe żądania HTTP."""
from helpers import create_scooter, ok, unique_id


def test_scooter_with_serial_and_category_miss_then_hit(client):
    scooter = create_scooter(client, "S")

    first = client.get(f"/api/scooters/{scooter['id']}")
    second = client.get(f"/api/scooters/{scooter['id']}")
    by_serial = client.get(f"/api/scooters/by-serial/{scooter['serial_number']}")

    assert first.json() == {**scooter, "status": "available", "rentals_since_service": 0}
    assert first.headers["x-gateway"] == second.headers["x-gateway"] == "lab4"
    assert first.headers["x-cache"] in {"MISS", "BYPASS"}
    assert second.headers["x-cache"] in {"HIT", "BYPASS"}
    assert by_serial.json()["id"] == scooter["id"]


def test_duplicate_serial_number_is_rejected(client):
    scooter = create_scooter(client)
    response = client.post("/api/scooters", json={**scooter, "id": unique_id()})
    assert response.status_code == 409
    assert response.json() == {"detail": "Scooter with this serial number already exists"}


def test_payment_price_is_days_times_category_rate(client):
    pricing = ok(client.get("/api/payments/pricing"))
    assert {r["category"]: r["daily_rate"] for r in pricing["rates"]} == {"S": 120.0, "A": 90.0, "B": 60.0, "C": 40.0}

    scooter = create_scooter(client, "A")
    payment = ok(client.post("/api/payments", json={"id": unique_id(), "scooter_id": scooter["id"], "rental_days": 3}), 201)

    assert (payment["category"], payment["daily_rate"], payment["amount"], payment["status"]) == ("A", 90.0, 270.0, "pending")
    assert client.post("/api/payments", json={"id": unique_id(), "scooter_id": scooter["id"], "rental_days": 31}).status_code == 422


def test_policy_catalogue_through_gateway(client):
    policies = ok(client.get("/api/policies?category=S&active=true"))
    assert [p["name"] for p in policies] == ["Komfort", "Premium"]

    quote = ok(client.get("/api/policies/2/quote?category=A&amount=270"))
    assert (quote["premium"], quote["deposit"]) == (21.6, 200.0)
    response = client.get("/api/policies/3/quote?category=C&amount=100")
    assert response.status_code == 409
    assert response.headers["x-gateway"] == "lab4"


def test_insurance_dependency_errors_are_forwarded(client):
    scooter = create_scooter(client, "C")
    payment = ok(client.post("/api/payments", json={"id": unique_id(), "scooter_id": scooter["id"], "rental_days": 1}), 201)
    body = {"id": unique_id(), "payment_id": payment["id"], "policy_id": 3,
            "insured": {"first_name": "A", "last_name": "B", "email": "a@b.pl", "phone": "600100200"}}

    uncovered = client.post("/api/insurances", json=body)
    missing_payment = client.post("/api/insurances", json={**body, "payment_id": unique_id()})

    assert uncovered.status_code == 409
    assert uncovered.json() == {"detail": "Policy does not cover scooter category C"}
    assert missing_payment.status_code == 404
    assert missing_payment.json() == {"detail": "Payment not found"}


def test_domain_404_vs_gateway_404_and_internal_endpoints_hidden(client):
    domain = client.get(f"/api/scooters/{unique_id()}")
    no_route = client.get("/api/not-a-route")

    assert domain.status_code == 404 and domain.headers.get("x-gateway") == "lab4"
    assert no_route.status_code == 404 and "x-gateway" not in no_route.headers
    for path in ("/api/health", "/api/docs", "/api/coverage"):
        assert client.get(path).status_code == 404
