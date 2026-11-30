"""LAB7 (sens biznesowy) przez bramkę: rezerwacja, płatność za całość, rozliczenie szkody
i zwrot kaucji aż do zamknięcia płatności, anulowanie oraz role klient/obsługa."""
from helpers import INSURED, create_scooter, inspect, ok, rent, return_and_find_inspection, unique_id, wait_until


def payment_for(client, scooter_id, days=1):
    return client.post("/api/payments", json={"id": unique_id(), "scooter_id": scooter_id, "rental_days": days})


# --- rezerwacja i płatność ---------------------------------------------------------


def test_second_customer_cannot_pay_for_reserved_scooter(client):
    scooter = create_scooter(client, "B")
    first = ok(payment_for(client, scooter["id"]), 201)

    second = payment_for(client, scooter["id"])

    assert second.status_code == 409
    assert second.json() == {"detail": "Scooter is reserved by another customer"}
    fleet = ok(client.get(f"/api/scooters/{scooter['id']}"))
    assert (fleet["status"], fleet["reserved_payment_id"]) == ("reserved", first["id"])
    assert scooter["id"] not in [s["id"] for s in ok(client.get("/api/scooters?status=available"))]


def test_payment_requires_insurance_and_charges_the_total(client):
    scooter = create_scooter(client, "A")
    payment = ok(payment_for(client, scooter["id"], days=3), 201)
    assert client.post(f"/api/payments/{payment['id']}/pay").json() == {
        "detail": "Rental requires an insurance with a deposit"
    }

    ok(client.post("/api/insurances", json={
        "id": unique_id(), "payment_id": payment["id"], "policy_id": 2, "insured": INSURED,
    }), 201)
    paid = ok(client.post(f"/api/payments/{payment['id']}/pay"))

    # Komfort, kategoria A, 3 dni: 270 + składka 21,60 + kaucja 200.
    assert (paid["amount"], paid["premium"], paid["deposit"], paid["total_amount"]) == (270.0, 21.6, 200.0, 491.6)
    fleet = wait_until(lambda: (lambda s: s if s["status"] == "rented" else None)(
        client.get(f"/api/scooters/{scooter['id']}").json()), "start wypożyczenia")
    assert fleet["rental_payment_id"] == payment["id"]
    assert fleet["rental_due_at"] > fleet["rented_at"]


def test_customer_can_back_out_before_paying(client):
    scooter = create_scooter(client, "C")
    payment = ok(payment_for(client, scooter["id"]), 201)
    insurance = ok(client.post("/api/insurances", json={
        "id": unique_id(), "payment_id": payment["id"], "policy_id": 1, "insured": INSURED,
    }), 201)

    assert client.post(f"/api/payments/{payment['id']}/cancel").json() == {"detail": "Cancel the insurance first"}
    ok(client.post(f"/api/insurances/{insurance['id']}/cancel"))
    cancelled = ok(client.post(f"/api/payments/{payment['id']}/cancel"))

    assert cancelled["status"] == "cancelled"
    assert ok(client.get(f"/api/scooters/{scooter['id']}"))["status"] == "available"


# --- rozliczenie szkody i zwrot kaucji ------------------------------------------------


def settled_payment(client, payment_id):
    return wait_until(lambda: (lambda p: p if p["status"] == "closed" else None)(
        client.get(f"/api/payments/{payment_id}").json()), "zamknięcie płatności po DepositSettled")


def test_damage_above_deposit_is_paid_by_insurer_and_payment_is_closed(client):
    scooter = create_scooter(client, "A")
    rental = rent(client, scooter["id"], days=1, policy_id=2)  # Komfort: kaucja 200, limit 5000
    job = return_and_find_inspection(client, scooter["id"])

    inspect(client, job["id"], "damaged", "Pęknięta rama", repair_cost=650)

    insurance = wait_until(lambda: (lambda i: i if i["settlement"] else None)(
        client.get(f"/api/insurances/{rental['insurance']['id']}").json()), "rozliczenie kaucji")
    s = insurance["settlement"]
    assert insurance["deposit_status"] == "retained"
    assert (s["customer_damage_share"], s["insurer_payout"], s["deposit_refund"], s["amount_due"]) == (200.0, 450.0, 0.0, 0.0)
    payment = settled_payment(client, rental["payment"]["id"])
    assert (payment["deposit_deducted"], payment["deposit_refund"], payment["amount_due"]) == (200.0, 0.0, 0.0)


def test_small_damage_returns_part_of_deposit(client):
    scooter = create_scooter(client, "B")
    rental = rent(client, scooter["id"], days=1, policy_id=1)  # Podstawowa: kaucja 200 dla B
    job = return_and_find_inspection(client, scooter["id"])

    inspect(client, job["id"], "damaged", "Porysowany błotnik", repair_cost=50)

    payment = settled_payment(client, rental["payment"]["id"])
    assert (payment["deposit_deducted"], payment["deposit_refund"]) == (50.0, 150.0)
    insurance = ok(client.get(f"/api/insurances/{rental['insurance']['id']}"))
    assert insurance["deposit_status"] == "partially_returned"


def test_ok_inspection_refunds_whole_deposit(client):
    scooter = create_scooter(client, "S")
    rental = rent(client, scooter["id"], days=1, policy_id=3)  # Premium: kaucja 150 dla S
    job = return_and_find_inspection(client, scooter["id"])
    assert (job["payment_id"], job["late_days"]) == (rental["payment"]["id"], 0)

    inspect(client, job["id"], "ok")

    payment = settled_payment(client, rental["payment"]["id"])
    assert (payment["deposit_refund"], payment["deposit_deducted"]) == (150.0, 0.0)


# --- role w bramce -------------------------------------------------------------------------


def test_staff_endpoints_require_staff_key(client, customer):
    scooter = create_scooter(client, "A")
    forbidden = [
        customer.post(f"/api/jobs/{unique_id()}/complete", json={"result": "ok"}),
        customer.post("/api/scooters", json={"id": unique_id(), "serial_number": f"IT-{unique_id()}",
                                             "name": "X", "model": "X", "category": "A"}),
        customer.get("/api/insurances"),
        customer.post(f"/api/payments/{unique_id()}/insurance", json={"insurance_id": 1, "premium": 0, "deposit": 0}),
        customer.post(f"/api/scooters/{scooter['id']}/reserve", json={"payment_id": 1}),
        customer.post("/api/insurances/payment-events/consume"),
        customer.post("/api/policies/1/deactivate"),
        customer.post("/api/scooters", json={}, headers={"X-Staff-Key": "zgaduje"}),
    ]
    for response in forbidden:
        assert response.status_code == 403, response.request.url
        assert response.json() == {"detail": "Staff key required (X-Staff-Key)"}
        assert response.headers["x-gateway"] == "lab4"
    assert ok(client.get(f"/api/scooters/{scooter['id']}"))["status"] == "available"  # nic się nie zmieniło


def test_customer_flow_works_without_staff_key(client, customer):
    scooter = create_scooter(client, "C")  # obsługa dodaje hulajnogę

    rental = rent(customer, scooter["id"], days=1, policy_id=1)  # klient: płatność, ubezpieczenie, zapłata
    assert customer.post(f"/api/scooters/{scooter['id']}/return").status_code == 200
    assert ok(customer.get(f"/api/insurances/{rental['insurance']['id']}"))["deposit_status"] == "held"
    assert ok(customer.get("/api/policies"))  # katalog polis jest publiczny
