"""Wspólne narzędzia testów integracyjnych LAB7 (prawdziwe żądania przez bramkę kontenerów).

Wymagają działającego `docker compose up -d` w katalogu lab7 i ok. 1–1,5 minuty na odświeżenie
rejestru Eureki. Adres bramki: GATEWAY_URL (domyślnie http://127.0.0.1:8080).

Powtarzalność: każdy test tworzy własne rekordy z losowym ID, więc ponowne uruchomienie
nie kończy się 409, a baza na wolumenie nie jest kasowana.
"""
import os
import time
import uuid

import httpx

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://127.0.0.1:8080")
# LAB7: klucz obsługi z compose.yaml (STAFF_API_KEY w api-gateway).
STAFF_HEADERS = {"X-Staff-Key": os.getenv("STAFF_API_KEY", "obsluga-lab7")}
INSURED = {"first_name": "Anna", "last_name": "Nowak", "email": "anna.nowak@example.com", "phone": "+48 600 200 300"}


def unique_id() -> int:
    # Dodatnia liczba całkowita mieszcząca się w INTEGER SQLite; inna przy każdym uruchomieniu.
    return uuid.uuid4().int % 900_000_000 + 100_000_000


def ok(response, status=200):
    assert response.status_code == status, f"{response.request.method} {response.request.url} -> {response.status_code} {response.text}"
    return response.json()


def wait_until(check, what, timeout=20.0, interval=0.5):
    """Konsumenci działają w tle: czekamy na skutek zdarzenia zamiast wołać /consume."""
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"Nie doczekano się: {what}")
        time.sleep(interval)


def create_scooter(client, category="A") -> dict:
    scooter_id = unique_id()
    return ok(client.post("/api/scooters", json={
        "id": scooter_id, "serial_number": f"IT-{scooter_id}", "name": f"IT-{scooter_id}",
        "model": "Integration Test", "category": category,
    }), 201)


def rent(client, scooter_id, days=3, policy_id=2) -> dict:
    """Przepływ klienta: rezerwacja i wycena -> ubezpieczenie z kaucją -> płatność za całość.

    LAB7: wypożyczenie startuje we flocie samo, po PaymentCompleted (bez osobnego /rent).
    """
    payment = ok(client.post("/api/payments", json={"id": unique_id(), "scooter_id": scooter_id, "rental_days": days}), 201)
    insurance = ok(client.post("/api/insurances", json={
        "id": unique_id(), "payment_id": payment["id"], "policy_id": policy_id, "insured": INSURED,
    }), 201)
    paid = ok(client.post(f"/api/payments/{payment['id']}/pay"))
    wait_until(lambda: client.get(f"/api/insurances/{insurance['id']}").json()["deposit_status"] == "held",
               "kaucja held po PaymentCompleted")
    wait_until(lambda: client.get(f"/api/scooters/{scooter_id}").json()["status"] == "rented",
               "start wypożyczenia we flocie po PaymentCompleted")
    return {"payment": paid, "insurance": insurance}


def return_and_find_inspection(client, scooter_id) -> dict:
    assert ok(client.post(f"/api/scooters/{scooter_id}/return"))["status"] == "inspection"

    def pending_inspection():
        jobs = client.get(f"/api/jobs?type=inspection&status=pending&scooter_id={scooter_id}").json()
        return jobs[0] if jobs else None

    return wait_until(pending_inspection, "zlecenie przeglądu po ScooterReturned")


def inspect(client, job_id, result, damage_description=None, repair_cost=None) -> dict:
    ok(client.post(f"/api/jobs/{job_id}/start"))
    body = {"result": result}
    if damage_description is not None:
        body["damage_description"] = damage_description
    if repair_cost is not None:
        body["repair_cost"] = repair_cost
    return ok(client.post(f"/api/jobs/{job_id}/complete", json=body))
