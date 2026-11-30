"""LAB7: Policy Service - katalog polis, wycena dla wypożyczenia, dodawanie i wycofywanie polis."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import FakeEurekaClient, policy_body


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "service": "Policy Service"}


def test_initial_catalogue_has_three_active_policies(client):
    policies = client.get("/policies").json()

    assert [p["name"] for p in policies] == ["Podstawowa", "Komfort", "Premium"]
    assert all(p["active"] for p in policies)
    assert policies[0]["deposits"] == {"S": 400.0, "A": 300.0, "B": 200.0, "C": 150.0}


@pytest.mark.parametrize(("category", "ids"), [("S", [2, 3]), ("A", [1, 2, 3]), ("C", [1, 2])])
def test_filter_by_covered_category(client, category, ids):
    assert [p["id"] for p in client.get(f"/policies?category={category}").json()] == ids


def test_unknown_category_filter_returns_422(client):
    assert client.get("/policies?category=X").status_code == 422


def test_quote_computes_premium_and_deposit_for_category(client):
    response = client.get("/policies/2/quote?category=A&amount=270")

    assert response.status_code == 200
    assert response.json() == {
        "policy_id": 2, "policy_name": "Komfort", "provider": "ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej",
        "category": "A", "amount": 270.0, "rate_percent": 8.0, "premium": 21.6, "deposit": 200.0,
        "max_coverage_pln": 5000.0,
    }


def test_quote_rejects_uncovered_category(client):
    response = client.get("/policies/3/quote?category=C&amount=100")

    assert response.status_code == 409
    assert response.json() == {"detail": "Policy does not cover scooter category C"}


@pytest.mark.parametrize("query", ["category=A&amount=0", "category=A", "amount=100", "category=Z&amount=10"])
def test_quote_validates_query(client, query):
    assert client.get(f"/policies/1/quote?{query}").status_code == 422


def test_quote_for_missing_policy_returns_404(client):
    response = client.get("/policies/99/quote?category=A&amount=10")
    assert response.status_code == 404
    assert response.json() == {"detail": "Policy not found"}


def test_create_policy_and_normalise_categories(client):
    response = client.post("/policies", json=policy_body(covered_categories=["C", "A", "A"]))

    assert response.status_code == 201
    assert response.json()["covered_categories"] == ["A", "C"]
    assert response.json()["active"] is True
    assert client.get("/policies/10").json()["name"] == "Testowa"


def test_duplicate_policy_returns_409_and_keeps_original(client):
    response = client.post("/policies", json=policy_body(policy_id=1, name="Podmiana"))

    assert response.status_code == 409
    assert client.get("/policies/1").json()["name"] == "Podstawowa"


@pytest.mark.parametrize(
    "overrides",
    [{"rate_percent": 0}, {"rate_percent": 101}, {"covered_categories": []},
     {"deposits": {"S": -1, "A": 0, "B": 0, "C": 0}}, {"name": ""}, {"max_coverage_pln": 0}],
)
def test_invalid_policy_returns_422(client, overrides):
    assert client.post("/policies", json=policy_body(**overrides)).status_code == 422
    assert client.get("/policies/10").status_code == 404


def test_deactivated_policy_cannot_be_quoted_but_stays_readable(client):
    response = client.post("/policies/1/deactivate")

    assert response.status_code == 200
    assert response.json()["active"] is False
    assert client.get("/policies/1/quote?category=A&amount=100").json() == {"detail": "Policy is not active"}
    assert client.post("/policies/1/deactivate").status_code == 409
    assert [p["id"] for p in client.get("/policies?active=true").json()] == [2, 3]
    assert client.get("/policies/1").status_code == 200


def test_lifespan_registers_and_unregisters_in_eureka():
    fake = FakeEurekaClient()
    with TestClient(create_app(eureka_client=fake)) as client:
        client.get("/policies")
        assert (fake.starts, fake.stops) == (1, 0)
    assert (fake.starts, fake.stops) == (1, 1)
    assert fake.calls == []  # usługa nie wywołuje innych usług


def test_catalogue_changes_survive_restart(tmp_path):
    path = str(tmp_path / "policies.db")
    with TestClient(create_app(eureka_client=FakeEurekaClient(), database_path=path)) as client:
        assert client.post("/policies", json=policy_body()).status_code == 201
        client.post("/policies/1/deactivate")

    with TestClient(create_app(eureka_client=FakeEurekaClient(), database_path=path)) as client:
        policies = {p["id"]: p for p in client.get("/policies").json()}
        assert set(policies) == {1, 2, 3, 10}  # katalog startowy nie jest dopisywany drugi raz
        assert policies[1]["active"] is False
